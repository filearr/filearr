"""What came into the catalog lately, by day and folder.

Item ids are uuidv7: their order is the order of arrival, so the newest files are the
end of an index and no date needs one. A page is a number of files, grouped here; one
import is one line however many files it has.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.models import Item, ItemStatus, Library
from filearr.schedule import server_zone

#: Files read for one page.
PAGE_FILES = 2000


async def page(
    session: AsyncSession, *, library_id: uuid.UUID | None, before: uuid.UUID | None,
    scope_clause=None, files: int = PAGE_FILES,
) -> dict:
    """``{groups, next_before, timezone}``, newest first. The days are those of the
    server's time zone."""
    stmt = (
        select(Item.id, Item.library_id, Library.name, Item.rel_path, Item.filename,
               Item.size, Item.first_seen, Item.file_category)
        .join(Library, Library.id == Item.library_id)
        .where(Item.status == ItemStatus.active, Item.sidecar_of.is_(None))
        .order_by(Item.id.desc())
        .limit(files + 1)
    )
    if library_id is not None:
        stmt = stmt.where(Item.library_id == library_id)
    if before is not None:
        stmt = stmt.where(Item.id < before)
    if scope_clause is not None:
        stmt = stmt.where(scope_clause)
    rows = (await session.execute(stmt)).all()
    more = len(rows) > files
    rows = rows[:files]
    zone = server_zone()
    groups: dict[tuple, dict] = {}
    for r in rows:
        day = r.first_seen.astimezone(zone).date().isoformat()
        folder = r.rel_path.rpartition("/")[0]
        g = groups.get((day, r.library_id, folder))
        if g is None:
            # The first one met is the newest.
            groups[(day, r.library_id, folder)] = g = {
                "day": day, "library_id": str(r.library_id), "library": r.name,
                "folder": folder, "files": 0, "bytes": 0, "last_at": r.first_seen,
                "item_id": str(r.id), "filename": r.filename, "category": r.file_category,
            }
        g["files"] += 1
        g["bytes"] += int(r.size or 0)
    return {
        "groups": list(groups.values()),
        "next_before": str(rows[-1].id) if more else None,
        "timezone": zone.key,
    }

