"""Error-surfacing helpers (T11).

Deliberately-corrupt or unreadable files must show up as *visible* counts, not
silence. Extractors record a ``_extract_error`` key inside ``Item.metadata_``
(T1 convention); this module turns those into cheap, read-only aggregates and a
paginated failing-items listing, plus a read-only view of recently *failed*
Procrastinate jobs.

Security note: every error string here is UNTRUSTED — it is derived from file
names and third-party parser exceptions (guessit/ffprobe/pypdf/trimesh/...),
which may embed attacker-controlled bytes from a crafted filename. Before any
error string crosses the API boundary it is passed through
:func:`sanitize_error`: control characters are stripped (log/terminal/UI
injection defense) and the result is truncated to :data:`MAX_ERROR_CHARS`. The
same cap is applied at *store* time (scan crash handler, per-run counter) so a
pathological message can never bloat a JSONB row.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Storage/return cap for a single error string. Applied both when persisting
# (ScanRun.stats.error) and when returning parser errors via the API.
MAX_ERROR_CHARS = 500


# --- FIX-12: per-task genuine-failure retry budget -------------------------
# The Jobs page shows procrastinate's raw per-job ``attempts`` counter. That
# number is honest but easily MISREAD: for ``extract_item`` it also counts the
# staged-pipeline gate *reschedules* (a wait while a scan walks the same library
# is a ``retry_job`` with ZERO work done — procrastinate 3.9 has a single
# ``attempts`` column and no separate reschedule counter, see
# ``tasks/extract.StagedExtractRetry``), so a single file can show attempts in
# the dozens/hundreds during a big scan without ever having FAILED. Pre-FIX-8
# reaper requeues inflated it the same way (the live box saw attempts=50/51).
#
# To de-alarm the number we surface, for each job, the task's genuine-failure
# retry budget (``retry_cap``) so the UI can render ``attempts/cap`` and show any
# excess separately (reschedules/requeues, not failures). Keyed by the FULLY-
# QUALIFIED task name; ``None`` (task absent from the map) means the task carries
# NO retry, so a single failure is terminal (every periodic maintenance tick).
#
# These MIRROR the retry strategies configured on the task decorators; a unit
# test (test_attempts_fix12) asserts they stay in lock-step with the authoritative
# source constants so a budget change here can never silently drift.
TASK_RETRY_CAPS: dict[str, int] = {
    "filearr.tasks.extract.extract_item": 2,       # extract.EXTRACT_MAX_ATTEMPTS
    "filearr.tasks.index_sync.sync_items": 4,       # retrying.MEILI_RETRY_MAX_ATTEMPTS
    "filearr.tasks.index_sync.rebuild_index": 4,    # retrying.MEILI_RETRY_MAX_ATTEMPTS
    "filearr.tasks.index_sync.reproject_library": 4,  # retrying.MEILI_RETRY_MAX_ATTEMPTS
    "filearr.tasks.index_sync.delete_documents": 4,  # retrying.MEILI_RETRY_MAX_ATTEMPTS
    "filearr.tasks.embed.embed_item": 2,            # embed.py retry=2
}


def retry_cap_for(task_name: str | None) -> int | None:
    """Genuine-failure retry budget for a fully-qualified task name (FIX-12).

    ``None`` when the task carries no retry (a single failure is terminal) or the
    name is unknown, so callers render just the raw attempts."""
    if not task_name:
        return None
    return TASK_RETRY_CAPS.get(task_name)


def sanitize_error(value: object, *, limit: int = MAX_ERROR_CHARS) -> str:
    """Make an untrusted error string safe to store and to return via the API.

    * Coerce to ``str`` (parser exceptions may be arbitrary objects).
    * Drop C0/C1 control characters (0x00–0x1F, 0x7F–0x9F) EXCEPT that tabs and
      newlines collapse to a single space — this neutralises ANSI escape
      sequences, NUL bytes and CR/LF log-injection while keeping the message
      human-readable.
    * Truncate to ``limit`` characters (an ellipsis marks truncation).
    """
    s = str(value)
    out: list[str] = []
    for ch in s:
        o = ord(ch)
        if ch in ("\t", "\n", "\r"):
            out.append(" ")
        elif o < 0x20 or 0x7F <= o <= 0x9F:
            continue  # strip other control chars (ANSI/NUL/etc.)
        else:
            out.append(ch)
    cleaned = "".join(out).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


async def collect_retryable_items(
    session: AsyncSession, library_id: str | None = None
) -> list[str]:
    """Ids of every active item needing re-extraction, with their stale
    ``_extract_error`` markers cleared in the same transaction; the CALLER
    commits and defers the extract jobs. ``library_id=None`` spans all
    libraries (the one-click global drain, 2026-08-21).

    Two populations (belt and braces — see the /retry-extracts endpoint docs):
    errored items (``metadata ? '_extract_error'``; always requeued) and
    never-hashed items (``quick_hash IS NULL``) anti-joined against pending
    extract jobs so a live scan's untouched backlog is NOT double-deferred
    (FIX-1: 423k duplicate jobs observed live). ``to_regclass`` guards a DB
    without the procrastinate schema (fresh DB / unit tests)."""
    has_jobs = (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar()
    if has_jobs is not None:
        null_hash_arm = (
            "(quick_hash IS NULL AND NOT EXISTS ("
            "  SELECT 1 FROM procrastinate_jobs pj"
            "  WHERE pj.task_name = 'filearr.tasks.extract.extract_item'"
            "  AND pj.args->>'item_id' = items.id::text"
            "  AND pj.status IN ('todo', 'doing')"
            "))"
        )
    else:
        null_hash_arm = "quick_hash IS NULL"
    lib_clause = "AND library_id = :lib " if library_id else ""
    params: dict = {"lib": str(library_id)} if library_id else {}
    # Never-hashed is only a retry signal for rows central WOULD extract:
    # sidecars and symlinks are catalogued but deliberately never hashed (scan.py
    # skips them; a symlink extract would stamp the TARGET's bytes onto the
    # link), and agent-owned libraries hold paths central cannot open. Without
    # these guards every sidecar/symlink in the catalog was requeued on each
    # click (and agent items requeued only to fail again).
    central_only = (
        "AND library_id IN (SELECT id FROM libraries WHERE source_agent_id IS NULL) "
    )
    rows = await session.execute(
        text(
            "SELECT id::text FROM items "
            f"WHERE status = 'active' {lib_clause}{central_only}"
            "AND sidecar_of IS NULL AND symlink_target IS NULL "
            f"AND (metadata ? '_extract_error' OR {null_hash_arm})"
        ),
        params,
    )
    ids = [r[0] for r in rows.all()]
    await session.execute(
        text(
            "UPDATE items SET metadata = metadata - '_extract_error' "
            f"WHERE status = 'active' {lib_clause}"
            "AND metadata ? '_extract_error'"
        ),
        params,
    )
    return ids


async def extract_error_count(session: AsyncSession, library_id: str) -> int:
    """Count active items in a library whose metadata carries ``_extract_error``.

    Single aggregate query using the JSONB key-exists (``?``) operator, which the
    partial index ``ix_items_extract_error`` serves — no
    per-row scan. This is the AUTHORITATIVE, always-correct error count
    (extract jobs run asynchronously after a scan, so a live re-count beats any
    counter that could drift). ``?`` must be escaped as ``??`` for the DBAPI
    param substitution.
    """
    row = await session.execute(
        text(
            "SELECT count(*) FROM items "
            "WHERE library_id = :lib AND status = 'active' "
            "AND metadata ? '_extract_error'"
        ),
        {"lib": str(library_id)},
    )
    return int(row.scalar() or 0)


async def extract_error_counts_by_library(session: AsyncSession) -> dict[str, int]:
    """Library_id -> extract-error count for every library that has any.

    Libraries with zero errors are simply absent from the map (callers default to
    0). Counted library by library: one GROUP BY over all items took over 10 s
    on the live server (and the alert pump asks every minute), while one library's
    count comes from ``ix_items_extract_error`` in well under a second.
    """
    libraries = (await session.execute(text("SELECT id::text FROM libraries"))).scalars().all()
    counts = {lib: await extract_error_count(session, lib) for lib in libraries}
    return {lib: n for lib, n in counts.items() if n}


async def failing_items(
    session: AsyncSession, library_id: str, *, limit: int = 50, offset: int = 0
) -> list[dict]:
    """Paginated list of active items in a library that failed extraction.

    Returns ``[{id, rel_path, error, kind}]`` ordered by rel_path (stable
    pagination).
    The ``error`` string is sanitized before it leaves the DB layer. ``limit`` is
    capped by the caller (API) to a small page size.
    """
    rows = await session.execute(
        text(
            "SELECT id::text AS id, rel_path, metadata ->> '_extract_error' AS err, "
            "metadata ->> '_extract_error_kind' AS kind "
            "FROM items "
            "WHERE library_id = :lib AND status = 'active' "
            "AND metadata ? '_extract_error' "
            "ORDER BY rel_path LIMIT :limit OFFSET :offset"
        ),
        {"lib": str(library_id), "limit": limit, "offset": offset},
    )
    # Pre-classification rows have no kind sentinel -> "error" (the neutral
    # bucket), matching the FailingItem schema default.
    return [
        {
            "id": r.id,
            "rel_path": r.rel_path,
            "error": sanitize_error(r.err),
            "kind": r.kind if r.kind in ("dependency", "guard", "corrupt") else "error",
        }
        for r in rows.all()
    ]


# NOTE on error snippets: procrastinate 3.9's ``procrastinate_events`` table
# stores only (job_id, type, at) -- it does NOT persist the exception text/
# traceback of a failed job (that goes to the worker's logs). Roadmap §18
# closed that gap on OUR side: the ``joberrors`` worker middleware records a
# sanitized message + capped traceback per failed attempt into ``job_errors``,
# and this query surfaces the newest row per job. ``error`` stays null only for
# jobs that failed before the middleware existed (or whose recording failed —
# it is best-effort by design). The item-level ``_extract_error`` path
# (extract_error_count / failing_items) remains where parser messages live.
async def failed_jobs(session: AsyncSession, *, limit: int = 50, offset: int = 0) -> list[dict]:
    """Recent failed Procrastinate jobs (read-only, capped).

    Shape ``[{id, queue, task, status, attempts, retry_cap, scheduled_at,
    attempted_at, error, traceback}]``. ``retry_cap`` is the task's
    genuine-failure retry budget (FIX-12) so the UI can render
    ``attempts/cap``; null when the task carries no retry. ``attempted_at`` is
    the timestamp of the job's most recent event (best proxy for "when it last
    failed"); ``error``/``traceback`` come from the newest ``job_errors`` row
    the §18 middleware recorded for the job (null for pre-middleware
    failures). Returns ``[]`` when the procrastinate schema is absent so the
    endpoint stays total on a fresh DB.
    """
    exists = (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar()
    if exists is None:
        return []

    events_exists = (
        await session.execute(text("SELECT to_regclass('procrastinate_events')"))
    ).scalar()
    attempted_expr = (
        "(SELECT max(e.at) FROM procrastinate_events e WHERE e.job_id = j.id)"
        if events_exists is not None
        else "NULL"
    )
    # §18 annex: LEFT JOIN LATERAL the newest recorded failure per job. Guarded
    # on to_regclass like the events table so the query stays total mid-upgrade.
    errors_exists = (
        await session.execute(text("SELECT to_regclass('job_errors')"))
    ).scalar()
    if errors_exists is not None:
        err_join = (
            "LEFT JOIN LATERAL ("
            "  SELECT je.message, je.traceback FROM job_errors je "
            "  WHERE je.job_id = j.id "
            "  ORDER BY je.created_at DESC LIMIT 1"
            ") err ON TRUE "
        )
        err_cols = "err.message AS error, err.traceback AS traceback "
    else:
        err_join = ""
        err_cols = "NULL AS error, NULL AS traceback "

    rows = await session.execute(
        text(
            "SELECT j.id::text AS id, j.queue_name AS queue, j.task_name AS task, "
            "       j.status::text AS status, j.attempts AS attempts, "
            "       j.scheduled_at AS scheduled_at, "
            f"      {attempted_expr} AS attempted_at, "
            f"      {err_cols}"
            "FROM procrastinate_jobs j "
            f"{err_join}"
            "WHERE j.status = 'failed' "
            "ORDER BY j.id DESC LIMIT :limit OFFSET :offset"
        ),
        {"limit": limit, "offset": offset},
    )
    return [
        {
            "id": r.id,
            "queue": r.queue,
            "task": r.task,
            "status": r.status,
            "attempts": int(r.attempts) if r.attempts is not None else None,
            "retry_cap": retry_cap_for(r.task),  # FIX-12: budget for "attempts/cap"
            "scheduled_at": r.scheduled_at.isoformat() if r.scheduled_at else None,
            "attempted_at": r.attempted_at.isoformat() if r.attempted_at else None,
            "error": r.error,
            "traceback": r.traceback,
        }
        for r in rows.all()
    ]


async def failed_jobs_count(session: AsyncSession, *, queue: str | None = None) -> int:
    """Total number of ``failed`` Procrastinate jobs (FIX-8).

    Backs the ``total`` field of the paginated ``/system/failed-jobs`` response so
    the UI can render a real pager (page N of M) instead of guessing whether more
    rows exist. Optional ``queue`` filter mirrors the manual-clear endpoint. One
    cheap aggregate over ``procrastinate_jobs``; returns 0 when the procrastinate
    schema is absent (fresh DB) so the endpoint stays total.
    """
    exists = (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar()
    if exists is None:
        return 0
    sql = "SELECT count(*) FROM procrastinate_jobs WHERE status = 'failed'"
    params: dict = {}
    if queue is not None:
        sql += " AND queue_name = :queue"
        params["queue"] = queue
    row = await session.execute(text(sql), params)
    return int(row.scalar() or 0)
