"""One result for every page of a report, and rows somebody chose to keep.

Some reports read the whole catalog: seconds to half a minute, again for every page.
For callers who may see everything, the rows of such a report are worked out once. If
that took ``SLOW_S`` or longer they are stored and served until the nightly run, or
until somebody asks for a fresh result. A quick report is worked out on every open, so
a small catalog always shows what is there now.

A caller with limited access never gets stored rows: they were computed without a
scope. Exports and scheduled reports always run live.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import and_, delete, exists, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.models import KeptRow, Library, ReportRow, ReportRun

log = logging.getLogger(__name__)

SLOW_S = 1.0
#: More rows than anybody reads. Also bounds the memory for one report.
MAX_ROWS = 50_000
#: A report that ranks the largest N is stored with this many.
MAX_RANKED = 2_000


@dataclass
class Page:
    rows: list[dict]
    has_more: bool
    kept: int = 0
    #: When the rows were worked out; None: just now.
    computed_at: datetime | None = None


def can_keep(report, params) -> bool:
    return report.keep is not None and not _partial(report, params)


def _can_store(report, params, end: int) -> bool:
    if report.stored is None or end > (MAX_RANKED if report.is_capped else MAX_ROWS):
        return False
    return params.library_id is None or report.stored == "by_library"


async def page(
    session: AsyncSession, report, params, *, limit: int, offset: int,
    fresh: bool = False, show_kept: bool = False,
) -> Page:
    """Rows for a caller without a scope."""
    storable = _can_store(report, params, offset + limit)
    if storable and not fresh:
        run = await session.get(ReportRun, report.id)
        if run is not None:
            return await _stored(session, report, run, params, limit, offset, show_kept)
    rows, seconds = await _compute(
        session, report, replace(params, library_id=None) if storable else params
    )
    at = None
    if storable:
        if seconds >= SLOW_S:
            at = await _store(session, report, rows, seconds)
        else:
            await forget(session, report.id)
        if params.library_id is not None:
            rows = [r for r in rows if r.get("library_id") == str(params.library_id)]
    decided = await decisions(session, report, params)
    kept = sum(is_kept(report, r, decided) for r in rows) if decided else 0
    if decided and not show_kept:
        rows = [r for r in rows if not is_kept(report, r, decided)]
    shown = rows[offset : offset + limit]
    return Page(
        [_with_keep(report, r, decided) for r in shown], len(rows) > offset + limit, kept, at
    )


async def _compute(session, report, params) -> tuple[list[dict], float]:
    from filearr.reports import stream_report_rows

    if report.is_capped and report.stored:
        params = replace(params, limit=max(params.limit, MAX_RANKED))
    started = time.monotonic()
    rows: list[dict] = []
    async for r in stream_report_rows(session, report, params, with_kept=True):
        rows.append(r)
        if len(rows) >= MAX_ROWS:
            log.warning("report %s: only the first %d rows are shown", report.id, MAX_ROWS)
            break
    return rows, time.monotonic() - started


async def _store(session, report, rows: list[dict], seconds: float) -> datetime:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('report_rows'), hashtext(:id))"),
        {"id": report.id},
    )
    await session.execute(delete(ReportRun).where(ReportRun.report_id == report.id))
    at = await session.scalar(
        insert(ReportRun)
        .values(report_id=report.id, computed_at=func.now(), seconds=seconds)
        .returning(ReportRun.computed_at)
    )
    # A library may have been deleted since the rows were read.
    there = {str(i) for i in await session.scalars(select(Library.id))}
    values = []
    for n, r in enumerate(rows):
        library = r.get("library_id")
        if library is not None and library not in there:
            continue
        key, mark = report.keep(r) if report.keep else (None, None)
        values.append({
            "report_id": report.id, "n": n, "library_id": uuid.UUID(library) if library else None,
            "keep_key": key, "keep_mark": mark, "row": r,
        })
    for start in range(0, len(values), 1000):
        await session.execute(insert(ReportRow), values[start : start + 1000])
    await session.commit()
    return at


async def _stored(session, report, run, params, limit, offset, show_kept) -> Page:
    kept = exists().where(
        and_(
            KeptRow.report_id == ReportRow.report_id,
            KeptRow.keep_key == ReportRow.keep_key,
            KeptRow.keep_mark == ReportRow.keep_mark,
        )
    )
    mine = [ReportRow.report_id == report.id]
    if params.library_id is not None:
        mine.append(ReportRow.library_id == params.library_id)
    rows = (
        await session.scalars(
            select(ReportRow.row)
            .where(*mine, *(() if show_kept else (~kept,)))
            .order_by(ReportRow.n).offset(offset).limit(limit + 1)
        )
    ).all()
    n = 0
    decided = await decisions(session, report, params)
    if decided:
        n = await session.scalar(select(func.count()).select_from(ReportRow).where(*mine, kept))
    return Page(
        [_with_keep(report, r, decided) for r in rows[:limit]], len(rows) > limit, n,
        run.computed_at,
    )


async def forget(session: AsyncSession, *report_ids: str) -> None:
    """The stored rows no longer hold (none named: all of them): work them out again at
    the next open."""
    which = (ReportRun.report_id.in_(report_ids),) if report_ids else ()
    gone = await session.execute(delete(ReportRun).where(*which))
    if gone.rowcount:
        await session.commit()


async def refresh_stored() -> dict:
    """Work out every stored report again (the nightly task)."""
    from filearr import db
    from filearr.reports import ReportParams, get_report

    done, failed = [], []
    async with db.SessionLocal() as session:
        ids = list(await session.scalars(select(ReportRun.report_id)))
    for report_id in ids:
        report = get_report(report_id)
        async with db.SessionLocal() as session:
            if report is None or report.stored is None:
                await forget(session, report_id)
                continue
            try:
                await session.execute(text("SET LOCAL statement_timeout = '10min'"))
                rows, seconds = await _compute(
                    session, report, ReportParams(limit=report.default_limit)
                )
                if seconds >= SLOW_S:
                    await _store(session, report, rows, seconds)
                else:
                    await forget(session, report_id)
                done.append(report_id)
            except Exception:  # noqa: BLE001 - the others still get their turn
                log.exception("report %s could not be worked out again", report_id)
                failed.append(report_id)
    log.info("stored reports: %d worked out again, %d failed", len(done), len(failed))
    if failed:
        raise RuntimeError(f"not worked out again: {', '.join(failed)}")
    return {"done": done}


# --- rows to keep ------------------------------------------------------------ #


#: Matches whatever a row says: see :func:`decisions`.
_ANY = "*"


def _partial(report, params) -> bool:
    """One library of a report that compares across libraries: the same row has other
    numbers there, so nobody can decide about it, and a decision holds all the same."""
    return report.stored == "whole" and params.library_id is not None


async def decisions(session: AsyncSession, report, params) -> dict[str, str]:
    if report.keep is None:
        return {}
    rows = await session.execute(
        select(KeptRow.keep_key, KeptRow.keep_mark).where(KeptRow.report_id == report.id)
    )
    found = dict(rows.tuples().all())
    return dict.fromkeys(found, _ANY) if _partial(report, params) else found


def is_kept(report, row: dict, decided: dict[str, str]) -> bool:
    if not decided:
        return False
    key, mark = report.keep(row)
    return decided.get(key) in (mark, _ANY)


def _with_keep(report, row: dict, decided: dict[str, str]) -> dict:
    if report.keep is None:
        return row
    key, mark = report.keep(row)
    return {**row, "keep": {"key": key, "mark": mark, "kept": is_kept(report, row, decided)}}
