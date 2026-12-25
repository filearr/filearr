"""P3-T8 local embedding pipeline — deferred-after-commit embed stage + backfill.

Semantic search is GLOBALLY OFF by default (``FILEARR_SEMANTIC_ENABLED=false``);
these tasks are inert until an operator opts in, then:

* :func:`embed_item` — the per-item embed stage. Deferred by ``extract_item``
  AFTER its commit (invariant 5 — never race an uncommitted row) on the dedicated
  ``embed`` queue at the LOWEST priority (below extract), so slow local ONNX
  inference never starves per-file metadata extraction. It computes the item's
  dense vector and stores it in ``metadata_._embedding`` (+ ``_embedding_fp`` drift
  fingerprint) — the extracted-fact column (invariant 2: the embed stage is an
  extractor) — then re-syncs the item so ``build_doc`` attaches ``_vectors``.
* :func:`embed_missing` — the backfill. Defers ``embed_item`` for active items
  that lack a current-fingerprint vector, CAPPED per run (the rest ride the next
  invocation), so a first-enable over a 750k corpus never enqueues an unbounded
  burst. Triggered by ``POST /api/v1/system/embed-backfill`` (admin).

Storing the vector in Postgres (a deliberate, ruling-approved refinement of the
scaffold's "Meili-only vectors" note) means ``rebuild_index`` re-projects the
existing vectors WITHOUT re-embedding — the one-time initial embed (~5.5 h
background) is never repeated on a rebuild/settings migration.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select, text

from filearr import vectors
from filearr.config import get_settings
from filearr.db import SessionLocal
from filearr.embed import (
    embed_source_from_item,
    embed_text_for_item,
    embed_texts,
)
from filearr.models import Item, ItemEmbedding, ItemStatus
from filearr.worker import proc_app

logger = logging.getLogger(__name__)

# Compares two indexes in order of id and reads no item: ix_items_active_id and
# ix_item_embeddings_fp. (Reading the items took 104 s per run on the live catalog.)
_NEEDED_SQL = text(
    "SELECT i.id FROM items i WHERE i.status = 'active' AND NOT EXISTS ("
    "SELECT 1 FROM item_embeddings e WHERE e.fp = :fp AND e.item_id = i.id)"
    " ORDER BY i.id LIMIT :cap"
)


@proc_app.task(queue="embed", name="filearr.tasks.embed.embed_item", retry=2)
async def embed_item(item_id: str) -> bool:
    """Compute + store one item's embedding vector, then re-sync it (P3-T8).

    No-op (returns False) when semantic search is disabled or the row is gone /
    not active — so a stale queued job after a disable is harmless. On success the
    vector lands in ``item_embeddings`` and the Meili projection is
    refreshed (``build_doc`` picks up ``_vectors`` on the next sync)."""
    settings = get_settings()
    if not settings.semantic_enabled:
        return False
    cfg = settings.embedder_config
    async with SessionLocal() as session:
        item = (
            await session.execute(select(Item).where(Item.id == item_id))
        ).scalar_one_or_none()
        if item is None or item.status != ItemStatus.active:
            return False
        doc_text = embed_text_for_item(embed_source_from_item(item))
        have = await session.get(ItemEmbedding, item.id)
        if have and (have.fp, have.text_hash) == (
            vectors.short_fp(cfg), vectors.text_hash(doc_text)
        ):
            # A duplicate job, or a file whose text did not change: no second inference.
            return False
        vec = (await asyncio.to_thread(embed_texts, [doc_text], cfg))[0]
        await vectors.store(session, item.id, vec, cfg=cfg, of_text=doc_text)
        await session.commit()

    from filearr.tasks.index_sync import queue_for_search

    await queue_for_search(item_ids=[item_id])
    return True


async def _outstanding_embed_jobs(session) -> int:
    """Queued or running ``embed_item`` jobs (0 before procrastinate's schema
    exists, e.g. in unit-test databases)."""
    if (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar() is None:
        return 0
    return int(
        (
            await session.execute(
                text(
                    "SELECT count(*) FROM procrastinate_jobs "
                    "WHERE task_name = 'filearr.tasks.embed.embed_item' "
                    "AND status IN ('todo', 'doing')"
                )
            )
        ).scalar()
        or 0
    )


@proc_app.task(
    queue="embed",
    name="filearr.tasks.embed.embed_missing",
    # No retry: it runs again in 10 minutes. Runs used to pile up behind a
    # long embed queue, then start together: each found the queue empty and queued
    # the same items (seen live: 16 runs in one second, 80,000 jobs for 5,000 items).
    lock="embed-missing",
    queueing_lock="embed-missing",
)
async def embed_missing() -> int:
    """Backfill embeddings for active items lacking a CURRENT-fingerprint vector,
    capped at ``FILEARR_EMBED_BACKFILL_BATCH`` per run (P3-T8).

    "Missing" = the item has no vector of the configured embedder: a new file, a
    changed model, or a restore of a backup without vectors. Defers a
    low-priority ``embed_item`` per selected id and returns how many were deferred;
    Scheduled by the maintenance tick (review-3 L2: a manual-only backfill left
    745k items unembedded for months). A run is skipped while a full batch of
    ``embed_item`` jobs is still queued, so the drain paces itself to the embed
    worker's throughput instead of stacking duplicate batches."""
    async with SessionLocal() as session:
        old_ones = await vectors.old_ones_left(session)
    if old_ones:  # after an upgrade; also when semantic search has been switched off
        await vectors.move_old()
    settings = get_settings()
    if not settings.semantic_enabled:
        return 0
    cap = settings.embed_backfill_batch
    async with SessionLocal() as session:
        outstanding = await _outstanding_embed_jobs(session)
        if outstanding >= cap:
            logger.debug(
                "embed_missing: %d embed_item job(s) still queued; skipping", outstanding
            )
            return 0
        if await vectors.old_ones_left(session):
            return 0  # interrupted: they would look as if they had no vector
        rows = list(
            await session.scalars(
                _NEEDED_SQL, {"fp": vectors.short_fp(settings.embedder_config), "cap": cap}
            )
        )
    deferrer = proc_app.configure_task(
        "filearr.tasks.embed.embed_item",
        queue=settings.queue_embed,
        priority=settings.embed_priority,
    )
    for start in range(0, len(rows), 1000):
        await deferrer.batch_defer_async(
            *({"item_id": str(iid)} for iid in rows[start : start + 1000])
        )
    if rows:
        logger.info("embed_missing: deferred %d embed_item job(s)", len(rows))
    return len(rows)
