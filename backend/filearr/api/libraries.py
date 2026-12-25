import logging
import os
import re
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, literal, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from filearr import audit, missing_files, report_store, share_map
from filearr.api.scan_paths import _normalize_rel_path
from filearr.config import get_settings
from filearr.db import get_session
from filearr.errors import collect_retryable_items, extract_error_count, failing_items
from filearr.models import (
    AlertEvent,
    AlertRule,
    Item,
    ItemStatus,
    Library,
    PathGrant,
    Removal,
    ScanPath,
    ScanRun,
)
from filearr.presets import PRESET_BUNDLES
from filearr.schedule import InvalidCronError, is_network_path, validate_cron
from filearr.schemas import (
    FailingItem,
    FolderCopiesResponse,
    LastScan,
    LibraryIn,
    LibraryOut,
    LibraryUpdate,
    TargetedScanIn,
    TreeResponse,
)
from filearr.security import PermissionContext, require_permission, require_scope
from filearr.worker import (
    SCAN_TASK_NAME,
    defer_delete_docs,
    defer_extract,
    defer_rehash_library,
    defer_scan,
    open_pool_if_needed,
    scan_job_pending,
)

logger = logging.getLogger("filearr.libraries")

router = APIRouter()


async def _refuse_during_maintenance(session: AsyncSession) -> None:
    """409 for manual scan triggers while global maintenance mode is active —
    the whole point of the mode is a quiet system; an operator who really wants
    the scan turns the mode off first (one console toggle)."""
    from filearr import maintmode

    state = await maintmode.get_state(session)
    if state["active"]:
        why = f" ({state['reason']})" if state["reason"] else ""
        raise HTTPException(
            409,
            "maintenance mode is active"
            f"{why} — scans are suspended; disable it on the Jobs page "
            "(or POST /api/v1/system/maintenance-mode) to scan now",
        )


def _library_out(
    library: Library,
    last_scan: "LastScan | None" = None,
    last_scoped_scan: "LastScan | None" = None,
) -> LibraryOut:
    """Serialize a Library ORM row to LibraryOut, annotating the OPS-T7 effective
    share prefix (manual override wins; else the deploy mount map covering the
    library root; else none) so callers never hand-maintain ``share_prefix``."""
    out = LibraryOut.model_validate(library)
    value, source = share_map.effective_library_share(library.share_prefix, library.root_path)
    out.share_prefix_effective = value
    out.share_prefix_source = source
    # UI-T15: the Windows-UNC counterpart alongside the URL-ish effective prefix.
    loc, _src = share_map.effective_library_share_location(
        library.share_prefix, library.root_path
    )
    out.share_unc_effective = loc.unc
    if last_scan is not None:
        out.last_scan = last_scan
    if last_scoped_scan is not None:
        out.last_scoped_scan = last_scoped_scan
    return out

# Folder-browse (UI-T12) caps. Folders are capped so a pathological flat tree
# can't return an unbounded distinct-segment list; items are paginated.
_TREE_FOLDER_CAP = 500
_TREE_ITEMS_MAX = 500


def _normalize_browse_path(rel: str | None) -> str:
    """Normalise + validate a browse ``rel_path`` (security-critical, mirrors
    scan_paths._normalize_rel_path).

    Returns a posix-separated, slash-trimmed relative path ('' = library root).
    Raises HTTP 422 on any traversal / absolute / NUL / malformed input BEFORE it
    is interpolated into a LIKE prefix."""
    if rel is None:
        return ""
    # Exactly the name on the disk: "Trip " and "a\\b" are other folders than "Trip"
    # and "a/b", and the missing files of the folder asked for may be removed.
    if "\x00" in rel:
        raise HTTPException(422, "path must not contain NUL")
    if rel.startswith(("/", "\\")):
        raise HTTPException(422, "path must be relative, not absolute")
    if re.match(r"[A-Za-z]:([\\/]|$)", rel):
        raise HTTPException(422, "path must be relative, not a drive path")
    norm = rel.strip("/")
    if norm == "":
        return ""
    for seg in norm.split("/"):
        if seg in ("", ".", ".."):
            raise HTTPException(
                422,
                "path must be a normalized relative path "
                "(no empty, '.', or '..' segments)",
            )
    return norm


def _validate_schedule_fields(scan_cron: str | None, watch_mode: bool, root_path: str) -> None:
    """Enforce T5 write-time rules, raising HTTP 422 on violation:

      * scan_cron (when set) must be a cronsim-parseable expression; empty/null
        disables scheduling and is allowed.
      * watch_mode may only be enabled for a LOCAL root — inotify is unreliable
        over SMB/NFS/FUSE-remote, so a network root is refused server-side.
    """
    if scan_cron is not None and scan_cron.strip():
        try:
            validate_cron(scan_cron)
        except InvalidCronError as exc:
            raise HTTPException(422, f"invalid scan_cron: {exc}") from exc
    if watch_mode and is_network_path(root_path):
        raise HTTPException(
            422,
            "watch_mode requires a local filesystem path; "
            f"{root_path!r} is on a network mount (SMB/NFS/FUSE) where inotify is "
            "unreliable. Use scan_cron for network libraries.",
        )


def _resolve_scan_target(root_path: str, rel: str) -> tuple[bool, bool]:
    """Resolve a W9 targeted-scan ``rel`` under ``root_path`` from disk, returning
    ``(exists, is_file)``. Sync helper so the async endpoint keeps ``os.path`` calls
    out of the coroutine (ASYNC240), mirroring ``scan_paths._validate_scan_path``.
    ``rel == ""`` resolves to the library root itself (a directory)."""
    abs_path = os.path.join(root_path, rel) if rel else root_path
    return os.path.exists(abs_path), os.path.isfile(abs_path)


def _validate_preset_entries(names: list[str]) -> None:
    """P2-T5: enforce preset-name validity, raising HTTP 422 on violation.

      * A positive entry must be a known bundle in ``PRESET_BUNDLES``.
      * A negative sentinel ``-name`` opts a library out of a *default-on* bundle
        (the only bundles active without being explicitly listed). Negating a
        non-default or unknown bundle is nonsensical -- there is nothing to
        disable -- and is rejected, so a typo like ``-node_modules_bild`` fails
        loudly instead of silently no-op'ing at scan time.
    """
    bad: list[str] = []
    for entry in names:
        if entry.startswith("-"):
            bundle = PRESET_BUNDLES.get(entry[1:])
            if bundle is None or not bundle.default_enabled:
                bad.append(entry)
        elif entry not in PRESET_BUNDLES:
            bad.append(entry)
    if bad:
        raise HTTPException(422, f"unknown or invalid preset(s): {', '.join(bad)}")


# Postgres' default name for the baseline's unnamed ``UniqueConstraint('name')``.
_LIBRARY_NAME_CONSTRAINT = "libraries_name_key"


def _is_duplicate_name(exc: IntegrityError) -> bool:
    """True only for a unique violation (23505) on ``libraries_name_key``."""
    orig = exc.orig
    if getattr(orig, "sqlstate", None) != "23505":
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == _LIBRARY_NAME_CONSTRAINT


async def _commit_unique_name(session: AsyncSession, name: str) -> None:
    """Commit a library create/update, mapping a unique violation on the
    ``libraries.name`` constraint to a 409 the form can show beside the Name
    field (B3). Any other IntegrityError (a different constraint, a NOT NULL or
    FK violation) is re-raised untouched -- it is a bug, not a duplicate name."""
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if _is_duplicate_name(exc):
            raise HTTPException(409, f'a library named "{name}" already exists') from exc
        raise


@router.get("", response_model=list[LibraryOut], dependencies=[Depends(require_scope("read"))])
async def list_libraries(session: AsyncSession = Depends(get_session)):
    """List libraries, each annotated with its most-recent scans (FIX-10, B10).

    ``last_scan`` (newest FULL run) and ``last_scoped_scan`` (newest scoped run)
    are sourced per-library directly from ``scan_runs`` via ``DISTINCT ON
    (library_id)`` queries (no N+1), so the Libraries page's "Last scan" column
    survives worker restarts / redeploys and is NOT subject to the capped, global
    ``GET /scans`` feed. Terminal non-``finished`` runs (failed/stopped/cancelled)
    are surfaced too, so a failed last scan shows its status instead of "never
    ran"."""
    libraries = (await session.execute(select(Library))).scalars().all()

    async def _latest(scoped: bool) -> dict:
        # DISTINCT ON keeps the first row per library after ordering by
        # (library_id, started_at DESC) -- i.e. the newest of that scope.
        scope = ScanRun.rel_path.isnot(None) if scoped else ScanRun.rel_path.is_(None)
        runs = (
            await session.execute(
                select(ScanRun)
                .where(scope)
                .distinct(ScanRun.library_id)
                .order_by(ScanRun.library_id, ScanRun.started_at.desc())
            )
        ).scalars().all()
        return {run.library_id: run for run in runs}

    by_library = await _latest(scoped=False)
    scoped_by_library = await _latest(scoped=True)
    # Roadmap §17: rolling per-library walk-throughput median over recent
    # finished FULL scans (scoped runs walk subtrees of arbitrary size — their
    # files/s is not comparable). One grouped aggregate, same 30-day window as
    # jobs_stats.scan_throughput.
    medians: dict = {}
    try:
        rows = await session.execute(
            text(
                "SELECT library_id, "
                "       percentile_cont(0.5) WITHIN GROUP "
                "         (ORDER BY (stats->>'files_per_s')::float) AS median, "
                "       count(*) AS runs "
                "FROM scan_runs "
                "WHERE status = 'finished' AND rel_path IS NULL "
                "  AND stats ? 'files_per_s' "
                "  AND started_at > now() - interval '30 days' "
                "GROUP BY library_id"
            )
        )
        medians = {r.library_id: (float(r.median), int(r.runs)) for r in rows}
    except Exception:  # noqa: BLE001 — the annotation must never break listing
        medians = {}
    # Agent-owned annotation: central never scans these libraries, so instead
    # of a (rightly) empty last_scan the console shows the owning agent's
    # replication heartbeat + reconcile watermark. One IN-query, best-effort.
    agent_rows: dict = {}
    agent_ids = {
        lib.source_agent_id for lib in libraries if lib.source_agent_id is not None
    }
    if agent_ids:
        try:
            from filearr.agentsync import agent_status
            from filearr.models import Agent

            agent_rows = {
                a.id: a
                for a in (
                    await session.execute(select(Agent).where(Agent.id.in_(agent_ids)))
                ).scalars()
            }
        except Exception:  # noqa: BLE001 — annotation only, never break listing
            agent_rows = {}

    def _last_scan(run: ScanRun | None, library_id) -> LastScan | None:
        if run is None:
            return None
        stats = run.stats or {}
        # §17: the median covers FULL runs only, so it rides only on a full run
        # — a scoped run's subtree files/s is not comparable (B10).
        median, runs = (
            (medians.get(library_id) or (None, 0)) if run.rel_path is None else (None, 0)
        )
        return LastScan(
            id=run.id,
            rel_path=run.rel_path,
            error=stats.get("error"),
            reconcile_note=stats.get("reconcile_note"),
            started_at=run.started_at,
            finished_at=run.finished_at,
            status=run.status,
            seen=stats.get("seen"),
            new=stats.get("new"),
            changed=stats.get("changed"),
            missing=stats.get("missing"),
            # Why enumerated files were skipped — lets the Libraries page
            # explain a gap between the OS folder count and the item count.
            excluded=stats.get("excluded"),
            excluded_gate=stats.get("excluded_gate"),
            excluded_filtered=stats.get("excluded_filtered"),
            pruned_dirs=stats.get("pruned_dirs"),
            permission_denied=stats.get("permission_denied"),
            bytes_seen=stats.get("bytes_seen"),
            pruned_files=stats.get("pruned_files"),
            pruned_counted=stats.get("pruned_counted"),
            pruned_paths=stats.get("pruned_paths"),
            # §17 throughput annotation (this run's own rate rides along for
            # the comparison with the full-scan median).
            files_per_s=stats.get("files_per_s"),
            median_files_per_s=median,
            throughput_runs=runs,
        )

    out: list[LibraryOut] = []
    for library in libraries:
        lo = _library_out(
            library,
            _last_scan(by_library.get(library.id), library.id),
            _last_scan(scoped_by_library.get(library.id), library.id),
        )
        agent = agent_rows.get(library.source_agent_id)
        if agent is not None:
            lo.agent_name = agent.name
            lo.agent_status = agent_status(agent)
            lo.agent_last_seen_at = agent.last_seen_at
            lo.agent_last_reconcile_at = agent.last_reconcile_at
        out.append(lo)
    return out


@router.get("/hash-status", dependencies=[Depends(require_scope("read"))])
async def libraries_hash_status(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Per-library hash-staleness report — the data behind the Libraries-page
    re-hash prompt.

    ``stale`` counts active items whose ``policy_version`` was stamped under an
    OLD provenance scheme (``NOT LIKE '<current>:%'``) — i.e. their stored
    quick/mid/content hashes predate the current hashing behaviour
    (``provenance.HASH_IMPL_VERSION``). NULL ``policy_version`` rows are
    excluded: those are simply not-yet-extracted and the normal extract
    pipeline owns them. Agent-owned libraries always report ``stale: 0`` here
    (agentsync never stamps ``policy_version``); their hash currency is the
    agent's own concern (``HashSchemeVersion`` + the ``rehash_sweep`` command
    on the Agents page), which ``agent_owned`` lets the UI say.

    ``rehash_pending`` is true while a light re-hash job for the library is
    queued or running, so the UI can show progress instead of a second button.
    """
    from filearr.provenance import _SCHEME

    libs = (await session.execute(select(Library))).scalars().all()
    counts = dict(
        (
            await session.execute(
                select(Item.library_id, func.count())
                .where(
                    Item.status == ItemStatus.active,
                    Item.policy_version.isnot(None),
                    ~Item.policy_version.like(f"{_SCHEME}:%"),
                )
                .group_by(Item.library_id)
            )
        ).all()
    )
    # to_regclass guards a DB without the procrastinate schema (fresh DB / unit
    # tests without the queue) — same convention as retry_extracts below.
    has_jobs = (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar()
    pending: set[str] = set()
    if has_jobs is not None:
        rows = await session.execute(
            text(
                "SELECT DISTINCT args->>'library_id' FROM procrastinate_jobs "
                "WHERE task_name = 'filearr.worker.rehash_library' "
                "AND status IN ('todo', 'doing')"
            )
        )
        pending = {r[0] for r in rows if r[0]}
    return [
        {
            "library_id": str(lib.id),
            "name": lib.name,
            "agent_owned": lib.source_agent_id is not None,
            "stale": int(counts.get(lib.id, 0)),
            "rehash_pending": str(lib.id) in pending,
            "hash_scheme": _SCHEME,
        }
        for lib in libs
    ]


@router.post("", response_model=LibraryOut, status_code=201,
             dependencies=[Depends(require_scope("admin"))])
async def create_library(body: LibraryIn, session: AsyncSession = Depends(get_session)):
    # Normalise empty-string cron to null (both mean "scheduling disabled").
    scan_cron = body.scan_cron.strip() if body.scan_cron and body.scan_cron.strip() else None
    _validate_schedule_fields(scan_cron, body.watch_mode, body.root_path)
    _validate_preset_entries(body.enabled_presets)
    # mode="json" flattens the HashPolicy enum to its string value for the Text
    # column (pydantic 'gt=0' already rejected a non-positive hash_full_max_bytes).
    data = body.model_dump(mode="json")
    data["scan_cron"] = scan_cron
    library = Library(**data)
    session.add(library)
    await _commit_unique_name(session, body.name)
    await session.refresh(library)
    await report_store.forget(session)  # it is not in the stored rows
    return _library_out(library)


@router.patch("/{library_id}", response_model=LibraryOut,
              dependencies=[Depends(require_scope("admin"))])
async def update_library(
    library_id: uuid.UUID, body: LibraryUpdate, session: AsyncSession = Depends(get_session)
):
    """Partial update. Absent fields are untouched. scan_cron/watch_mode edits are
    re-validated; the running scheduler tick and watch supervisor pick up the new
    config on their next iteration (no worker restart)."""
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")

    # T7 fix: build the patch set from ``model_fields_set`` explicitly rather than
    # relying on ``exclude_unset``. This distinguishes "field absent" (leave
    # untouched) from "field present and null" (clear it) unambiguously, so an
    # explicit ``{"hash_full_max_bytes": null}`` reliably nulls the column
    # (falling back to the global full-hash ceiling) instead of being silently
    # dropped. ``mode="json"`` flattens the HashPolicy enum to its string value.
    dumped = body.model_dump(mode="json")
    fields = {name: dumped[name] for name in body.model_fields_set}
    if "scan_cron" in fields:
        cron = fields["scan_cron"]
        fields["scan_cron"] = cron.strip() if cron and cron.strip() else None

    # Effective values after applying the patch, for validation.
    eff_cron = fields.get("scan_cron", library.scan_cron)
    eff_watch = fields.get("watch_mode", library.watch_mode)
    eff_root = fields.get("root_path", library.root_path)
    # P5-T4: an agent-owned library is never scanned/watched centrally, so its
    # scan schedule + watch-mode controls are rejected (the scheduler tick and the
    # watch supervisor already exclude it; this stops the config being set at all).
    if library.source_agent_id is not None and (eff_watch or (eff_cron and eff_cron.strip())):
        raise HTTPException(
            422,
            "this library is owned by a remote agent; scan scheduling and watch "
            "mode do not apply to replicated content",
        )
    if library.source_agent_id is not None and fields.get("verify_files"):
        raise HTTPException(422, "Agent libraries are checked by their agent.")
    _validate_schedule_fields(eff_cron, eff_watch, eff_root)
    # W8-B taxonomy-gating fields are NOT NULL; coerce an explicit null to [] (the
    # documented "clear all / include everything" value).
    for _gate in ("enabled_categories", "enabled_groups"):
        if _gate in fields:
            fields[_gate] = fields[_gate] or []
    # P2-T5 indexing-control fields. Coerce an explicit null to [] (the columns
    # are NOT NULL, and `[]` is the documented "clear all" value), then validate.
    if "enabled_presets" in fields:
        fields["enabled_presets"] = fields["enabled_presets"] or []
        _validate_preset_entries(fields["enabled_presets"])

    # R8: remember the pre-patch GPS exposure so a CHANGE can trigger the
    # re-projection below. Read before the setattr loop — afterwards it is gone.
    gps_was = bool(library.expose_gps)
    name_was = library.name

    for key, value in fields.items():
        setattr(library, key, value)
    await _commit_unique_name(session, library.name)
    await session.refresh(library)
    if library.name != name_was:
        await report_store.forget(session)  # the stored rows carry the old name

    # R8 — the ``expose_gps`` flip must reach the search index, in BOTH directions.
    #
    # Turning it OFF is the security-critical one: the Meili documents already
    # written for this library carry a ``_geo`` point, and the incremental sync path
    # writes through Meili's add-or-UPDATE (merge) endpoint, so those points would
    # SURVIVE an ordinary re-sync and keep answering ``_geoRadius`` queries with the
    # very locations the operator just forbade (CWE-1230). ``reproject_library``
    # rewrites each document with add-or-REPLACE semantics, so the omitted ``_geo``
    # is genuinely dropped. Turning it ON runs the same job so the flag's two states
    # are symmetric and the map is populated without waiting for a rescan.
    #
    # The gate itself is unchanged and still lives in exactly two places
    # (``exif.strip_gps`` + this ``Library.expose_gps`` column) — this is only the
    # cache-invalidation for the disposable projection (invariant 1).
    if "expose_gps" in fields and bool(library.expose_gps) != gps_was:
        from filearr.tasks.index_sync import reproject_library

        try:
            async with open_pool_if_needed():
                await reproject_library.defer_async(library_id=str(library.id))
        except Exception:  # noqa: BLE001 - the flag change itself must still land
            # The column is the source of truth and is already committed, so every
            # NEW projection honours it immediately; only the backfill of existing
            # documents is delayed. Log loudly and point at the manual remedy —
            # failing the PATCH would leave the operator unable to even record the
            # decision when the queue is down.
            logger.exception(
                "library %s: expose_gps changed to %s but the index re-projection "
                "could not be queued; run POST /api/v1/system/rebuild-index (or "
                "retry the PATCH) so already-indexed documents pick up the change",
                library.id,
                library.expose_gps,
            )
    return _library_out(library)


@router.get(
    "/{library_id}/tree",
    response_model=TreeResponse,
)
async def browse_tree(
    library_id: uuid.UUID,
    path: str = Query(default="", description="rel_path to browse ('' = root)"),
    limit: int = 100,
    offset: int = 0,
    folders_offset: int = 0,
    session: AsyncSession = Depends(get_session),
    ctx: PermissionContext = Depends(require_permission("search_metadata")),
) -> dict:
    """UI-T12 in-page folder navigation.

    Returns the immediate child folders of ``path`` plus the files whose
    containing directory IS ``path`` (paginated). ``folders`` are the distinct
    next path segments among items nested below ``path``; ``items`` are the rows
    whose ``rel_path`` dirname equals ``path`` exactly. Sidecars (they follow
    their parent) and trashed tombstones are excluded from both. ``path`` is
    normalised + traversal-checked (422 on ``..``/absolute/NUL) before it is used."""
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")

    norm = _normalize_browse_path(path)
    limit = max(1, min(limit, _TREE_ITEMS_MAX))
    offset = max(0, offset)
    # P6-T4: a scoped principal only sees folders/files they can read. The RBAC
    # predicate is literal-bound (ltree-alphabet-only, injection-safe) and spliced
    # into every query below. "" => unrestricted (admin/apikey/auth-off).
    from filearr import folders as folder_sql
    from filearr import rbac_sql

    scope = rbac_sql.compile_scope_fragment(ctx.sql_clause())
    folders_offset = max(0, folders_offset)
    folders, folders_total = await folder_sql.subfolders(
        session, library_id, norm, scope, limit=_TREE_FOLDER_CAP, offset=folders_offset
    )
    total_items, missing_items, item_rows = await folder_sql.files_in(
        session, library_id, norm, scope, limit=limit, offset=offset
    )
    items = [
        {
            "id": r.id,
            "rel_path": r.rel_path,
            "filename": r.filename,
            "file_category": r.file_category,
            "file_group": r.file_group,
            "size": r.size,
            "title": r.title,
            "year": r.year,
            "status": r.status,
            "mtime": r.mtime,
        }
        for r in item_rows
    ]

    return {
        "library_id": str(library_id),
        "library_name": library.name,
        "path": norm,
        "folders": folders,
        "folders_total": folders_total,
        "folders_offset": folders_offset,
        "items": items,
        "total_items": total_items,
        "missing_items": missing_items,
    }


@router.get("/{library_id}/folder-copies", response_model=FolderCopiesResponse)
async def folder_copies_view(
    library_id: uuid.UUID,
    path: str = Query(default="", description="rel_path of the folder ('' = whole library)"),
    session: AsyncSession = Depends(get_session),
    ctx: PermissionContext = Depends(require_permission("search_metadata")),
) -> dict:
    """Is this folder kept elsewhere too? Counts the files in ``path`` (subfolders
    included) with an identical copy outside it, in any library the caller can see, and
    lists the largest without one. Compares stored checksums; 504 when it takes too long."""
    from psycopg.errors import QueryCanceled
    from sqlalchemy.exc import OperationalError

    from filearr import folder_copies

    if await session.get(Library, library_id) is None:
        raise HTTPException(404, "Library not found")
    norm = _normalize_browse_path(path)
    timeout_s = get_settings().report_page_timeout_s
    if timeout_s > 0:
        await session.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"),
            {"ms": str(int(timeout_s * 1000))},
        )
    try:
        return await folder_copies.check(session, library_id, norm, ctx.sql_clause())
    except OperationalError as exc:
        if not isinstance(exc.orig, QueryCanceled):
            raise
        await session.rollback()
        raise HTTPException(504, "This folder is too large to compare. Try a subfolder.") from exc


@router.get(
    "/{library_id}/diagnose",
    dependencies=[Depends(require_scope("write"))],
)
async def library_diagnose(
    library_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The "why is this library red?" report (2026-08-16): ordered VERDICTS
    (severity, cause, evidence, what to do, doc anchor) built from a bounded
    root-path probe, the recent scan runs, the extraction-error breakdown, the
    library's failed jobs, the owning agent's status and matching log lines.
    Read-only and best-effort: a probe that fails becomes a verdict. Write scope
    because it reveals container paths, mount details and log excerpts.
    See docs-site/troubleshooting/library-failures.md."""
    from filearr import diagnose

    lib = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if lib is None:
        raise HTTPException(404, "Library not found")
    return await diagnose.diagnose_library(session, lib)


@router.get(
    "/{library_id}/errors",
    dependencies=[Depends(require_scope("read"))],
)
async def library_errors(
    library_id: uuid.UUID,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """T11: extraction-error surface for a library.

    Returns the live authoritative error ``count`` (GIN-indexed aggregate over
    ``items.metadata ? '_extract_error'``) plus a paginated list of the failing
    ``items`` (id / rel_path / sanitized error). ``limit`` is capped at 100 so a
    caller can't request an unbounded page. 404 if the library is unknown."""
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    count = await extract_error_count(session, str(library_id))
    items = await failing_items(session, str(library_id), limit=limit, offset=offset)
    return {
        "library_id": str(library_id),
        "count": count,
        "items": [FailingItem(**i).model_dump(mode="json") for i in items],
    }


@router.post(
    "/{library_id}/retry-extracts",
    dependencies=[Depends(require_scope("write"))],
)
async def retry_extracts(
    library_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    """Requeue extraction for every item in a library that previously failed.

    Two populations are covered (belt and braces):

    * **class A/D items** — extraction ran but recorded a ``_extract_error`` in
      ``metadata`` (bad tag value, unreadable date, ...). These have
      ``quick_hash`` SET, so the null-quick_hash self-heal would NOT requeue
      them; this action clears the ``_extract_error`` key (single ``metadata -
      '_extract_error'`` UPDATE) and re-defers them.
    * **class B items** — the extract *job* died at commit on bad file data and
      rolled back, leaving ``quick_hash`` NULL. The existing self-heal already
      covers these, but we include them here too so one button fully drains the
      backlog; duplicate defers are harmless (idempotent extract).

    Only ``active`` items are touched. Returns the number of items requeued.
    """
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")

    # FIX-1 anti-join + marker clearing live in errors.collect_retryable_items
    # (shared with the global POST /system/retry-extracts drain).
    ids = await collect_retryable_items(session, str(library_id))
    await session.commit()

    await defer_extract(ids)
    return {"library_id": str(library_id), "retried": len(ids)}


# Pending procrastinate jobs attributable to one library (B16/B17). Two shapes
# are reliably attributable: jobs whose args carry ``library_id`` (scan_library,
# rehash_library, reproject_library, associate_agent_library) and jobs whose
# args carry a single ``item_id`` of one of the library's items (extract_item,
# thumb_item, embed_item, chunk_item). Batch jobs keyed by an ``item_ids`` list
# (index_sync.sync_items) are NOT counted — attributing them would mean
# unnesting every queued id list. ``aborting`` counts as in flight.
_PENDING_JOBS_SQL = """
SELECT
  count(*) FILTER (WHERE j.task_name = :scan_task) AS scan_jobs,
  count(*) AS jobs
FROM procrastinate_jobs j
WHERE j.status IN ('todo', 'doing', 'aborting')
  AND (
        j.args->>'library_id' = :lib
     OR j.args->>'item_id' IN (SELECT i.id::text FROM items i WHERE i.library_id = :lib_uuid)
      )
"""

_SCAN_JOB_PENDING_SQL = """
SELECT 1 FROM procrastinate_jobs
WHERE task_name = :scan_task
  AND status IN ('todo', 'doing', 'aborting')
  AND args->>'library_id' = :lib
LIMIT 1
"""


async def _has_job_queue(session: AsyncSession) -> bool:
    """False on a DB without the procrastinate schema (fresh DB / unit tests) —
    same ``to_regclass`` convention as hash-status/retry_extracts."""
    return (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar() is not None


async def _get_library(session: AsyncSession, library_id: uuid.UUID) -> Library:
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")
    return library


class MissingFolderIn(BaseModel):
    path: str = Field(default="", max_length=4096, description="'' = the whole library")
    seen_at: AwareDatetime = Field(description="``seen_at`` of the preview that was agreed to.")


def _removal_out(r) -> dict:
    return {
        "id": str(r.id), "folder": r.folder, "files": r.files, "bytes": r.bytes,
        "removed_at": r.removed_at,
        "deleted_after": r.removed_at + timedelta(days=get_settings().recycle_retention_days),
    }


@router.get("/{library_id}/missing", dependencies=[Depends(require_scope("admin"))])
async def missing_preview(
    library_id: uuid.UUID,
    path: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The files of a folder that are gone from the disk, for the question before
    they are removed from the catalog; and the removals that can still be undone."""
    await _get_library(session, library_id)
    found = await missing_files.preview(session, library_id, _normalize_browse_path(path))
    done = await missing_files.removals(session, library_id)
    return {**found, "removals": [_removal_out(r) for r in done]}


@router.post(
    "/{library_id}/missing/remove",
    dependencies=[Depends(require_scope("admin"))],
)
async def missing_remove(
    library_id: uuid.UUID,
    body: MissingFolderIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Remove the entries of a folder's missing files from the catalog. No file is
    touched; it can be undone until the purge. Only files the preview counted: missing for
    a day or longer when it was made. 409 while a warning about unusual changes is open."""
    await _get_library(session, library_id)
    folder = _normalize_browse_path(body.path)
    try:
        row = await missing_files.remove(
            session, library_id, folder, getattr(request.state, "actor", None), body.seen_at
        )
    except missing_files.WarningOpen as exc:
        raise HTTPException(
            409,
            "a warning about unusual changes is open for this library: look at it on the "
            "Health page first",
        ) from exc
    except missing_files.NothingLeft as exc:
        raise HTTPException(409, "no file is missing here (any more)") from exc
    out = _removal_out(row)
    await report_store.forget(session, "vanished_files", "library_health")
    await audit.emit(
        audit.MISSING_REMOVED, request=request,
        details={"library_id": str(library_id), "folder": folder, "files": out["files"]},
    )
    return out


@router.post(
    "/{library_id}/removals/{removal_id}/undo",
    dependencies=[Depends(require_scope("admin"))],
)
async def removal_undo(
    library_id: uuid.UUID,
    removal_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Bring the entries of a removal back, as missing files."""
    row = await session.get(Removal, removal_id, with_for_update=True)
    if row is None or row.library_id != library_id:
        raise HTTPException(404, "removal not found")
    folder = row.folder
    files = await missing_files.restore(session, row)
    await report_store.forget(session, "vanished_files", "library_health")
    await audit.emit(
        audit.MISSING_REMOVAL_UNDONE, request=request,
        details={"library_id": str(library_id), "folder": folder, "files": files},
    )
    return {"files": files}


@router.get(
    "/{library_id}/delete-impact",
    dependencies=[Depends(require_scope("admin"))],
)
async def library_delete_impact(
    library_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    """What ``DELETE /libraries/{id}`` would remove (B16), for the confirm
    dialog. Same admin scope as the delete itself.

    Counts rows the FK ``ON DELETE CASCADE`` removes with the library: ``items``,
    ``scan_runs``, ``alert_rules`` scoped to it and ``alert_events`` of those
    rules (other rules' events about this library survive with
    ``library_id`` nulled), RBAC ``path_grants``, and hot folders
    (``scan_paths``). ``pending_jobs`` counts queued/running jobs attributable to
    the library (args ``library_id``, or a single ``item_id`` of its items;
    ``item_ids``-list batch jobs such as index sync are not attributable and not
    counted); ``scan_job_pending`` is true while a scan job is queued or running
    — the delete refuses (409) in that state. Both are 0/false on a DB without
    the job queue."""
    library = await _get_library(session, library_id)

    async def _count(stmt) -> int:
        return int((await session.execute(stmt)).scalar_one())

    rule_ids = select(AlertRule.id).where(AlertRule.library_id == library_id)
    impact = {
        "library_id": str(library_id),
        "name": library.name,
        "items": await _count(
            select(func.count()).select_from(Item).where(Item.library_id == library_id)
        ),
        "scan_runs": await _count(
            select(func.count()).select_from(ScanRun).where(ScanRun.library_id == library_id)
        ),
        "alert_rules": await _count(
            select(func.count()).select_from(AlertRule).where(AlertRule.library_id == library_id)
        ),
        "alert_events": await _count(
            select(func.count())
            .select_from(AlertEvent)
            .where(AlertEvent.rule_id.in_(rule_ids))
        ),
        "path_grants": await _count(
            select(func.count()).select_from(PathGrant).where(PathGrant.library_id == library_id)
        ),
        "scan_paths": await _count(
            select(func.count()).select_from(ScanPath).where(ScanPath.library_id == library_id)
        ),
        "pending_jobs": 0,
        "scan_job_pending": False,
    }
    if await _has_job_queue(session):
        row = (
            await session.execute(
                text(_PENDING_JOBS_SQL),
                {"scan_task": SCAN_TASK_NAME, "lib": str(library_id), "lib_uuid": library_id},
            )
        ).one()
        impact["pending_jobs"] = int(row.jobs)
        impact["scan_job_pending"] = bool(row.scan_jobs)
    return impact


@router.delete(
    "/{library_id}",
    status_code=204,
    dependencies=[Depends(require_scope("admin"))],
)
async def delete_library(
    library_id: uuid.UUID,
    confirm: str = Query(
        ...,
        description="Must exactly equal the library name -- a typed-name confirmation "
        "for this intentional hard-delete.",
    ),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """UI-T2: hard-delete a library (admin scope).

    This is the ONE intentional hard-delete in the product; the scan invariant
    ("scans never hard-delete -- tombstone instead") is untouched -- this is an
    explicit operator action, not a scan.

    Guardrails, in order:
      * 404 if the library is unknown.
      * 422 unless ``?confirm=`` exactly matches the library name (typed-name
        confirmation -- guards against deleting the wrong library).
      * 409 while any ScanRun for it is ``running``/``stopping``, OR any scan job
        for it (full or scoped) is queued/running (B17) -- a queued job would
        otherwise start against a vanished library, and deleting mid-scan would
        race the scan worker and orphan its writes.

    On success the row is deleted in-request; Postgres FK ``ON DELETE CASCADE``
    removes the library's items, scan_runs, scan_paths, alert rules (+ their
    events), path grants and item_versions (see ``GET .../delete-impact``). The
    Meilisearch projection is pruned by EXPLICIT document id in deferred
    ``index_sync.delete_documents`` jobs (B17): the item ids are collected BEFORE
    the DB delete (the rows are gone afterwards) and the jobs are deferred only
    AFTER the commit (invariant 5) so a failed commit never removes live docs. A
    failed defer is logged; the hourly ``reconcile_meili`` sweep removes the
    orphans. Returns 204."""
    library = await _get_library(session, library_id)

    # Typed-name confirmation (exact match, no trimming/casefold -- a mismatch is
    # a refusal, not a coercion).
    if confirm != library.name:
        raise HTTPException(
            422,
            "confirm must exactly match the library name to delete it "
            f"(expected {library.name!r})",
        )

    # Refuse while a scan is in flight for this library.
    running = (
        await session.execute(
            select(func.count())
            .select_from(ScanRun)
            .where(ScanRun.library_id == library_id,
            ScanRun.status.in_(("running", "stopping")))
        )
    ).scalar_one()
    if running:
        raise HTTPException(
            409,
            "cannot delete a library while a scan is running; cancel or wait for "
            "the scan to finish first",
        )
    if await _has_job_queue(session):
        queued = (
            await session.execute(
                text(_SCAN_JOB_PENDING_SQL),
                {"scan_task": SCAN_TASK_NAME, "lib": str(library_id)},
            )
        ).first()
        if queued is not None:
            raise HTTPException(
                409,
                "cannot delete a library while a scan job for it is queued or "
                "running; cancel it on the Jobs page or wait for it to finish first",
            )

    # Collect item ids for the Meili prune BEFORE the cascade removes the rows.
    item_ids = [
        str(i)
        for i in (
            await session.execute(select(Item.id).where(Item.library_id == library_id))
        ).scalars()
    ]

    await session.execute(sa_delete(Library).where(Library.id == library_id))
    await session.commit()

    # Prune the disposable projection by explicit id, after the commit succeeded.
    try:
        await defer_delete_docs(item_ids)
    except Exception:  # noqa: BLE001 - the delete itself already landed
        logger.exception(
            "library %s deleted but its search-document prune could not be queued "
            "(%d ids); the hourly reconcile_meili sweep will remove the orphans",
            library_id,
            len(item_ids),
        )

    logger.info(
        "library deleted: id=%s name=%r items_removed=%d",
        library_id,
        library.name,
        len(item_ids),
    )
    return Response(status_code=204)


@router.post("/{library_id}/scan", status_code=202,
             dependencies=[Depends(require_scope("write"))])
async def trigger_scan(
    library_id: uuid.UUID,
    force_empty: bool = False,
    session: AsyncSession = Depends(get_session),
):
    await _refuse_during_maintenance(session)
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")
    # P5-T4: an agent-owned library's content is REPLICATED in, never scanned by
    # central (its root_path is an agent-side path this host cannot open). A manual
    # scan would walk an empty/absent tree and tombstone the whole catalog, so it
    # is refused outright.
    if library.source_agent_id is not None:
        raise HTTPException(
            422,
            "this library is owned by a remote agent; its content is replicated "
            "in, not scanned centrally — scanning it is not permitted",
        )
    # FIX-8: dedupe against an unfinished (todo/doing/aborting) full scan for this
    # library BEFORE reaping/deferring. A manual trigger must not stack a second
    # scan job on top of one still queued or genuinely running (worker alive) --
    # that was a contributor to the doing-pile storm. If a live scan is in flight
    # we report it rather than reaping its ScanRun out from under it. FAIL-OPEN:
    # if procrastinate is unreachable we do NOT block an explicit manual trigger
    # (worst case one duplicate, vs. blocking a legitimate operator action).
    queue_checked = True
    try:
        async with open_pool_if_needed():
            pending = await scan_job_pending(str(library_id), None)
    except Exception:  # noqa: BLE001 - fail open on any queue-connectivity error
        pending = False
        queue_checked = False
    if pending:
        return {"job_id": None, "already_running": True}
    # No unfinished job: reap any leftover orphaned FULL runs (e.g. worker
    # restarted mid-scan without the reaper having caught up) so the UI
    # unblocks, then defer. Only full runs (rel_path IS NULL): the pending check
    # above covered the full-scan scope only, so a scoped run's live job was
    # never looked at (the FIX-15 reconciler owns scoped orphans). B11: record
    # WHY on the row so the Libraries page can show it.
    reason = (
        "no queued or running scan job remained for this run; marked failed by a "
        "manual scan trigger before re-queueing"
        if queue_checked
        else "job queue unreachable when a manual scan was triggered; marked "
        "failed (could not confirm a live scan job) before re-queueing"
    )
    await session.execute(
        update(ScanRun)
        .where(
            ScanRun.library_id == library_id,
            ScanRun.rel_path.is_(None),
            ScanRun.status.in_(("running", "stopping")),
        )
        .values(
            status="failed",
            finished_at=datetime.now(UTC),
            stats=func.coalesce(ScanRun.stats, text("'{}'::jsonb")).op("||")(
                literal({"error": reason, "reaped": True}, type_=JSONB)
            ),
        )
    )
    await session.commit()
    # force=True: the operator explicitly asked for a scan and we just confirmed no
    # unfinished job exists, so bypass defer_scan's (now redundant) dedupe.
    # force_empty (roadmap §19, query param): the operator's consent to a walk
    # that sees ZERO files over a previously-populated library — bypasses the
    # N->0 empty-mount guard for a deliberate everything-was-deleted rescan.
    job_id = await defer_scan(str(library_id), force=True, force_empty=force_empty)
    return {"job_id": job_id}


@router.post(
    "/{library_id}/rehash",
    status_code=202,
    dependencies=[Depends(require_scope("write"))],
)
async def trigger_rehash(
    library_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    """Queue the LIGHT per-library hash refresh (``worker.rehash_library``).

    Re-reads file bytes to recompute quick/mid/content hashes and re-stamp
    ``policy_version`` for items hashed under an old scheme — no metadata
    extraction, no thumbnails, no embeddings, no chunking. This is the action
    behind the hash-status prompt (see ``GET /libraries/hash-status``); a full
    rescan also converges the hashes but re-runs the whole extract pipeline.

    Refused for agent-owned libraries (422 — central cannot open their files;
    run the agent's re-hash sweep from the Agents page) and under maintenance
    mode (409). At most one job is queued per library; a duplicate trigger
    returns ``{"already_queued": true}``.
    """
    await _refuse_during_maintenance(session)
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")
    if library.source_agent_id is not None:
        raise HTTPException(
            422,
            "this library is owned by a remote agent; central cannot read its "
            "files — run the agent's re-hash sweep from the Agents page instead",
        )
    job_id = await defer_rehash_library(str(library_id))
    if job_id is None:
        return {"job_id": None, "already_queued": True}
    return {"job_id": job_id}


@router.post("/{library_id}/scan/targeted", status_code=202,
             dependencies=[Depends(require_scope("write"))])
async def trigger_targeted_scan(
    library_id: uuid.UUID,
    body: TargetedScanIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """W9: targeted rescan of a single FILE or a DIRECTORY (optionally recursive).

    Built for automation that lays a directory (or file) down then asks for it to
    be catalogued WITHOUT a full rescan. The target need NOT already exist in the
    catalog, but it MUST exist on disk at request time -> 404 otherwise (immediate
    feedback; a freshly laid-down dir does exist). The scoped scan ingests any
    new/changed files under the target and tombstones only vanished items WITHIN
    the exact scanned set (a file: at most that one item; a non-recursive dir: only
    its direct children; a recursive dir: its whole subtree) -- never anything
    outside the scope.

    Body: ``{"path": "<rel path>", "recursive": true}``.
      * ``path`` is normalized + traversal-checked (reuses the scan_paths guard):
        absolute / ``..`` / drive / NUL -> 422. Empty path == the whole library
        (a normal full scan).
      * ``recursive`` is ignored / N/A when ``path`` resolves to a file.

    Enqueues via the same scoped ``defer_scan`` used by hot folders, so a duplicate
    targeted scan of the SAME path coalesces (the (library, scope) dedupe) and the
    run streams over the existing scan SSE. 202 + the deferred job id (``scan_id``;
    null when coalesced) + the echoed scope/recursive/is_file. Audited (write scope).
    """
    await _refuse_during_maintenance(session)
    library = (
        await session.execute(select(Library).where(Library.id == library_id))
    ).scalar_one_or_none()
    if library is None:
        raise HTTPException(404, "Library not found")
    # P5-T4: an agent-owned library's content is replicated in, never scanned by
    # central (its root_path is an agent-side path this host cannot open) -- refuse,
    # exactly as the full-scan trigger does.
    if library.source_agent_id is not None:
        raise HTTPException(
            422,
            "this library is owned by a remote agent; its content is replicated "
            "in, not scanned centrally — scanning it is not permitted",
        )
    # Security-critical: normalize + traversal-check BEFORE the path is joined to
    # the library root (reuses the vetted scan_paths guard). "" => whole library.
    rel = _normalize_rel_path(body.path)
    recursive = bool(body.recursive)

    # The target must exist on disk NOW (it need not be in the catalog). Resolve
    # under the library root and 404 with an automation-friendly detail if absent.
    exists, is_file = _resolve_scan_target(library.root_path, rel)
    if not exists:
        raise HTTPException(
            404, f"path not found on disk under the library root: {rel}"
        )

    # Empty path == whole-library scan (rel_path=None => a normal full run, sharing
    # the library's scan lock/dedupe); a non-empty path is a scoped run.
    rel_arg = rel or None
    job_id = await defer_scan(str(library_id), rel_path=rel_arg, recursive=recursive)
    coalesced = job_id is None

    await audit.emit(
        audit.SCAN_TARGETED,
        request=request,
        details={
            "library_id": str(library_id),
            "path": rel,
            "recursive": recursive,
            "is_file": is_file,
            "coalesced": coalesced,
        },
    )
    return {
        "scan_id": job_id,
        "library_id": str(library_id),
        "path": rel,
        "recursive": recursive,
        "is_file": is_file,
        "coalesced": coalesced,
    }
