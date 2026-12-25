"""Removing files that are gone from the disk from the catalog, by hand.

A scan only marks a file ``missing``; the entry stays, with everything somebody added
to it. When the files are gone for good, an administrator removes the entries of a
folder: they become ``trashed`` and the daily purge deletes them once they are
``FILEARR_RECYCLE_RETENTION_DAYS`` old. Until then a :class:`~filearr.models.Removal`
can be undone, and a file that turns up again brings its entry back by itself.

Only files that have been missing for ``WAIT`` can go, and only those that were missing
when the person looked. A day is time to notice a problem that no warning tells about
(a folder that was scanned alone, a library an agent scans, a scan that broke off).

Never done while a warning about unusual changes is open for the library: a dead disk
looks exactly like files that somebody deleted.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.config import get_settings
from filearr.models import ChangeWarning, Item, ItemStatus, Library, Removal

WAIT = timedelta(days=1)


class WarningOpen(Exception):
    """The library changed in an unusual way and nobody has looked at it yet."""


class NothingLeft(Exception):
    """A removal has no entries (any more) to work on."""


def _below(folder: str) -> list:
    """The rows in ``folder`` and below it, by the byte order of the path indexes."""
    if not folder:
        return []
    return [Item.rel_path.op("~>=~")(f"{folder}/"), Item.rel_path.op("~<~")(f"{folder}0")]


def _missing(library_id: uuid.UUID, folder: str) -> list:
    return [Item.library_id == library_id, Item.status == ItemStatus.missing, *_below(folder)]


def _long_enough(seen_at: datetime):
    """Missing for long enough when the person looked at ``seen_at``. The dates of files
    that go missing later are newer, so the set can only get smaller."""
    return Item.missing_since < seen_at - WAIT


async def warning_open(session: AsyncSession, library_id: uuid.UUID) -> bool:
    return bool(
        await session.scalar(
            select(func.count())
            .select_from(ChangeWarning)
            .where(ChangeWarning.library_id == library_id, ChangeWarning.checked_at.is_(None))
        )
    )


async def preview(session: AsyncSession, library_id: uuid.UUID, folder: str) -> dict:
    """What removing the missing files of ``folder`` would do. Counts files, not their
    sidecars, as Browse does."""
    from filearr import file_reports
    from filearr.reports import ReportParams

    edited = or_(Item.user_metadata != text("'{}'::jsonb"), func.cardinality(Item.tags) > 0)
    now = datetime.now(UTC)
    ripe = func.coalesce(_long_enough(now), False)
    files, size, edits, since, recent = (
        await session.execute(
            select(
                func.count().filter(ripe),
                func.coalesce(func.sum(Item.size).filter(ripe), 0),
                func.count().filter(edited, ripe),
                func.min(Item.missing_since),
                func.count().filter(~ripe),
            ).where(*_missing(library_id, folder), Item.sidecar_of.is_(None))
        )
    ).one()
    gone = file_reports.vanished(ReportParams(library_id=library_id)).order_by(None).subquery()
    copied = select(func.coalesce(func.sum(gone.c.copied), 0))
    if folder:
        copied = copied.where(
            or_(gone.c.folder == folder, func.starts_with(gone.c.folder, f"{folder}/"))
        )
    return {
        "files": files,
        "bytes": int(size),
        # Missing for less than a day; not part of the other numbers.
        "recent": recent,
        # Of all missing files here, also the recent ones: at most what is removed.
        "copied": min(int(await session.scalar(copied)), files) if files and not recent else None,
        "seen_at": now,
        "edited": edits,
        "missing_since": since,
        "warning_open": await warning_open(session, library_id),
        "keep_days": get_settings().recycle_retention_days,
    }


async def remove(
    session: AsyncSession, library_id: uuid.UUID, folder: str, by: str | None, seen_at: datetime
) -> Removal:
    """Removes what the preview of ``seen_at`` showed, as far as it is still missing."""
    # Locks out a scan's warning that is being written at this moment, and a second click.
    await session.execute(select(Library.id).where(Library.id == library_id).with_for_update())
    if await warning_open(session, library_id):
        raise WarningOpen
    now = datetime.now(UTC)
    gone = (
        update(Item)
        .where(*_missing(library_id, folder), _long_enough(min(seen_at, now)))
        .values(status=ItemStatus.trashed, deleted_at=now)
        .returning(Item.size, Item.sidecar_of)
        .cte("gone")
    )
    files, size = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(gone.c.size), 0))
            .where(gone.c.sidecar_of.is_(None))
        )
    ).one()
    if not files:
        await session.rollback()
        raise NothingLeft
    row = Removal(
        library_id=library_id, folder=folder, files=files, bytes=int(size), removed_at=now,
        removed_by=by,
    )
    session.add(row)
    await session.commit()
    return row


async def restore(session: AsyncSession, removal: Removal) -> int:
    """Undo one removal: its entries are missing again. Those whose file came back or
    that the purge has deleted are not touched."""
    back = (
        update(Item)
        .where(
            Item.library_id == removal.library_id,
            Item.status == ItemStatus.trashed,
            Item.deleted_at == removal.removed_at,
        )
        .values(status=ItemStatus.missing, deleted_at=None)
        .returning(Item.sidecar_of)
        .cte("back")
    )
    files = await session.scalar(
        select(func.count()).select_from(back).where(back.c.sidecar_of.is_(None))
    )
    await session.delete(removal)
    await session.commit()
    return files


async def removals(session: AsyncSession, library_id: uuid.UUID) -> list[Removal]:
    """The removals that can still be undone, newest first."""
    oldest = datetime.now(UTC) - timedelta(days=get_settings().recycle_retention_days)
    found = await session.scalars(
        select(Removal)
        .where(Removal.library_id == library_id, Removal.removed_at >= oldest)
        .order_by(Removal.removed_at.desc())
    )
    return list(found)
