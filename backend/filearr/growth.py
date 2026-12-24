"""How much each library grew: one stored row per library and day.

There is no estimate of when a disk is full: several libraries can share a disk, other
things use it too, and one large import would shift any such date by months.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, text

from filearr import db
from filearr.models import LibrarySize

log = logging.getLogger("filearr.growth")

DAYS = 30

# A library's first row brings its past along: a full scan counted the same files.
_FROM_SCANS = """
INSERT INTO library_sizes (library_id, day, files, bytes)
SELECT DISTINCT ON (s.library_id, d.day) s.library_id, d.day,
       (s.stats->>'seen')::bigint, (s.stats->>'bytes_seen')::bigint
FROM scan_runs s CROSS JOIN LATERAL (SELECT (s.finished_at AT TIME ZONE 'UTC')::date AS day) d
JOIN libraries l ON l.id = s.library_id AND l.source_agent_id IS NULL
WHERE s.status = 'finished' AND s.rel_path IS NULL AND d.day < :today
  AND s.stats->>'seen' ~ '^[0-9]+$' AND s.stats->>'bytes_seen' ~ '^[0-9]+$'
  AND NOT EXISTS (SELECT 1 FROM library_sizes z WHERE z.library_id = s.library_id)
ORDER BY s.library_id, d.day, s.finished_at DESC
ON CONFLICT DO NOTHING
"""

_TODAY = """
INSERT INTO library_sizes (library_id, day, files, bytes)
SELECT library_id, :today, count(*), coalesce(sum(size), 0)
FROM items WHERE status = 'active' GROUP BY library_id
ON CONFLICT (library_id, day) DO UPDATE SET files = excluded.files, bytes = excluded.bytes
"""


async def record(today: date | None = None) -> dict:
    today = today or datetime.now(UTC).date()
    async with db.SessionLocal() as session:
        past = (await session.execute(text(_FROM_SCANS), {"today": today})).rowcount
        rows = (await session.execute(text(_TODAY), {"today": today})).rowcount
        await session.commit()
    return {"libraries": rows, "past_days": past}


async def since(session, today: date | None = None) -> dict:
    """``{library_id: (day, files, bytes)}``: the stored size to compare today's with, from
    :data:`DAYS` days ago or, for a shorter history, its first day."""
    today = today or datetime.now(UTC).date()
    start = today - timedelta(days=DAYS)
    z = LibrarySize
    rows = await session.execute(
        select(z.library_id, z.day, z.files, z.bytes)
        .where(z.day < today)
        .distinct(z.library_id)
        # The last day up to the start, or else the first one after it.
        .order_by(z.library_id, (z.day > start), func.abs(z.day - start))
    )
    return {r.library_id: (r.day, r.files, r.bytes) for r in rows}
