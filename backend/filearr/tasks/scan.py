"""Library scan: walk -> diff (mtime+size) -> tombstone -> enqueue extraction.

Change detection follows the researched pattern: mtime+size first-pass filter
(PhotoPrism-style), content hashing only for new/changed files (in extract task),
quick-hash tier for move detection. Deletes are tombstoned, never hard-deleted.
"""

import asyncio
import itertools
import logging
import os
import stat as stat_mod
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pathspec import GitIgnoreSpec
from sqlalchemy import bindparam, select, text
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update

from filearr import change_watch, rbac, taxonomy
from filearr.alerts import pipeline
from filearr.alerts.rules import FileEvent
from filearr.config import get_settings
from filearr.db import SessionLocal, scalars_where_in
from filearr.errors import sanitize_error
from filearr.hashpolicy import resolve_hash_policy
from filearr.models import (
    AlertEvent,
    Item,
    ItemStatus,
    Library,
    ScanRun,
)
from filearr.pgnotify import notify_scan_progress
from filearr.presets import (
    build_library_spec,
    prune_dir,
)
from filearr.sidecar import classify
from filearr.tasks.associate import associate_sidecars
from filearr.tasks.move import detect_cross_library_moves, detect_moves, missing_sizes_elsewhere
from filearr.worker import proc_app

logger = logging.getLogger(__name__)

# UI-T14: cap on ids per ``batch_defer_async`` multi-row INSERT so a staged
# scan's single end-of-walk defer of the whole library never runs as one
# oversized defer transaction (the per-batch path passes <=250, one chunk).
DEFER_CHUNK = 1000


# Cap on the pruned-directory sample stored in ScanRun.stats. Enough to name the
# culprits (.git / .venv / .vs) without letting a pathological tree bloat the blob.
PRUNED_PATH_SAMPLE = 25


@dataclass
class WalkAudit:
    """Why :func:`walk` did not emit files — the scan's self-accounting.

    Every field except ``count_pruned`` is an OUTPUT the walk increments.

    The reconciliation the UI and docs promise is::

        seen + excluded + pruned_files == files on disk

    ...but only when ``count_pruned`` is enabled. Pruned directories are skipped
    *without being enumerated* (that is the entire point of pruning), so by
    default the files inside them are counted NOWHERE and the identity above is
    a lower bound. Live case (2026-07-19): a library reported 77,394 seen + 318
    excluded against 99,694 files on disk — the missing 21,978 were all inside
    dot-directories (``.git``/``.venv``) pruned by the default-on
    ``hidden_dotfiles`` preset, and nothing in the UI could say so.

    Enabling ``count_pruned`` (per-library ``count_pruned_files``) makes the walk
    do a cheap second pass over each pruned subtree — ``scandir`` only, no
    ``stat``, no spec matching, no ingestion — so the identity holds exactly. It
    is opt-in because that pass costs real directory-listing time on a
    network/rclone mount, which is precisely where big pruned trees live.
    """

    excluded_filtered: int = 0
    pruned_dirs: int = 0
    permission_denied: int = 0
    # Entries deleted between listing their folder and reading them.
    vanished: int = 0
    # Library-relative folders/files that exist but could not be read. What is
    # below them is UNKNOWN, not gone, so the scan must not tombstone it.
    unreadable: set[str] = field(default_factory=set)
    pruned_files: int = 0
    pruned_paths: list[str] = field(default_factory=list)
    # INPUT: enumerate pruned subtrees just to count them (opt-in, see above).
    count_pruned: bool = False


def _count_tree_files(path: str) -> int:
    """Count files under ``path`` as cheaply as possible.

    ``scandir`` only: no ``stat`` (``is_dir`` rides the cached dirent type on
    Linux), no gitignore matching, no sidecar classification, no ORM work. This
    runs over trees we have deliberately chosen NOT to index, so it must stay far
    cheaper than the real walk. Unreadable subdirectories are skipped rather than
    raising — a partial count is better than failing the scan over a tree we are
    not ingesting anyway."""
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        total += 1
        except OSError:
            continue
    return total


class ScanRootError(RuntimeError):
    """The library root is missing, not a directory, or unreadable.

    Raised BEFORE the diff/tombstone phase so a vanished/dead mount (e.g. a
    collapsed FUSE bind that presents as gone or unreadable) aborts the scan
    cleanly as ``failed`` instead of walking an empty tree and tombstoning the
    entire library (architecture invariant 7: a scan that can't see its files
    must fail, never silently mark everything missing)."""


def assert_scannable_root(root: str) -> None:
    """Pre-flight guard: the root must exist, be a directory, and be readable.

    A dead mount typically surfaces as a missing path or an ``os.scandir`` that
    raises (ENOENT / ENOTCONN / EACCES). We probe with ``scandir`` and consume
    exactly one entry so a stale handle that errors only on read is still caught,
    then discard it -- the real walk re-opens the tree. Any OSError here means we
    cannot trust the walk's emptiness, so we refuse to proceed to the diff phase.
    An empty but genuinely-mounted directory passes (there is nothing to tombstone
    that isn't legitimately gone)."""
    if not os.path.isdir(root):
        raise ScanRootError(f"scan root is missing or not a directory: {root!r}")
    try:
        with os.scandir(root) as it:
            for _ in it:
                break
    except OSError as exc:
        raise ScanRootError(
            f"scan root is unreadable: {root!r} ({exc.strerror or exc})"
        ) from exc


async def _iter_walk_threaded(gen, batch: int = 250):
    """Async-iterate a synchronous walk generator by pulling ``batch`` entries at
    a time in a thread (event loop stays live for heartbeats/SSE during slow
    filesystem I/O). Exceptions from the generator propagate unchanged."""
    it = iter(gen)

    def _pull():
        return list(itertools.islice(it, batch))

    while True:
        chunk = await asyncio.to_thread(_pull)
        if not chunk:
            return
        for entry in chunk:
            yield entry


def _int64(v: int | None) -> int | None:
    """Wrap an unsigned 64-bit stat field (st_ino / st_dev) into signed int64 so
    it fits Postgres BIGINT. The wrap is a bijection, so hardlink-group identity
    — equality of ``(dev, inode)`` — is preserved."""
    if v is None:
        return None
    return v - (1 << 64) if v >= (1 << 63) else v


def _fs_identity(entry_or_path, st) -> tuple[int, int | None, int | None, str | None]:
    """``(nlink, inode, dev, symlink_target)`` from an already-taken lstat.

    ``st`` is the ``follow_symlinks=False`` stat the walk already performs, so
    nlink/ino/dev cost nothing extra. ``symlink_target`` is read (one readlink)
    ONLY when the entry is a symlink — a symlink is catalogued but never hashed
    or extracted (that would follow the link and stamp the TARGET's bytes onto
    the LINK's row). ``entry_or_path`` is an ``os.DirEntry`` (dir walk, cached
    is_symlink) or a path str (single-file walk)."""
    is_link = stat_mod.S_ISLNK(st.st_mode)
    target = None
    if is_link:
        path = entry_or_path.path if hasattr(entry_or_path, "path") else entry_or_path
        try:
            target = os.readlink(path)
        except OSError:
            target = ""  # a symlink we can't read is still a symlink (non-null marks it)
    return st.st_nlink, _int64(st.st_ino), _int64(st.st_dev), target


def walk(
    root: str,
    spec: GitIgnoreSpec,
    start_rel: str = "",
    recursive: bool = True,
    audit: "WalkAudit | None" = None,
):
    """Parallel-friendly scandir walk. Yields (path, rel, size, mtime, fsid).

    Exclusion is driven by a single ``GitIgnoreSpec`` (P2-T1), replacing the old
    two-list ``fnmatch`` AND the hard-coded ``entry.name.startswith(".")`` skip
    (which is now the default-on ``hidden_dotfiles`` preset baked into ``spec``):

    * **Directories** are pruned *before* descent via :func:`presets.prune_dir`
      (a directory-only gitignore pattern OR a signature-verified CACHEDIR.TAG).
      Ruling R1: directory pruning always wins — a pruned tree is never entered,
      so nothing inside it can resurface.
    * **Files** the spec excludes are dropped UNLESS :func:`sidecar.classify`
      claims the file, in which case it is kept as a sidecar (ruling R1, file
      level: sidecar classification runs *before* preset exclusion for a file
      whose parent directory is itself indexed — which, by construction, is every
      file the walk reaches, since a pruned parent is never descended into).

    ``rel`` (path relative to ``root``, posix separators) is built incrementally
    in this synchronous generator so the async scan body never calls
    ``os.path.relpath`` (ASYNC240). ``""`` denotes the root directory itself.

    ``start_rel`` (P2-T6) seeds the walk at a *subtree* of ``root`` (a
    ``scan_paths`` hot folder): the emitted ``rel`` stays relative to ``root``
    (library identity is preserved) but only ``root/start_rel`` and below are
    visited. ``""`` (default) walks the whole library root, i.e. a full scan.
    The start directory itself is never prune-checked (an explicitly-configured
    hot folder is always entered); pruning still applies to its descendants.

    ``recursive`` (W9): the default ``True`` descends the whole subtree (today's
    behaviour, byte-for-byte). ``False`` walks only ``root/start_rel`` itself and
    emits its DIRECT-CHILD files -- subdirectories are neither descended into nor
    prune-evaluated -- so a targeted non-recursive scan touches exactly one
    directory level. The exclusion spec + sidecar rules still apply to those
    direct-child files; the emitted ``rel`` stays relative to ``root`` (identity
    preserved, invariant 3).

    ``audit`` (optional) is a caller-owned :class:`WalkAudit` this walk fills in
    so a scan can report *why* files it did not emit were dropped — every
    exclusion path here used to be silent, which made "the folder has 99k files
    but the library shows 77k" impossible to explain. See :class:`WalkAudit` for
    the reconciliation identity and the pruned-subtree caveat.
    """
    stack = [start_rel]
    while stack:
        rel_dir = stack.pop()
        current = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
                    if entry.is_dir(follow_symlinks=False):
                        # Non-recursive: never descend (and never prune-evaluate a
                        # subdir we won't enter) -- direct-child files only.
                        if recursive and not prune_dir(spec, rel, entry.path):
                            stack.append(rel)
                        elif recursive and audit is not None:
                            audit.pruned_dirs += 1
                            if len(audit.pruned_paths) < PRUNED_PATH_SAMPLE:
                                audit.pruned_paths.append(rel)
                            # Opt-in: enumerate the skipped tree purely to count
                            # it, so seen + excluded + pruned_files reconciles
                            # with the on-disk total (WalkAudit).
                            if audit.count_pruned:
                                audit.pruned_files += _count_tree_files(entry.path)
                        continue
                    # File-level exclusion, R1-aware: an excluded file that a
                    # sidecar classifier claims is kept (its parent is indexed).
                    if spec.match_file(rel) and classify(rel) is None:
                        if audit is not None:
                            audit.excluded_filtered += 1
                        continue
                    try:
                        stat = entry.stat(follow_symlinks=False)
                        fsid = _fs_identity(entry, stat)
                    except (FileNotFoundError, NotADirectoryError):
                        # Deleted since its folder was listed. Normal on a live
                        # share; a dead mount raises ENOTCONN/EIO, still fatal.
                        if audit is not None:
                            audit.vanished += 1
                        continue
                    except PermissionError:
                        if audit is not None:
                            audit.permission_denied += 1
                            audit.unreadable.add(rel)
                        continue
                    yield entry.path, rel, stat.st_size, stat.st_mtime, fsid
        except PermissionError:
            if audit is not None:
                audit.permission_denied += 1
                audit.unreadable.add(rel_dir)
            continue
        except (FileNotFoundError, NotADirectoryError):
            if rel_dir == start_rel:
                raise  # the scan root itself went away: never read that as "empty"
            if audit is not None:
                audit.vanished += 1
            continue


def _is_unreadable(rel: str, unreadable: set[str]) -> bool:
    """Whether ``rel`` is, or lies below, something the walk could not read."""
    if not unreadable:
        return False
    if "" in unreadable or rel in unreadable:
        return True
    parent = rel
    while "/" in parent:
        parent = parent.rsplit("/", 1)[0]
        if parent in unreadable:
            return True
    return False


def _norm_scope(rel_path: str | None) -> str:
    """Normalise a scan scope rel_path: strip slashes; None/"" => "" (full)."""
    return (rel_path or "").strip("/")


def _under_scope(rel: str, scope: str) -> bool:
    """True if library-relative ``rel`` lies within ``scope`` (segment-aware).

    ``scope == ""`` (a full scan) covers everything, so this is identically True
    and the scoped code paths collapse to today's full-scan behaviour."""
    return scope == "" or rel == scope or rel.startswith(scope + "/")


def _scope_dir_missing(root_path: str, scope: str) -> bool:
    """True when a non-empty ``scope`` subtree does not exist under ``root_path``.

    Sync helper (keeps the ``os.path`` calls out of the async scan body,
    ASYNC240). A full scan (``scope == ""``) is never "missing" here — the dead-
    mount guard :func:`assert_scannable_root` already covers the root."""
    return bool(scope) and not os.path.isdir(os.path.join(root_path, scope))


def _scope_fs_kind(root_path: str, scope: str) -> str:
    """Classify a non-empty scan ``scope`` under ``root_path`` from the filesystem
    as ``'file'`` / ``'dir'`` / ``'absent'`` (W9). Sync helper (keeps ``os.path``
    off the async scan body, ASYNC240)."""
    p = os.path.join(root_path, scope)
    if os.path.isfile(p):
        return "file"
    if os.path.isdir(p):
        return "dir"
    return "absent"


def _deleted_for_real(root_path: str, scope: str) -> bool:
    """Whether a missing ``scope`` is gone, not hidden by a mount that went away: the
    nearest folder above it that exists still has something in it."""
    above = os.path.dirname(scope)
    while above and not os.path.isdir(os.path.join(root_path, above)):
        above = os.path.dirname(above)
    try:
        with os.scandir(os.path.join(root_path, above)) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def _scope_rows(scope: str, is_file: bool) -> list:
    """The WHERE terms for the catalogued rows a scan of ``scope`` can affect."""
    if not scope:
        return []
    if is_file:
        return [Item.rel_path == scope]
    return [Item.rel_path.startswith(scope + "/", autoescape=True)]


def _walk_one_file(root: str, rel: str, spec: GitIgnoreSpec):
    """Yield exactly the single regular file at ``root/rel`` (a W9 file-scoped
    scan), applying the SAME spec + sidecar rule the directory walk applies per
    file. Yields nothing if the file vanished between scope resolution and here,
    is not a regular file, or the spec excludes it and no sidecar classifier
    claims it. ``rel`` is kept relative to ``root`` (identity preserved)."""
    path = os.path.join(root, rel)
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return
    if not stat_mod.S_ISREG(st.st_mode):
        return
    if spec.match_file(rel) and classify(rel) is None:
        return
    yield path, rel, st.st_size, st.st_mtime, _fs_identity(path, st)


def _in_scanned_set(rel: str, scope: str, *, is_file: bool, recursive: bool) -> bool:
    """Whether library-relative ``rel`` is in the EXACT set a scoped scan walked
    -- i.e. the tombstone/move blast radius (W9). This is the invariant that a
    scoped scan may only ever mark ``missing`` items it actually confirmed gone:

      * a **single-file** scope covers only its one path;
      * a **non-recursive dir** scope covers only that dir's DIRECT-child files
        (never a descendant one level deeper);
      * a **recursive dir** scope (or a full scan, ``scope == ""``) covers the
        whole subtree -- today's :func:`_under_scope` behaviour.

    Nothing OUTSIDE the scanned set is ever in-scope, so a sibling / parent /
    out-of-scope descendant is never touched."""
    if is_file:
        return rel == scope
    if recursive:
        return _under_scope(rel, scope)
    # non-recursive directory scope: direct-child files only (no descendants).
    if scope == "":
        return "/" not in rel
    if not rel.startswith(scope + "/"):
        return False
    return "/" not in rel[len(scope) + 1:]


#: How stale ``last_seen`` may get on a file that did not change. Writing it on
#: every scan rewrote every row of the library every night, and left the folder
#: indexes reading the table itself (seconds per click) until the next vacuum.
LAST_SEEN_REFRESH_DAYS = 7


class _Known:
    """What a scan remembers about one catalogued file: the compared columns and
    nothing else. A library of a million files is loaded whole, so this must stay
    far smaller than an ORM row."""

    __slots__ = (
        "dev", "id", "inode", "last_seen", "mtime", "nlink", "path", "quick_hash",
        "seen", "size", "status", "symlink_target",
    )

    COLUMNS = (
        Item.id, Item.path, Item.size, Item.mtime, Item.status, Item.last_seen,
        Item.quick_hash, Item.nlink, Item.inode, Item.dev, Item.symlink_target,
    )

    def __init__(self, row, default_path: str) -> None:
        (
            self.id, self.path, self.size, self.mtime, self.status, self.last_seen,
            self.quick_hash, self.nlink, self.inode, self.dev, self.symlink_target,
        ) = row
        if self.path == default_path:
            self.path = None  # derivable; not worth a string per file
        self.seen = False

    def last_seen_due(self, now: datetime) -> bool:
        # The extra days differ per file, so a library does not come due at once.
        return now - self.last_seen > timedelta(days=LAST_SEEN_REFRESH_DAYS + self.id.int % 7)


_ITEMS = Item.__table__

#: Updates by id for the files a scan met. ``status`` is not among the columns of
#: the second one: the scan's copy may be hours old, and the user may have trashed
#: the item since.
_WRITE_CHANGED = (
    sa_update(_ITEMS)
    .where(_ITEMS.c.id == bindparam("row_id"))
    .values(
        status=ItemStatus.active, missing_since=None, deleted_at=None,
        quick_hash=None, mid_hash=None, content_hash=None,
        **{c: bindparam(f"v_{c}") for c in (
            "size", "mtime", "path", "nlink", "inode", "dev", "symlink_target", "last_seen",
        )},
    )
)
_WRITE_UNCHANGED = (
    sa_update(_ITEMS)
    .where(_ITEMS.c.id == bindparam("row_id"))
    .values(
        **{c: bindparam(f"v_{c}") for c in (
            "path", "nlink", "inode", "dev", "symlink_target", "last_seen",
        )},
    )
)


async def _mark_missing(session, ids: list) -> None:
    now = datetime.now(UTC)
    for start in range(0, len(ids), 5000):
        await session.execute(
            sa_update(Item)
            .where(Item.id.in_(ids[start : start + 5000]), Item.status == ItemStatus.active)
            .values(status=ItemStatus.missing, missing_since=now)
        )


async def _mark_found(session, ids: list) -> None:
    """The files are back, also those that were removed from the catalog meanwhile."""
    for start in range(0, len(ids), 5000):
        await session.execute(
            sa_update(Item)
            .where(Item.id.in_(ids[start : start + 5000]), Item.status != ItemStatus.active)
            .values(status=ItemStatus.active, missing_since=None, deleted_at=None)
        )


@proc_app.task(queue="scan", name="filearr.tasks.scan.scan_library")
async def scan_library(
    library_id: str,
    rel_path: str | None = None,
    recursive: bool = True,
    force_empty: bool = False,
    gone: bool = False,
) -> dict:
    """Scan a library. ``rel_path`` (P2-T6) confines the walk/diff to a subtree
    (a ``scan_paths`` hot folder) OR, for a W9 targeted scan, a single file;
    ``None`` (default) is a full-library scan and is byte-for-byte the T5
    behaviour. ``recursive`` (W9, additive/defaulted for back-compat with queued
    jobs) is honoured only when the scope resolves to a directory: ``False`` scans
    just that directory's direct-child files and tombstones only among them.
    ``force_empty`` (roadmap §19, additive/defaulted likewise) bypasses the
    N->0 empty-walk guard for a deliberate everything-was-deleted rescan. ``gone``:
    whoever asked knows the scoped folder may have been deleted, so if it is missing
    (and the folder above it is fine) its files are marked missing."""
    scope = _norm_scope(rel_path)
    async with SessionLocal() as session:
        # P2-T7: pick up operator-created exclusion presets (one cheap query,
        # TTL-cached) so a bundle made in the console reaches THIS walk.
        from filearr import preset_registry

        await preset_registry.ensure_loaded(session)
        library = (
            await session.execute(select(Library).where(Library.id == library_id))
        ).scalar_one()
        # rel_path=None marks a FULL scan; a scope string marks a scoped run so
        # the scheduler can tell the two apart when deciding what may race.
        run = ScanRun(
            library_id=library.id,
            rel_path=(scope if rel_path is not None else None),
            stats={"seen": 0, "new": 0, "changed": 0},
        )
        session.add(run)
        await session.commit()

        try:
            return await _scan_body(
                session,
                library,
                run,
                scope_rel=rel_path,
                recursive=recursive,
                force_empty=force_empty,
                gone=gone,
            )
        except Exception as exc:
            # a crashed scan must never stay 'running' forever
            await session.rollback()
            # rollback() EXPIRES every instance in the session (whenever a
            # transaction was open, i.e. always after real work), and an expired
            # attribute read on an AsyncSession is a synchronous lazy load ->
            # MissingGreenlet. Reading ``run.stats`` here used to crash the
            # handler itself, masking the real error and leaving the run
            # 'running' until the orphan reconciler (live 2026-08-16, two
            # scans). Reload both rows explicitly before touching them.
            await session.refresh(run)
            await session.refresh(library)
            run.status = "failed"
            run.finished_at = datetime.now(UTC)
            # T11: retain the exception message on the failed run (sanitized +
            # length-capped -- the message may embed a crafted filename).
            run.stats = {**(run.stats or {}), "error": sanitize_error(exc)}
            await notify_scan_progress(session, run.id)
            await session.commit()
            # P8-T9: dogfood the alert pipeline off the failed-scan event that
            # already exists. Fully wrapped so an alert-layer failure can NEVER
            # mask the original scan failure (integrity/reliability > the alert
            # feature); the failed ScanRun is already committed above regardless.
            try:
                from filearr.alerts.ops import emit_scan_failure

                await emit_scan_failure(
                    session, library=library, run=run, error=exc
                )
            except Exception:  # noqa: BLE001 - never mask the scan failure
                pass
            raise


async def _scan_body(
    session,
    library,
    run,
    scope_rel: str | None = None,
    recursive: bool = True,
    force_empty: bool = False,
    gone: bool = False,
) -> dict:
    # scope == "" => whole library (a full scan, byte-for-byte T5). A non-empty
    # scope confines the WALK and all WRITES/tombstones to that subtree (or, W9, a
    # single file). Only the scope's own rows are loaded: a move needs both ends
    # inside it anyway (ruling R3), and a sidecar belongs to a file in its folder.
    # ``recursive`` (W9) applies only to a directory scope.
    scope = _norm_scope(scope_rel)
    if True:  # preserve original indentation block

        # Pre-flight (cheapest, fail-fast): refuse to diff against an unreachable
        # root. A dead/collapsed mount that presents as gone or unreadable must
        # abort the scan as failed (crash handler in scan_library) rather than
        # walking an empty tree and tombstoning every item in the library
        # (invariant 7). Done BEFORE any ScanRun.stats mutation or row load so the
        # abort path leaves the run row clean.
        assert_scannable_root(library.root_path)

        # W9: classify the scope as the whole library / a single FILE / a directory
        # subtree, FROM THE FILESYSTEM. This decides both the walk shape and the
        # tombstone blast radius (`_in_scanned_set`). `recursive` only matters for a
        # directory scope.
        scope_deleted = False
        if scope == "":
            scope_is_file = False
        else:
            fs_kind = _scope_fs_kind(library.root_path, scope)
            if fs_kind == "file":
                scope_is_file = True
            elif fs_kind == "dir":
                scope_is_file = False
            else:
                # The scope path is ABSENT on disk at scan time. Disambiguate via
                # the catalog: an item recorded at EXACTLY this rel_path means the
                # scope was a single file that vanished between enqueue and scan ->
                # fall through so that one item is tombstoned (W9: a file scope
                # tombstones at most its one file). Otherwise this is a vanished /
                # never-existed DIRECTORY subtree (a pre-created or temporarily-
                # absent hot folder): it must NOT mass-tombstone the items recorded
                # under it (integrity > freshness; the root passed the dead-mount
                # check above, so this is a genuinely-missing subdir, not a dead
                # mount) -- finish clean, writing nothing. A full scan never lands
                # here (scope == "").
                exact = (
                    await session.execute(
                        select(Item.id)
                        .where(Item.library_id == library.id, Item.rel_path == scope)
                        .limit(1)
                    )
                ).first()
                if exact is not None:
                    scope_is_file = True
                elif gone and await asyncio.to_thread(
                    _deleted_for_real, library.root_path, scope
                ):
                    scope_is_file = False
                    scope_deleted = True
                else:
                    run.status = "finished"
                    run.finished_at = datetime.now(UTC)
                    run.stats = {**(run.stats or {}), "scope": scope,
                                 "scope_missing": True, "seen": 0,
                                 "recursive": recursive}
                    await notify_scan_progress(session, run.id)
                    await session.commit()
                    return run.stats

        # Resolve the T7 hash policy ONCE for this run (the 'auto' network probe is
        # a mountinfo parse we do not want to repeat per file) and record it in
        # ScanRun.stats for observability. Every hashing site downstream (move
        # detection here; the per-file extract worker) obeys this decision.
        resolved_policy = resolve_hash_policy(
            declared=library.hash_policy,
            root_path=library.root_path,
            hash_full_max_bytes=library.hash_full_max_bytes,
            global_max_bytes=get_settings().scan_hash_full_max_bytes,
        )
        run.stats = {**(run.stats or {}), "hash_policy": resolved_policy.as_stats()}

        # Everything in scope is loaded for the diff, so only the compared columns
        # are, streamed, into compact records. ORM rows (with or without their
        # JSONB) took gigabytes and got the worker killed (live 2026-08-20).
        root = library.root_path
        existing: dict[str, _Known] = {}
        _stream = await session.stream(
            select(Item.rel_path, *_Known.COLUMNS)
            .where(Item.library_id == library.id, *_scope_rows(scope, scope_is_file))
            .execution_options(yield_per=5000)
        )
        async for rel_key, *columns in _stream:
            existing[rel_key] = _Known(columns, os.path.join(root, rel_key))

        seen = 0
        new = changed = 0
        # Total bytes of every file admitted by the gate this run (the on-disk
        # footprint the scan actually walked, NOT a delta). Accumulated here
        # rather than derived later because `Item` has no scan_run_id, so any
        # after-the-fact SUM(size) would have to guess via last_seen and would be
        # contaminated by concurrent scoped scans and the extract worker.
        bytes_seen = 0
        # Why files were NOT ingested. `excluded_gate` is counted here (the
        # taxonomy category/group gate below); the walk fills the rest. Together
        # with `seen` these explain the gap between "files on disk" and "items in
        # the library", which was previously invisible. count_pruned_files is the
        # per-library opt-in that makes the accounting reconcile exactly (it
        # costs an extra directory-listing pass over the pruned trees).
        audit = WalkAudit(count_pruned=bool(library.count_pruned_files))
        excluded_gate = 0
        # W8-B taxonomy gating (replaces the MediaType-keyed enabled_types + the
        # P2-T3 per-type extension-group refinement). A file is INCLUDED iff its
        # file_group is in enabled_groups OR its file_category is in
        # enabled_categories (a selected category admits all its groups). BOTH empty
        # => include everything. Sidecars bypass the gate entirely.
        enabled_categories = set(library.enabled_categories or [])
        enabled_groups = set(library.enabled_groups or [])
        gate_active = bool(enabled_categories or enabled_groups)
        FLUSH_EVERY = 250  # commit + publish progress in batches, not one giant txn
        # UI-T14 staged pipeline: when on, extraction is NOT deferred per batch
        # during the walk -- ``pending_extract`` accumulates every new/changed id
        # for the WHOLE scan and is deferred once, chunked, at scan END (invariant
        # 5 still holds: the end-defer runs after ALL batch commits). When off, the
        # T8 per-batch trickle (defer-after-each-commit) is preserved byte-for-byte.
        staged = get_settings().staged_pipeline
        pending_extract: list[str] = []
        # Never-hashed self-heal dedup (2026-08-22): ids that ALREADY have a
        # pending extract job. Loaded once per scan so the else-branch self-heal
        # below does not re-defer the same never-extracted rows on every scan
        # (the queue accumulated duplicate jobs per item; the retry endpoint had
        # this anti-join, the scan did not). New/modified rows are never gated.
        already_queued = await _pending_extract_item_ids(session, library.id)
        # {id: size} of the rows created this scan (non-sidecar): candidates for
        # move detection at scan end, which needs two files of equal size.
        new_item_sizes: dict[str, int] = {}
        # Writes for files that were already catalogued, sent with each batch.
        changed_rows: list[dict] = []
        unchanged_rows: list[dict] = []
        revived_ids: list = []
        # Written rows that no extract job will refresh in search: companion files,
        # symlinks, and files that came back or went missing.
        for_search: list[str] = []
        # P8-T5: load the enabled, non-system file-watch rules ONCE per scan run
        # (same pattern as enabled_types / the hash policy). An empty list is the
        # zero-overhead fast path that short-circuits every capture site below.
        # ALL alert work here is wrapped so a rule/eval/persist failure can NEVER
        # fail a scan (integrity/reliability > the alert feature).
        try:
            alert_rules = await pipeline.load_enabled_rules(session)
        except Exception:  # noqa: BLE001
            alert_rules = []
        alert_drafts: list[pipeline.AlertDraft] = []

        def _capture(event_type, rel_path, item_id, old_hash=None, new_hash=None):
            """Buffer alert drafts for one classified transition (no-op if no rules).

            new_hash is intentionally None at walk time for 'modified': content is
            re-hashed later by the extract worker, so a hash_change_only rule
            (which needs BOTH hashes known and different) correctly does NOT fire
            here — it can only be evaluated once the new hash exists."""
            if not alert_rules:
                return
            try:
                ev = FileEvent(
                    event_type=event_type,
                    library_id=str(library.id),
                    rel_path=rel_path,
                    old_hash=old_hash,
                    new_hash=new_hash,
                )
                alert_drafts.extend(
                    pipeline.evaluate_event(alert_rules, ev, item_id)
                )
            except Exception:  # noqa: BLE001
                pass

        async def drop_known_rows() -> None:
            """Another scan (a full one beside a folder's) may have added the same
            files since this one loaded its list. Theirs stay; inserting ours would
            fail the whole scan."""
            nonlocal new, pending_extract
            fresh = {i.rel_path: i for i in session.new if isinstance(i, Item)}
            if not fresh:
                return
            with session.no_autoflush:
                taken = await scalars_where_in(
                    session,
                    select(Item.rel_path).where(Item.library_id == library.id),
                    Item.rel_path,
                    list(fresh),
                )
            ids = set()
            for rel_path in taken:
                item = fresh[rel_path]
                session.expunge(item)
                ids.add(str(item.id))
                new_item_sizes.pop(str(item.id), None)
                new -= 1
            if ids:
                pending_extract = [i for i in pending_extract if i not in ids]

        async def write_rows() -> None:
            await drop_known_rows()
            await session.flush()
            for statement, rows in (
                (_WRITE_CHANGED, changed_rows), (_WRITE_UNCHANGED, unchanged_rows),
            ):
                if rows:
                    await session.execute(statement, rows)
                    rows.clear()
            await _mark_found(session, revived_ids)
            revived_ids.clear()

        async def publish_progress() -> bool:
            """Commit batch + progress, THEN defer extraction for committed rows
            (deferring before commit lets workers race uncommitted items).
            Returns False if the scan was cancelled."""
            await write_rows()
            run.stats = {
                "hash_policy": resolved_policy.as_stats(),
                "seen": seen,
                "new": new,
                "changed": changed,
                # Live total size walked so far. The dashboard divides `seen` by
                # elapsed for files/min; this is the matching size figure.
                "bytes_seen": bytes_seen,
                # Live exclusion tally so a scan in progress already shows why
                # files are being skipped (see the terminal blob for the split).
                "excluded": excluded_gate + audit.excluded_filtered,
                "pruned_files": audit.pruned_files,
            }
            if alert_rules and alert_drafts:
                try:
                    await pipeline.persist_drafts(session, alert_drafts)
                except Exception:  # noqa: BLE001
                    pass
                alert_drafts.clear()
            # SSE push (roadmap §14): poke listeners on the SAME transaction as
            # the stats write — delivered at commit, so a stream wakes exactly
            # when the new stats become visible.
            await notify_scan_progress(session, run.id)
            await session.commit()
            # Staged mode holds ALL extraction until scan end (one chunked defer
            # after the final commit); non-staged trickles each committed batch out
            # now (the T8 behaviour). Either way the defer is AFTER the commit.
            if not staged:
                await _defer_extract_batch(pending_extract, str(run.id))
                pending_extract.clear()
            await session.refresh(run)
            return run.status == "running"

        # Single GitIgnoreSpec (P2-T1): union of effective presets +
        # exclude_globs, with include_globs as gitignore negations. Built once
        # per scan; the walk applies it per directory (prune) and per file.
        spec = build_library_spec(library)
        # UI-T13: set True when a graceful stop is requested mid-walk (see the
        # between-batch check below). Distinct from cancel: it breaks the walk
        # cleanly and runs a RESTRICTED wrap-up instead of aborting.
        stop_requested = False
        walk_started = time.monotonic()
        watch = None if library.change_limit_pct == 0 else change_watch.Watch(existing)
        # W8-B: load the (cached) taxonomy snapshot ONCE per scan; classifying each
        # file into (file_category, file_group) is then pure dict lookups (no
        # per-file DB I/O), and the same classification drives both the inclusion
        # gate and the stored columns.
        tax = await taxonomy.load(session)
        # W9: a file scope walks exactly its one file; a directory scope (or full
        # scan) walks the subtree, honouring `recursive`.
        if scope_deleted:
            scan_entries = iter(())
        elif scope_is_file:
            scan_entries = _walk_one_file(library.root_path, scope, spec)
        else:
            scan_entries = walk(
                library.root_path,
                spec,
                start_rel=scope,
                recursive=recursive,
                audit=audit,
            )
        # Thread-bridged iteration: the walk is synchronous filesystem I/O, and
        # one os.scandir over a huge directory on a slow rclone/SMB mount can
        # block for minutes — starving the event loop (worker heartbeat dies,
        # reaper declares the scan dead). Pull batches of entries in a worker
        # thread; the loop stays responsive between batches.
        async for path, rel, size, mtime_ts, fsid in _iter_walk_threaded(scan_entries):
            nlink, inode, dev, symlink_target = fsid
            is_symlink = symlink_target is not None
            # Sidecars (.nfo / poster.jpg / -thumb / *_JRSidecar.xml, ...) are always
            # ingested regardless of the gate: they are bookkeeping rows that get
            # linked to a parent and hidden from default search. Skipping them here
            # would let an episode's .nfo/thumb reappear as stray top-level hits.
            is_sidecar = classify(rel) is not None
            file_category, file_group = tax.detect(path)
            # W8-B inclusion gate: a file is kept iff nothing is selected (BOTH
            # empty) OR its category is enabled OR its group is enabled (selecting a
            # category admits all its groups). Sidecars bypass the gate.
            if gate_active and not is_sidecar and (
                file_category not in enabled_categories
                and file_group not in enabled_groups
            ):
                excluded_gate += 1
                if watch is not None and rel not in existing:
                    watch.arrived(rel)  # ``photo.jpg.locked`` is of no known type
                continue  # user excluded this category/group for this library
            seen += 1
            bytes_seen += size
            mtime = datetime.fromtimestamp(mtime_ts, tz=UTC)
            known = existing.get(rel)
            if known is None:
                # The id is made here, so the rows of a batch go out in one INSERT.
                item = Item(
                    id=uuid.uuid7(),
                    library_id=library.id,
                    # W8-B: stored (category, group) from the DB-backed taxonomy —
                    # the authoritative classification (media_type is gone).
                    file_category=file_category,
                    file_group=file_group,
                    path=path,
                    rel_path=rel,
                    filename=os.path.basename(path),
                    extension=os.path.splitext(path)[1].lstrip(".").lower() or None,
                    size=size,
                    mtime=mtime,
                    # §27 filesystem identity, captured from the walk's lstat.
                    nlink=nlink,
                    inode=inode,
                    dev=dev,
                    symlink_target=symlink_target,
                    # P6-T2: stamp the ltree RBAC scope key on create (the single
                    # natural place; moves restamp it in tasks.move).
                    path_scope=rbac.path_to_ltree(rel, library_id=library.id),
                )
                session.add(item)
                new += 1
                if watch is not None:
                    watch.arrived(rel)
                # A symlink is catalogued but never hashed/extracted — extraction
                # opens the path and would stamp the TARGET's bytes/metadata onto
                # the link's row (wrong identity, §27).
                if not is_sidecar and not is_symlink:
                    pending_extract.append(str(item.id))
                    new_item_sizes[str(item.id)] = size
                    _capture("created", rel, str(item.id))
                else:
                    for_search.append(str(item.id))
            elif (
                known.size != size
                or known.mtime != mtime
                or known.symlink_target != symlink_target
            ):
                # NOTE: nlink is deliberately NOT a "changed" trigger. A link
                # count moves when a hardlink is created/removed ELSEWHERE (the
                # bytes behind this row are untouched — nothing to re-extract),
                # and every row scanned before §27 holds nlink=NULL, so comparing
                # it classified the whole pre-upgrade catalog as modified on the
                # first post-upgrade scan (live 2026-08-22: ~1M spurious extract
                # jobs + "modified" events). Identity fields are refreshed in
                # BOTH branches instead; only size/mtime/symlink-ness re-extract.
                known.seen = True
                if known.status != ItemStatus.active or is_sidecar or is_symlink:
                    for_search.append(str(known.id))
                changed += 1
                # _WRITE_CHANGED also clears the hashes: they describe the previous
                # bytes. Cleared, they also keep the row on the self-heal path below
                # if this scan dies before its extract jobs are queued; otherwise the
                # next scan finds size and mtime up to date and the change is never
                # extracted.
                changed_rows.append({
                    "row_id": known.id, "v_size": size, "v_mtime": mtime,
                    "v_path": path,  # the mount may have moved
                    "v_nlink": nlink, "v_inode": inode, "v_dev": dev,
                    "v_symlink_target": symlink_target, "v_last_seen": datetime.now(UTC),
                })
                if watch is not None and not is_symlink:
                    watch.modified(rel)
                if not is_sidecar and not is_symlink:
                    pending_extract.append(str(known.id))
                    # old_hash = the prior stored quick_hash; new_hash stays None
                    # (re-hashed async) so hash_change_only rules don't fire here.
                    _capture("modified", rel, str(known.id), old_hash=known.quick_hash)
            else:
                known.seen = True
                now = datetime.now(UTC)
                if inode is None:  # not reported by this mount: keep what is stored
                    nlink, inode, dev = known.nlink, known.inode, known.dev
                back = known.status != ItemStatus.active
                # Identity is kept current without a re-extract: it backfills rows
                # scanned before §27 (NULL) and follows hardlink counts. Nothing is
                # written for a file that is exactly as the last scan left it.
                if (
                    back
                    or known.last_seen_due(now)
                    or path != (known.path or os.path.join(root, rel))
                    or (nlink, inode, dev) != (known.nlink, known.inode, known.dev)
                ):
                    unchanged_rows.append({
                        "row_id": known.id, "v_path": path, "v_nlink": nlink,
                        "v_inode": inode, "v_dev": dev,
                        "v_symlink_target": symlink_target, "v_last_seen": now,
                    })
                if back:
                    revived_ids.append(known.id)
                    for_search.append(str(known.id))
                # committed but never extracted — self-heal (skip sidecars/symlinks
                # and rows whose extract job is already pending).
                if (
                    known.quick_hash is None
                    and not is_sidecar
                    and not is_symlink
                    and str(known.id) not in already_queued
                ):
                    pending_extract.append(str(known.id))

            if seen % FLUSH_EVERY == 0:
                if not await publish_progress():
                    # UI-T13: the between-batch signal now carries two intents.
                    # A "stopping" status (graceful stop) breaks the walk cleanly
                    # and falls through to the RESTRICTED wrap-up below (move
                    # detection + tombstoning skipped); any other non-running
                    # status ("cancelled") aborts immediately, exactly as before.
                    if run.status == "stopping":
                        stop_requested = True
                        break
                    run.stats = {**run.stats, "aborted": True}
                    await notify_scan_progress(session, run.id)
                    await session.commit()
                    return run.stats  # cancelled via API

        await write_rows()

        # --- Roadmap §19: N->0 empty-mount guard -------------------------------
        # `assert_scannable_root` (above) catches a MISSING/unreadable root; the
        # remaining failure mode is a dead FUSE/SMB bind presenting as a
        # readable-but-EMPTY mountpoint — a full walk over it "sees" nothing and
        # would tombstone the entire library. Refuse a FULL scan whose walk
        # observed literally no entries (nothing seen, excluded, or pruned —
        # i.e. the tree was empty, not merely filtered) over a library that
        # previously held active items. A deliberate everything-was-deleted
        # rescan passes `force_empty` (API flag), or the operator disables the
        # guard (FILEARR_SCAN_EMPTY_GUARD=false). The raise routes through the
        # scan_library crash handler: run FAILED with this message, nothing
        # tombstoned (invariant 7 + invariant 4).
        if (
            not stop_requested
            and scope == ""
            and not force_empty
            and get_settings().scan_empty_guard
            and not seen
            and excluded_gate + audit.excluded_filtered + audit.pruned_dirs == 0
        ):
            prior_active = sum(
                1 for it in existing.values() if it.status == ItemStatus.active
            )
            if prior_active:
                raise ScanRootError(
                    f"walk saw an empty tree but the library holds "
                    f"{prior_active} active items — suspected dead/stale mount "
                    f"at {library.root_path!r}; nothing was tombstoned. If the "
                    f"library really was emptied, rescan with force_empty."
                )

        # --- Move/rename detection (T2), BEFORE tombstoning --------------------
        # Candidate tombstones: prior-scan rows that vanished from their rel_path
        # AND carry a quick_hash (sidecars have none, so they are excluded and left
        # to the association pass below). New-item rows (this scan) are hashed on
        # demand inside detect_moves. Unambiguous (quick_hash,size)[+content_hash]
        # matches transfer identity onto the original row and drop the duplicate,
        # so a rename preserves id/tags/user_metadata/external_ids/first_seen.
        # R3 (scoped scans): a candidate must be an item we actually WALKED and so
        # confirmed vanished -- i.e. one *under the scope*. `existing` is the full
        # library map (read-only context for move matching + the association pass
        # below), but a relocation whose source lies OUTSIDE the scope cannot be
        # confirmed gone from a subtree walk, so we neither move nor tombstone it
        # here (that would corrupt a still-present out-of-scope row); the next full
        # scan reconciles a cross-scope move. For a full scan (scope == "") the
        # `_under_scope` guard is identically True, so this is exactly T5.
        # UI-T13 graceful stop: the walk was broken off between batches, so the
        # visited set is PARTIAL. Move detection infers a source is *gone* from
        # the walk not revisiting it, but a "vanished" file may simply be one this
        # partial walk never reached -- so the candidate set is unknowable and we
        # skip move detection entirely (empty candidates => the no-op branch
        # below). The next full scan reconciles any real relocation.
        new_sizes = set(new_item_sizes.values())
        candidate_ids = [] if stop_requested else [
            known.id
            for rel, known in existing.items()
            if not known.seen
            and known.size in new_sizes
            and known.status == ItemStatus.active
            and known.quick_hash is not None
            and _in_scanned_set(rel, scope, is_file=scope_is_file, recursive=recursive)
            and not _is_unreadable(rel, audit.unreadable)
        ]
        moved_out: list = []
        # Ids of new rows that turned out to be a moved file's new location.
        dropped: set[str] = set()
        if candidate_ids:
            # Chunked: a big first scan has >65,535 new ids (PG bind-param cap).
            candidates = await scalars_where_in(session, select(Item), Item.id, candidate_ids)
            sizes = {c.size for c in candidates}
            new_items = await scalars_where_in(
                session, select(Item), Item.id,
                [i for i, size in new_item_sizes.items() if size in sizes],
            )
            move_stats = await detect_moves(
                session,
                candidates,
                new_items,
                full_max_bytes=resolved_policy.full_max_bytes,
                compute_content=resolved_policy.compute_content,
                moved_out=moved_out,
            )
            # Duplicate rows that were deleted by a transfer must not be re-queued
            # for extraction: their bytes now live under the surviving id (with the
            # hashes carried over). `session.deleted`-flushed rows are absent from
            # the session's identity map, so test membership via `not in session`.
            dropped |= {str(n.id) for n in new_items if n not in session}
        else:
            move_stats = {"moved": 0, "move_ambiguous": 0}

        # P8-T5: a relocation is ONE 'moved' event, not a spurious 'created'.
        # Drop the duplicate row's still-buffered created draft, defensively purge
        # any already-persisted (mid-walk batch) created event for the new path,
        # then emit a 'moved' event for the survivor's new location.
        if alert_rules and moved_out:
            try:
                dup_ids = {mo.duplicate_id for mo in moved_out}
                if dup_ids:
                    alert_drafts[:] = [
                        d for d in alert_drafts if d.item_id not in dup_ids
                    ]
                moved_paths = [mo.survivor_rel_path for mo in moved_out]
                if moved_paths:
                    await session.execute(
                        sa_delete(AlertEvent).where(
                            AlertEvent.event_type == "created",
                            AlertEvent.delivered.is_(False),
                            AlertEvent.library_id == library.id,
                            AlertEvent.payload["rel_path"].astext.in_(moved_paths),
                        )
                    )
                for mo in moved_out:
                    _capture("moved", mo.survivor_rel_path, mo.survivor_id)
            except Exception:  # noqa: BLE001
                pass
        # A rename transfers identity onto the SURVIVING row: its id is unchanged
        # (so the reconcile sweep, which compares id sets, sees no drift) but its
        # rel_path/filename/path/path_scope all changed. Nothing re-extracts it
        # (it was never new/changed, and its duplicate — which WAS queued — is
        # deleted), so without an explicit re-index the search doc keeps the OLD
        # path until the nightly full rebuild. Collect the survivor ids and defer
        # a sync_items after the move commit (cross-library survivors already
        # ride pending_extract -> extract -> index, so only intra moves need this).
        move_survivor_ids = [mo.survivor_id for mo in moved_out]
        pending_extract.extend(mo.survivor_id for mo in moved_out if mo.retyped)

        # --- Cross-library move identity (roadmap §13), after the intra pass --
        # New rows the intra-library pass left unmatched are compared against
        # `missing` tombstones in OTHER libraries; a byte-confirmed, unambiguous
        # match revives the tombstone into THIS library (identity preserved
        # across the library boundary) and drops the fresh duplicate. Skipped on
        # a graceful stop for the same partial-walk reason as the intra pass.
        # Ordering vs tombstoning below is immaterial: this pass only touches
        # THIS scan's new rows + other libraries' already-tombstoned rows.
        cross_stats = {"cross_moved": 0, "cross_move_ambiguous": 0}
        if (
            not stop_requested
            and new_item_sizes
            and get_settings().scan_cross_library_moves
        ):
            tomb_sizes = await missing_sizes_elsewhere(session, library.id)
            # Rows the intra pass deleted are not found any more; the rest come
            # back as the same identity-mapped instances.
            remaining_new = await scalars_where_in(
                session, select(Item), Item.id,
                [i for i, size in new_item_sizes.items() if size in tomb_sizes],
            )
            if remaining_new:
                cross_stats, cross_survivors = await detect_cross_library_moves(
                    session,
                    remaining_new,
                    library_id=library.id,
                    full_max_bytes=resolved_policy.full_max_bytes,
                    compute_content=resolved_policy.compute_content,
                    tomb_sizes=tomb_sizes,
                )
                # The survivors need a fresh extract: this library's policy stamp
                # and a search document for the new library and path.
                pending_extract.extend(cross_survivors)
                dropped |= {str(n.id) for n in remaining_new if n not in session}
        if dropped:
            # A deleted duplicate must not reach the extract queue: its bytes now
            # live under the surviving id.
            pending_extract = [i for i in pending_extract if i not in dropped]

        # tombstone unseen files. A candidate whose identity was transferred lives on
        # at its new path, so it is skipped.
        # UI-T13 graceful stop: SKIP tombstoning outright. A partial walk has not
        # visited every path, so "unseen" does NOT prove "gone" -- tombstoning here
        # would mark still-present, merely-unvisited files missing, violating the
        # core integrity property (invariant 4: scans never hard-delete / never
        # false-tombstone). The next scan full diff tombstones whatever is
        # genuinely gone once the whole tree is walked again.
        missing = 0
        gone_paths: list[str] = []
        if not stop_requested:
            moved_ids = set(move_survivor_ids)
            gone: list = []
            for rel, known in existing.items():
                if (
                    not known.seen
                    and known.status == ItemStatus.active
                    and _in_scanned_set(rel, scope, is_file=scope_is_file, recursive=recursive)
                    and not _is_unreadable(rel, audit.unreadable)
                    and str(known.id) not in moved_ids
                ):
                    gone.append(known.id)
                    gone_paths.append(rel)
                    for_search.append(str(known.id))
                    missing += 1
                    _capture("deleted", rel, str(known.id))
            await _mark_missing(session, gone)
        hints = None
        # After a partial walk nothing is known about the files it did not reach.
        if watch is not None and not stop_requested:
            hints = watch.settle(
                full=scope == "", changed=changed, gone=gone_paths, moved=set(move_survivor_ids)
            )
        existing.clear()  # the sidecar pass below loads the library again

        # UI-T13: a graceful stop ends the run "stopped" (terminal); a normal walk
        # ends "finished". The job SUCCEEDS either way (never marked failed), so
        # its queueing locks are released exactly like a completed scan.
        run.status = "stopped" if stop_requested else "finished"
        run.finished_at = datetime.now(UTC)
        # Walk throughput (files/s over the directory walk + diff loop). Uses a
        # monotonic clock so it is immune to wall-clock adjustments; the batched
        # extract jobs run out-of-band on the extract queue and are NOT counted
        # here (that is the queue-depth stat's job).
        walk_elapsed = max(time.monotonic() - walk_started, 1e-6)
        run.stats = {
            "hash_policy": resolved_policy.as_stats(),
            # P2-T6 scope: the subtree this run scanned ("" = full library).
            "scope": scope,
            # W9: the scope kind + recursion mode this run applied.
            "scope_is_file": scope_is_file,
            "recursive": recursive,
            "seen": seen,
            "files_per_s": round(seen / walk_elapsed, 1),
            "walk_seconds": round(walk_elapsed, 2),
            # Total on-disk size walked, plus its throughput. Same clock and same
            # exclusions as files_per_s, so the two are directly comparable.
            "bytes_seen": bytes_seen,
            "bytes_per_s": round(bytes_seen / walk_elapsed),
            # --- why files were not ingested ----------------------------------
            # `excluded` = files the walk SAW and dropped, so
            # `seen + excluded + pruned_files` = files on disk. `pruned_files` is
            # only populated when the library opts into count_pruned_files;
            # otherwise pruned subtrees are never enumerated and the identity is
            # a LOWER BOUND — the usual reason an OS folder count is higher.
            "excluded": excluded_gate + audit.excluded_filtered,
            # Excluded because the library's category/group selection did not
            # admit the file (empty selection = admit everything, so 0 here).
            "excluded_gate": excluded_gate,
            # Excluded by the exclusion spec: presets, exclude_globs, dotfiles.
            "excluded_filtered": audit.excluded_filtered,
            "pruned_dirs": audit.pruned_dirs,
            # A SAMPLE (capped) of pruned directories, so the UI can name the
            # culprits (.git / .venv) instead of reporting a bare count.
            "pruned_paths": audit.pruned_paths,
            # Files inside pruned subtrees. 0 AND unreliable unless
            # count_pruned_files is on — `pruned_counted` says which.
            "pruned_files": audit.pruned_files,
            "pruned_counted": audit.count_pruned,
            "permission_denied": audit.permission_denied,
            "vanished": audit.vanished,
            # `moved` rows were counted as `new` during the walk (they were freshly
            # inserted before we recognised them as relocations); reclassify them.
            # Cross-library revivals were also counted `new` during the walk;
            # like intra moves, they are relocations, not new files.
            "new": new - move_stats["moved"] - cross_stats["cross_moved"],
            "changed": changed,
            "missing": missing,
            "moved": move_stats["moved"],
            "move_ambiguous": move_stats["move_ambiguous"],
            "cross_moved": cross_stats["cross_moved"],
            "cross_move_ambiguous": cross_stats["cross_move_ambiguous"],
            # UI-T13 marker so the API/UI can label a graceful stop distinctly
            # from a full finish (missing/moved are 0 here by construction).
            **({"stopped": True} if stop_requested else {}),
        }
        if alert_rules and alert_drafts:
            try:
                await pipeline.persist_drafts(session, alert_drafts)
            except Exception:  # noqa: BLE001
                pass
            alert_drafts.clear()
        await notify_scan_progress(session, run.id)
        await session.commit()
        # STAGED CRASH-SAFETY (invariant 5 + 7): this is the ONLY defer in staged
        # mode and it runs after EVERY batch commit above, so it can only enqueue
        # committed rows. A run that reaches here is terminal ``finished`` or
        # ``stopped`` (both walked-to-a-clean-stop states) -> defer all accumulated
        # extraction. A CANCELLED or CRASHED scan never reaches this line (it
        # returns/raises earlier), so it defers NOTHING: the strays it committed
        # keep ``quick_hash IS NULL`` and are re-queued by the NEXT scan's in-walk
        # self-heal branch (the ``quick_hash is None`` re-append above; cadence =
        # the library's scan schedule) OR by an operator's retry-extracts action --
        # so no committed item is ever lost, only deferred to the next pass.
        await _defer_extract_batch(pending_extract, str(run.id))
        pending_extract.clear()

        # Before the sidecar pass, which can take long or fail: a warning that comes
        # late or never would let somebody remove files of a disk that is not there.
        if hints is not None:
            try:
                await change_watch.finish(session, library, run.id, hints)
            except Exception:  # noqa: BLE001 - the scan itself is done and committed
                logger.warning("could not check for unusual changes", exc_info=True)
                await session.rollback()
                await session.refresh(run)
                await session.refresh(library)

        # Associate sidecars to their parents + fold NFO metadata into parents.
        # Runs AFTER the batch commits so every parent row is committed and visible
        # (avoids the worker-race the defer-after-commit rule guards against). The
        # pass is idempotent: it recomputes links from the current row set.
        sidecar_stats = await associate_sidecars(
            session, library.id, os.path.dirname(scope) if scope_is_file else scope
        )
        await session.commit()
        # Pop BEFORE persisting stats (could be thousands of ids in JSONB).
        changed_ids = sidecar_stats.pop("changed_ids", [])
        if changed_ids:
            # Parents whose metadata changed via NFO parsing, and sidecars whose
            # link changed: a link flips is_sidecar/sidecar_of in the Meili
            # doc — without this, a newly linked sidecar stays visible in default
            # search until the next nightly rebuild.
            from filearr.tasks.index_sync import sync_items

            for start in range(0, len(changed_ids), 1000):
                await sync_items.defer_async(item_ids=changed_ids[start : start + 1000])
        # Re-index intra-library rename survivors (their location fields changed
        # but id did not, so nothing else refreshes their doc) and the rows collected
        # above (sync_items deletes the document of a missing one). After the commits
        # above, so the new state is what the projection reads.
        already = set(changed_ids)
        resync_ids = [
            i for i in dict.fromkeys(move_survivor_ids + for_search) if i not in already
        ]
        if resync_ids:
            from filearr.tasks.index_sync import sync_items as _sync_rows

            for start in range(0, len(resync_ids), 1000):
                await _sync_rows.defer_async(item_ids=resync_ids[start : start + 1000])
        run.stats = {**run.stats, "sidecars": sidecar_stats}
        await notify_scan_progress(session, run.id)
        await session.commit()
        stats = run.stats
        return stats


async def _pending_extract_item_ids(session, library_id) -> set[str]:
    """Item ids of this library that already have a ``todo``/``doing`` extract
    job. One query per scan (joined through items for the library filter, so a
    large queue for OTHER libraries is not materialised). Best-effort: a missing
    procrastinate schema (fresh DB / unit tests) or any query failure yields an
    empty set — the scan then behaves exactly as before (re-defers; harmless,
    extract is idempotent) rather than failing."""
    try:
        has_jobs = (
            await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
        ).scalar()
        if has_jobs is None:
            return set()
        rows = await session.execute(
            text(
                "SELECT pj.args->>'item_id' FROM procrastinate_jobs pj "
                "JOIN items i ON i.id::text = pj.args->>'item_id' "
                "WHERE pj.task_name = 'filearr.tasks.extract.extract_item' "
                "AND pj.status IN ('todo', 'doing') AND i.library_id = :lib"
            ),
            {"lib": str(library_id)},
        )
        return {r[0] for r in rows.all() if r[0]}
    except Exception:  # noqa: BLE001 — a dedup hint must never fail a scan
        logger.warning("pending-extract lookup failed; self-heal dedup disabled", exc_info=True)
        return set()


async def _defer_extract_batch(item_ids: list[str], scan_run_id: str | None = None) -> None:
    """Batch-defer extract jobs for the given committed rows in ONE round-trip
    (Procrastinate 3.9 ``JobDeferrer.batch_defer_async``), instead of one
    ``defer_async`` per file. This preserves the defer-AFTER-commit contract
    exactly -- callers only invoke it once their batch has been committed -- but
    collapses N INSERTs into a single multi-row INSERT, which matters at 5k+
    files (chunked at ``DEFER_CHUNK`` so a staged scan's whole-library end-defer
    is never one oversized transaction). Extract jobs are enqueued on the
    dedicated ``extract`` queue at a negative priority (UI-T14 ``extract_priority``)
    so a fresh scan/cancel is never starved behind the backlog. No-op on an empty
    list (``batch_defer_async`` requires >=1 job).

    ``scan_run_id`` (T11) is threaded onto each job so the extract worker can
    attribute an ``_extract_error`` back to the ScanRun that enqueued it (best-
    effort atomic counter); it is optional so callers that don't have a run (or
    older tests) keep working."""
    if not item_ids:
        return
    settings = get_settings()
    deferrer = proc_app.configure_task(
        "filearr.tasks.extract.extract_item",
        queue=settings.queue_extract,
        priority=settings.extract_priority,
    )
    # Chunk the multi-row INSERT: a staged scan defers the WHOLE library's
    # extraction here in one call, which could be tens of thousands of rows -- one
    # giant defer transaction is avoided by capping each ``batch_defer_async`` at
    # DEFER_CHUNK ids. The per-batch (non-staged) path passes <=250 ids, so this is
    # a single chunk there (unchanged behaviour).
    for start in range(0, len(item_ids), DEFER_CHUNK):
        chunk = item_ids[start : start + DEFER_CHUNK]
        await deferrer.batch_defer_async(
            *({"item_id": i, "scan_run_id": scan_run_id} for i in chunk)
        )
