"""Meilisearch projection sync — the index is disposable and rebuildable."""

import logging
import time
import uuid

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from filearr import vectors
from filearr.config import get_settings
from filearr.db import SessionLocal, scalars_where_in
from filearr.models import Item, ItemStatus, Library, SearchPending, search_pending_seq
from filearr.permission_projection import permission_summary_map
from filearr.retrying import MEILI_RETRY
from filearr.search import (
    MeiliWriteFailed,
    build_doc,
    delete_docs,
    load_projection_defs,
    parent_scope_map,
    project_items,
    replace_docs,
)
from filearr.worker import proc_app

logger = logging.getLogger("filearr.tasks.index_sync")


@proc_app.task(
    queue="index",
    name="filearr.tasks.index_sync.sync_items",
    retry=MEILI_RETRY,
    priority=get_settings().index_priority,  # UI-T14 default lane
)
async def sync_items(item_ids: list[str]) -> None:
    await _write_items(item_ids)


async def _write_items(item_ids: list[str]) -> None:
    """Bring the search documents of ``item_ids`` in line with their rows."""
    async with SessionLocal() as session:
        items = await scalars_where_in(session, select(Item), Item.id, item_ids)
        # P4-T6: facetable/sortable custom fields, loaded once per batch.
        defs = await load_projection_defs()
        live = await project_items(
            session, [i for i in items if i.status == ItemStatus.active], defs
        )
    gone = [str(i.id) for i in items if i.status != ItemStatus.active]
    if live:
        await replace_docs(live)
    if gone:
        # P9-T3: delete by EXPLICIT document id, never delete_documents_by_filter.
        # `gone` is resolved from the very rows this task loaded; a filter (e.g.
        # `status != active`) is re-evaluated at RUN time, so a row that flipped
        # back to active between enqueue and execution would be wrongly purged —
        # a TOCTOU gap. Explicit ids delete exactly what was diffed, nothing else.
        await delete_docs(gone)


#: Items per write of the pending list. Vectors make a document several KB.
PENDING_BATCH = 500
#: Pause before the next attempt when Meilisearch cannot be reached.
PENDING_RETRY_SECONDS = 30
#: A run hands over to a fresh job after this long, so that a long backlog neither
#: looks like a stuck job nor holds up a worker shutdown.
PENDING_RUN_SECONDS = 60.0


async def queue_for_search(item_ids: list[str]) -> None:
    """Have the search documents of these items written soon, together with whatever
    else is waiting.

    For work that handles one item at a time. A job per item held a worker slot each
    while waiting for Meilisearch, which takes as long for one document as for
    hundreds: with 1.7M documents nearly every slot sat waiting and extraction ran at
    35 files a minute. Call it after the commit."""
    if not item_ids:
        return
    async with SessionLocal() as session:
        stmt = pg_insert(SearchPending).values(
            # Sorted: two writers must not take the same rows in opposite order.
            [{"item_id": uuid.UUID(str(i))} for i in sorted(set(map(str, item_ids)))]
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[SearchPending.item_id],
                set_={"seq": search_pending_seq.next_value()},
            )
        )
        await session.commit()
    await _defer_pending()


async def _defer_pending(in_seconds: int = 0) -> None:
    # The lock covers waiting jobs only: one that is running may already have read
    # the list, so an item added now still gets a job of its own.
    try:
        job = sync_pending
        if in_seconds:
            job = sync_pending.configure(schedule_in={"seconds": in_seconds})
        await job.defer_async()
    except AlreadyEnqueued:
        pass


@proc_app.task(
    queue="index",
    name="filearr.tasks.index_sync.sync_pending",
    # No retry: going back to waiting would collide with a job queued meanwhile
    # under the same lock. It schedules the next attempt itself.
    lock="search-pending",
    queueing_lock="search-pending",
    priority=get_settings().index_priority,
)
async def sync_pending() -> int:
    """Write the waiting search documents, oldest first. Rows leave the list only
    after their write, so a crash or an unreachable Meilisearch loses nothing."""
    done = 0
    stop_at = time.monotonic() + PENDING_RUN_SECONDS
    while True:
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(SearchPending.item_id, SearchPending.seq)
                    .order_by(SearchPending.seq)
                    .limit(PENDING_BATCH)
                )
            ).all()
        if not rows:
            return done
        ids = [str(r.item_id) for r in rows]
        try:
            await _write_items(ids)
        except MeiliWriteFailed as exc:
            # Meilisearch refused the batch, which one bad document is enough for.
            # On their own, only that one keeps failing, and it is listed as failed.
            logger.warning("search write of %d items refused, retrying singly: %s", len(ids), exc)
            await sync_items.batch_defer_async(*({"item_ids": [i]} for i in ids))
        except Exception as exc:  # noqa: BLE001 - the rows stay listed
            logger.warning(
                "search write of %d items failed, next attempt in %ds: %s",
                len(ids), PENDING_RETRY_SECONDS, exc,
            )
            await _defer_pending(PENDING_RETRY_SECONDS)
            return done
        async with SessionLocal() as session:
            await session.execute(
                delete(SearchPending).where(
                    tuple_(SearchPending.item_id, SearchPending.seq).in_(
                        [(r.item_id, r.seq) for r in rows]
                    )
                )
            )
            await session.commit()
        done += len(rows)
        if time.monotonic() >= stop_at:
            await _defer_pending()
            return done


async def resume_pending() -> None:
    """Start the writer if items wait without a job, e.g. because the worker died
    between listing an item and queueing the job."""
    async with SessionLocal() as session:
        waiting = (await session.execute(select(SearchPending.item_id).limit(1))).first()
    if waiting:
        await _defer_pending()


@proc_app.task(
    queue="index",
    name="filearr.tasks.index_sync.delete_documents",
    retry=MEILI_RETRY,
    priority=get_settings().index_priority,
)
async def delete_documents(item_ids: list[str]) -> int:
    """Prune search documents by EXPLICIT id for rows already hard-deleted from
    Postgres (B17: deferred by ``DELETE /libraries/{id}`` after its commit, so a
    large library's prune no longer runs inside the request). The ids are uuidv7
    item PKs of rows that no longer exist, so there is no TOCTOU concern; a lost
    job leaves orphans the hourly ``reconcile_meili`` sweep removes."""
    if item_ids:
        await delete_docs(item_ids)
    return len(item_ids)


#: Held by everything that fills a second copy of the index.
REBUILD_LOCK = "search-index-rebuild"

#: How many item ids ride one ``reproject_library`` batch. Matches the batch size
#: the NFO/reclassify re-projection paths already use, so a big library fans out
#: into many small retryable Meili writes rather than one giant payload.
REPROJECT_BATCH = 1000


@proc_app.task(
    queue="index",
    name="filearr.tasks.index_sync.reproject_library",
    retry=MEILI_RETRY,
    priority=get_settings().index_priority,
)
async def reproject_library(library_id: str) -> int:
    """Re-project every active item of one library with REPLACE semantics (R8).

    Deferred by ``PATCH /libraries/{id}`` whenever ``expose_gps`` changes: turning it
    off must remove the ``_geo`` points already in the index (CWE-1230). Returns the
    number of documents rewritten.

    Invariant 1 holds throughout: this is a projection of Postgres truth, and a
    full ``rebuild_index`` would produce byte-identical documents."""
    lib_id = uuid.UUID(library_id) if isinstance(library_id, str) else library_id
    defs = await load_projection_defs()
    total = 0
    async with SessionLocal() as session:
        library = await session.get(Library, lib_id)
        if library is None:
            # The library was deleted between the PATCH and this job running; its
            # documents are removed by the delete path, so there is nothing to do.
            return 0
        expose = bool(library.expose_gps)
        last_id = None  # keyset: an OFFSET page re-reads everything before it
        while True:
            items = (
                (
                    await session.execute(
                        select(Item)
                        .where(
                            Item.library_id == lib_id,
                            Item.status == ItemStatus.active,
                            *([Item.id > last_id] if last_id is not None else []),
                        )
                        .order_by(Item.id)
                        .limit(REPROJECT_BATCH)
                    )
                )
                .scalars()
                .all()
            )
            if not items:
                break
            pscope = await parent_scope_map(session, items)
            perms = await permission_summary_map(session, items)
            vecs = await vectors.for_projection(session, items)
            await replace_docs(
                [
                    build_doc(
                        i,
                        defs,
                        expose_gps=expose,
                        parent_path_scope=pscope.get(i.sidecar_of),
                        perm=perms.get(i.id),
                        vector=vecs.get(i.id),
                    )
                    for i in items
                ]
            )
            total += len(items)
            last_id = items[-1].id
    return total


@proc_app.task(
    queue="index",
    name="filearr.tasks.index_sync.rebuild_index",
    retry=MEILI_RETRY,
    # One at a time, and never beside the nightly check (which may start one too):
    # each needs room for a second copy of the index.
    queueing_lock="rebuild-index",
    lock=REBUILD_LOCK,
    priority=get_settings().index_priority,  # UI-T14 default lane
)
async def rebuild_index() -> int:
    """Full re-projection from Postgres (safety net / disaster recovery / schema
    rollout) via a SHADOW index + atomic swap.

    Redesigned for P9-T5: instead of upserting directly into the live index (which
    exposes a half-rebuilt index to concurrent searches mid-rebuild), the whole
    projection is built into a throwaway shadow index and swapped in atomically —
    a search NEVER sees a partial index, and any failure before the swap leaves the
    live index completely untouched. The heavy lifting (create shadow → apply the
    shared settings → backfill from Postgres → wait → swap → drop old) lives in
    ``meili_ops.rebuild_via_swap`` so the Meili-client orchestration is unit-tested
    in one place. ``sync_items`` (incremental) is deliberately unchanged — swap is
    for full rebuilds / schema rollouts only. Returns docs indexed.

    Disk headroom: a rebuild holds BOTH the live and shadow copies on disk at once
    (~2x the index size) until the post-swap delete — keep the Meili volume sized
    for it (see the ops runbook / P9-T11)."""
    from filearr.meili_ops import rebuild_via_swap
    from filearr.tasks.reconcile import check_projection

    total = await rebuild_via_swap()
    # The swap throws away whatever was written to the old index while the new one
    # was being filled; the check finds those items and syncs them again.
    await check_projection(allow_rebuild=False)
    return total
