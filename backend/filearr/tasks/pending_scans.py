"""Folders that are to be scanned shortly (``pending_scans``).

An import of a whole season sends one message per episode. Each only notes its
folder; a few seconds later one scan covers them all. A folder leaves the list
before its scan starts, so a message that arrives while the scan runs puts it back
and it is scanned once more: the running scan may already have passed the file.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from filearr.db import SessionLocal
from filearr.models import Library, PendingScan, ScanRun
from filearr.worker import defer_scan, open_pool_if_needed, proc_app

logger = logging.getLogger("filearr.tasks.pending_scans")

#: How long messages are collected before the scan.
SETTLE_SECONDS = 15
#: The list is looked at this often while anything is on it, so a folder that has
#: to wait longer does not hold up one that does not.
LOOK_AGAIN_SECONDS = 15
#: Waits for a file that was announced but cannot be seen yet: a network mount can
#: show an old folder listing for minutes. After the last one the scan runs anyway.
FILE_WAITS = (15, 30, 60, 120, 300)


async def note_folders(
    session, library_id, folders: dict[str, str | None], *, gone: bool = False
) -> None:
    """Add folders (``{rel_path: an expected file's rel_path, or None}``) to the list.
    The caller commits, then calls :func:`schedule`."""
    due = datetime.now(UTC) + timedelta(seconds=SETTLE_SECONDS)
    for rel_path, awaiting in sorted(folders.items()):
        stmt = pg_insert(PendingScan).values(
            library_id=library_id, rel_path=rel_path, due_at=due, awaiting=awaiting, gone=gone
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["library_id", "rel_path"],
                # ``due_at`` stays: a steady stream of messages must not postpone it.
                set_={
                    "awaiting": stmt.excluded.awaiting,
                    "gone": or_(PendingScan.gone, stmt.excluded.gone),
                    "tries": 0,
                },
            )
        )


async def schedule(seconds: int = SETTLE_SECONDS) -> None:
    async with open_pool_if_needed():
        try:
            await run_pending_scans.configure(schedule_in={"seconds": seconds}).defer_async(
                timestamp=0
            )
        except AlreadyEnqueued:
            pass


def _overlaps(a: str | None, b: str) -> bool:
    """Whether two scans would look at the same files (None or '' = everything)."""
    if not a or not b or a == b:
        return True
    return a.startswith(b + "/") or b.startswith(a + "/")


# The periodic run only matters when a scheduled one was lost with its worker.
@proc_app.periodic(cron="*/5 * * * *")
@proc_app.task(
    queue="scan",
    name="filearr.tasks.pending_scans.run_pending_scans",
    lock="pending-scans",
    queueing_lock="pending-scans",  # no retry: it schedules its next run itself
)
async def run_pending_scans(timestamp: int = 0) -> int:
    """Start the scans that are due. Returns how many were started."""
    from filearr import maintmode

    started = 0
    paused = await maintmode.is_active_standalone()
    async with SessionLocal() as session:
        now = datetime.now(UTC)
        rows = [] if paused else (
            await session.execute(
                select(PendingScan, Library)
                .join(Library, Library.id == PendingScan.library_id)
                .where(PendingScan.due_at <= now)
                .order_by(PendingScan.library_id, PendingScan.rel_path)
                .with_for_update(of=PendingScan)
            )
        ).all()
        running = (
            await session.execute(
                select(ScanRun.library_id, ScanRun.rel_path).where(
                    ScanRun.status.in_(("running", "stopping"))
                )
            )
        ).all() if rows else []
        covered: list[tuple[object, str]] = []
        for row, library in rows:
            if not library.enabled or library.source_agent_id is not None:
                await session.delete(row)
                continue
            # Two scans of the same files would both try to add the new ones.
            if any(lib == library.id and _overlaps(rel, row.rel_path) for lib, rel in running):
                row.due_at = now + timedelta(seconds=LOOK_AGAIN_SECONDS)
                continue
            if any(lib == library.id and _overlaps(rel, row.rel_path) for lib, rel in covered):
                await session.delete(row)  # sorted: the folder above it was just started
                continue
            if row.awaiting and row.tries < len(FILE_WAITS) and not await asyncio.to_thread(
                os.path.lexists, os.path.join(library.root_path, row.awaiting)
            ):
                row.due_at = now + timedelta(seconds=FILE_WAITS[row.tries])
                row.tries += 1
                continue
            # Deferred before the row is gone for others: a message that comes in
            # now waits for this commit and then adds the folder afresh.
            await defer_scan(
                str(library.id), rel_path=row.rel_path or None, force=True, gone=row.gone
            )
            covered.append((library.id, row.rel_path))
            await session.delete(row)
            started += 1
        await session.commit()
        left = (await session.execute(select(PendingScan.rel_path).limit(1))).first()
    if left is not None:
        await schedule(60 if paused else LOOK_AGAIN_SECONDS)
    return started
