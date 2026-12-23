"""Read files again and compare them with their checksum.

A scan sees only size and modified date. A disk that loses a few bits, or a program
that rewrites a file and puts the old date back, leaves both alone. For libraries with
``verify_files`` switched on, a nightly run reads whole files, never-checked ones
first and then those checked longest ago, until its time is up:

* no checksum yet: the one read now is stored (the first round only records);
* the same checksum: the file is fine; an old 16-character one is upgraded;
* a different one: the stored checksum is kept and a :class:`DamagedFile` row says so.
  ``first_check`` marks a file that was never compared before: its checksum may be of
  an earlier version, so Health shows those apart, as a warning.

A report remembers the checksum, size and date the file had when it was right. It
closes by itself when a later read finds that checksum again (a good copy was
restored) or the file got a new size or date (someone edited it; the scan takes over),
and an administrator can accept the new contents on the Health page. Other jobs that
store a checksum (extract, a light re-hash) may store the damaged one meanwhile; the
report does not depend on the item's checksum, so that does not hide it.

No transaction stays open while a file is read: each file's result is written in a
transaction of its own. A file changed during its read, a file too large for the time
left, and a file whose size or date differs from the catalog are passed over. Agent
libraries are never read here: central cannot open their files.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

import xxhash
from sqlalchemy import func, literal, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from filearr import app_settings, db
from filearr.humanize import human_bytes
from filearr.models import DamagedFile, FileCheck, Item, ItemStatus, Library
from filearr.verify import MTIME_EPSILON

log = logging.getLogger("filearr.file_check")

BATCH = 200
_CHUNK = 1 << 20
MATCHED_AGAIN = "matched again"
FILE_CHANGED = "file changed"
#: Assumed read speed (bytes/s) with no rate limit, until this run has measured one.
UNLIMITED_GUESS = 100_000_000.0
#: Bytes read before the measured speed replaces the assumed one.
MEASURE_AFTER = 64 << 20
EXAMPLES = 5


@dataclass
class Outcome:
    libraries: int = 0
    checked: int = 0
    baseline: int = 0
    matched: int = 0
    #: Newly found; ``still_damaged``: reported before and still different.
    damaged: int = 0
    still_damaged: int = 0
    skipped: int = 0
    #: Would fit in a whole window, but not in what was left of this one.
    postponed: int = 0
    #: Larger than what a whole window can read (``library/path`` examples).
    too_big: int = 0
    too_big_examples: list[str] = field(default_factory=list)
    bytes: int = 0
    #: The time window ended before every file was looked at.
    stopped: bool = False
    #: Files in switched-on libraries that were never read, and all of them.
    never_checked: int = 0
    total: int = 0
    #: Time spent reading, for the speed estimate.
    read_seconds: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)

    def speed(self, rate: float) -> float:
        """Bytes a second to plan with: measured once enough was read, else the limit."""
        if self.bytes >= MEASURE_AFTER and self.read_seconds > 0:
            return self.bytes / self.read_seconds
        return rate or UNLIMITED_GUESS


def read_checksum(
    path: str, *, rate_bps: float, deadline: float, legacy: bool
) -> tuple[str, str | None] | None:
    """Whole-file xxh3-128 (and xxh3-64 when ``legacy``), for a worker thread.

    Reads at most ``rate_bps`` bytes a second (0 = no limit) and gives up, returning
    None, once ``time.monotonic()`` passes ``deadline``. ``OSError`` is raised as is."""
    h128 = xxhash.xxh3_128()
    h64 = xxhash.xxh3_64() if legacy else None
    started = time.monotonic()
    done = 0
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h128.update(chunk)
            if h64 is not None:
                h64.update(chunk)
            done += len(chunk)
            if rate_bps > 0:
                ahead = done / rate_bps - (time.monotonic() - started)
                if ahead > 0:
                    time.sleep(max(0.0, min(ahead, deadline - time.monotonic())))
            if time.monotonic() > deadline:
                return None
    return h128.hexdigest(), (h64.hexdigest() if h64 is not None else None)


def _same_date(stored: datetime | None, seen: float) -> bool:
    return stored is not None and abs(stored.timestamp() - seen) < MTIME_EPSILON


async def run(*, hours: float, rate_mbps: float, now: datetime | None = None) -> Outcome:
    """One nightly run over every switched-on central library (see the module text)."""
    started = now or datetime.now(UTC)
    window = hours * 3600.0
    deadline = time.monotonic() + window
    rate = max(0.0, rate_mbps) * 1_000_000.0
    out = Outcome()
    async with db.SessionLocal() as session:
        libs = dict(
            (
                await session.execute(
                    select(Library.id, Library.name).where(
                        Library.verify_files.is_(True),
                        Library.enabled.is_(True),
                        Library.source_agent_id.is_(None),
                    )
                )
            ).all()
        )
    out.libraries = len(libs)
    if not libs:
        return out
    base = (
        Item.library_id.in_(list(libs)),
        Item.status == ItemStatus.active,
        Item.symlink_target.is_(None),
    )
    async for rows in _batches(list(libs), base, started):
        search: list[str] = []
        for row in rows:
            if time.monotonic() >= deadline:
                out.stopped = True
                break
            verdict, new_hash = await _check_one(row, rate, window, deadline, started, out)
            if verdict == "stopped":
                out.stopped = True
                break
            if verdict == "too_big" and len(out.too_big_examples) < EXAMPLES:
                out.too_big_examples.append(f"{libs[row.library_id]}/{row.rel_path}")
            setattr(out, verdict, getattr(out, verdict) + 1)
            if verdict not in ("skipped", "postponed", "too_big"):
                out.checked += 1
            if new_hash:
                search.append(str(row.id))  # content_hash is in the search doc
        if search:
            from filearr.tasks.index_sync import queue_for_search

            await queue_for_search(search)
        if out.stopped:
            break

    async with db.SessionLocal() as session:
        out.total, out.never_checked = (
            await session.execute(
                select(func.count(), func.count().filter(FileCheck.item_id.is_(None)))
                .select_from(Item)
                .outerjoin(FileCheck, FileCheck.item_id == Item.id)
                .where(*base)
            )
        ).one()
    if out.too_big:
        noun = "file" if out.too_big == 1 else "files"
        log.warning(
            "Check file contents: %d %s too large to read in one night: %s",
            out.too_big, noun, ", ".join(out.too_big_examples),
        )
    return out


async def _batches(lib_ids: list, base: tuple, started: datetime):
    """The files to read, in lists of at most ``BATCH``: those never read, the libraries
    taking turns, then those read before this run, longest ago first. No file comes
    twice, also when it was passed over, so the run ends. No transaction is open while
    the caller works on a list."""
    stmt = select(
        Item.id, Item.library_id, Item.rel_path, Item.path, Item.size, Item.mtime,
        Item.content_hash, FileCheck.checked_at,
    ).where(*base).limit(BATCH)

    # By path: that index is ordered within a library, and neighbours are read together.
    never = stmt.outerjoin(FileCheck, FileCheck.item_id == Item.id).where(
        FileCheck.item_id.is_(None)
    ).order_by(Item.rel_path)
    after: dict = dict.fromkeys(lib_ids)
    while after:
        for lib_id, path in list(after.items()):
            page = never.where(Item.library_id == lib_id)
            if path is not None:
                page = page.where(Item.rel_path > path)
            async with db.SessionLocal() as session:
                rows = (await session.execute(page)).all()
            if not rows:
                del after[lib_id]
                continue
            after[lib_id] = rows[-1].rel_path
            yield rows

    order = (FileCheck.checked_at, FileCheck.item_id)
    again = stmt.join(FileCheck, FileCheck.item_id == Item.id).where(
        FileCheck.checked_at < started
    ).order_by(*order)
    last = None
    while True:
        page = again if last is None else again.where(tuple_(*order) > tuple_(*last))
        async with db.SessionLocal() as session:
            rows = (await session.execute(page)).all()
        if not rows:
            return
        last = (rows[-1].checked_at, rows[-1].id)
        yield rows


async def _check_one(
    row, rate: float, window: float, deadline: float, now: datetime, out: Outcome
) -> tuple[str, bool]:
    """Read one file, then write what it showed. Returns the Outcome field to count and
    whether a new checksum was stored."""
    try:
        before = await asyncio.to_thread(os.stat, row.path)
    except OSError:
        return "skipped", False  # gone or unreachable: the next scan says which
    if before.st_size != row.size or not _same_date(row.mtime, before.st_mtime):
        return "skipped", False  # changed in the open: the scan's job
    speed = out.speed(rate)
    if row.size > speed * window:
        return "too_big", False
    if row.size > speed * (deadline - time.monotonic()):
        return "postponed", False  # a later run has more time left when it gets here
    stored = row.content_hash
    legacy = stored is not None and len(stored) == 16
    t0 = time.monotonic()
    try:
        got = await asyncio.to_thread(
            read_checksum, row.path, rate_bps=rate, deadline=deadline, legacy=legacy
        )
        after = await asyncio.to_thread(os.stat, row.path)
    except OSError:
        return "skipped", False
    if got is None:
        return "stopped", False
    out.read_seconds += time.monotonic() - t0
    out.bytes += int(row.size)
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        return "skipped", False  # saved while it was read
    h128, h64 = got
    same = stored is not None and (stored == h128 or (legacy and stored == h64))
    async with db.SessionLocal() as session:
        verdict, new_hash = await _write(session, row, stored, same, h128, now)
        if verdict == "skipped":
            await session.rollback()
        else:
            await session.commit()
    return verdict, new_hash


async def _write(session, row, stored: str | None, same: bool, h128: str, now) -> tuple[str, bool]:
    report = (
        await session.execute(
            select(DamagedFile)
            .where(DamagedFile.item_id == row.id, DamagedFile.checked_at.is_(None))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if report is not None and (report.size != row.size or report.mtime != row.mtime):
        report.checked_at, report.checked_by = now, FILE_CHANGED
        report = None
    restored = report is not None and h128 == report.stored_hash
    if restored:
        report.checked_at, report.checked_by = now, MATCHED_AGAIN
        report = None
    # Only where the checksum is still the one read before the file: an extract or a
    # scan may have written a new one meanwhile, and that is not damage.
    guard = (
        Item.id == row.id,
        Item.content_hash.is_(None) if stored is None else Item.content_hash == stored,
    )
    store = report is None and (stored is None or same or restored)
    new_hash = store and stored != h128
    if new_hash:
        wrote = await session.execute(update(Item).where(*guard).values(content_hash=h128))
        if wrote.rowcount != 1:
            return "skipped", False
        guard = (Item.id == row.id,)
    stamp = pg_insert(FileCheck).from_select(
        ["item_id", "checked_at"], select(Item.id, literal(now)).where(*guard)
    )
    stamped = await session.execute(
        stamp.on_conflict_do_update(
            index_elements=["item_id"], set_={"checked_at": stamp.excluded.checked_at}
        ).returning(FileCheck.item_id)
    )
    if stamped.first() is None:
        return "skipped", False
    if report is not None:
        report.found_hash = h128  # "Mark as checked" accepts what was read last
        return "still_damaged", False  # reported before; still not the original contents
    if stored is None:
        return "baseline", new_hash
    if same or restored:
        return "matched", new_hash
    await session.execute(
        pg_insert(DamagedFile)
        .values(
            item_id=row.id,
            library_id=row.library_id,
            rel_path=row.rel_path,
            stored_hash=stored,
            found_hash=h128,
            size=row.size,
            mtime=row.mtime,
            first_check=row.checked_at is None,
            found_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=["item_id"], index_where=DamagedFile.checked_at.is_(None)
        )
    )
    return "damaged", False


def coverage_text(c: dict) -> str:
    """How far the checks are, from what :func:`save_coverage` stored."""
    noun = "file" if c["checked"] == 1 else "files"
    read = f"The last run read {c['checked']:,} {noun} ({human_bytes(c['bytes'])})."
    if c["never_checked"]:
        return (
            f"{read} {c['never_checked']:,} of {c['total']:,} files still wait for "
            "their first check."
        )
    return f"{read} All {c['total']:,} files were checked at least once."


async def save_coverage(out: Outcome) -> None:
    """Keep and log what a run read: counting it again for every look at the Health
    page would read the whole catalog."""
    if not out.libraries:
        return
    c = {k: getattr(out, k) for k in ("checked", "bytes", "never_checked", "total")}
    async with db.SessionLocal() as session:
        await app_settings.set_value(
            session, app_settings.KEY_FILE_CHECK_COVERAGE, c, updated_by=None
        )
        await session.commit()
    log.info("Check file contents: %s", coverage_text(c))


async def alert_new(now: datetime | None = None) -> int:
    """Send one alert for every open report not alerted yet, and mark them. Runs after
    each nightly run, also one that failed, so a cut-short run's findings go out the
    next time at the latest. Reports found while the rule is off are marked too."""
    from filearr.alerts.ops import emit_file_damage

    now = now or datetime.now(UTC)
    async with db.SessionLocal() as session:
        rows = (
            await session.execute(
                select(DamagedFile.id, DamagedFile.first_check, Library.name)
                .join(Library, Library.id == DamagedFile.library_id)
                .where(DamagedFile.checked_at.is_(None), DamagedFile.alerted_at.is_(None))
                .with_for_update(of=DamagedFile)
            )
        ).all()
        if not rows:
            return 0
        await session.execute(
            update(DamagedFile)
            .where(DamagedFile.id.in_([r.id for r in rows]))
            .values(alerted_at=now)
        )
        await session.commit()
        await emit_file_damage(
            session,
            changed=Counter(r.name for r in rows if not r.first_check),
            unsure=Counter(r.name for r in rows if r.first_check),
            run_key=now.isoformat(),
            now=now,
        )
    return len(rows)
