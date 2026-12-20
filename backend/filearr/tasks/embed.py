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

from filearr.config import get_settings
from filearr.db import SessionLocal
from filearr.embed import (
    EMBEDDING_KEY,
    FINGERPRINT_KEY,
    embed_source_from_item,
    embed_text_for_item,
    embed_texts,
    embedder_fingerprint,
)
from filearr.models import Item, ItemStatus
from filearr.worker import proc_app

logger = logging.getLogger(__name__)

# Literal SQL that must repeat the WHERE of ix_items_needs_embedding and
# ix_items_embedding_fp, or Postgres reads every item's metadata instead (104 s per
# run on the live catalog, every 10 minutes, with nothing to find).
if FINGERPRINT_KEY != "_embedding_fp":
    raise RuntimeError("embed SQL literals are out of sync with FINGERPRINT_KEY")
_NEVER_EMBEDDED_SQL = text(
    "SELECT id FROM items WHERE status = 'active'"
    " AND (metadata ->> '_embedding_fp') IS NULL ORDER BY id LIMIT :cap"
)
# "Not equal" cannot use an index; "before or after" can. Each half is sorted by the
# index key so that it stops at the limit.
_OTHER_MODEL_SQL = text(
    " UNION ALL ".join(
        "(SELECT id FROM items WHERE status = 'active' AND metadata ? '_embedding_fp'"
        f" AND (metadata ->> '_embedding_fp') {op} :fp"
        " ORDER BY metadata ->> '_embedding_fp' LIMIT :cap)"
        for op in ("<", ">")
    )
    + " LIMIT :cap"
)


@proc_app.task(queue="embed", name="filearr.tasks.embed.embed_item", retry=2)
async def embed_item(item_id: str) -> bool:
    """Compute + store one item's embedding vector, then re-sync it (P3-T8).

    No-op (returns False) when semantic search is disabled or the row is gone /
    not active — so a stale queued job after a disable is harmless. On success the
    vector + fingerprint land in ``metadata_`` and the Meili projection is
    refreshed (``build_doc`` picks up ``_vectors`` on the next sync)."""
    settings = get_settings()
    if not settings.semantic_enabled:
        return False
    cfg = settings.embedder_config
    fp = embedder_fingerprint(cfg)
    async with SessionLocal() as session:
        item = (
            await session.execute(select(Item).where(Item.id == item_id))
        ).scalar_one_or_none()
        if item is None or item.status != ItemStatus.active:
            return False
        meta = item.metadata_ or {}
        if meta.get(FINGERPRINT_KEY) == fp and meta.get(EMBEDDING_KEY) is not None:
            # Already current: a duplicate job (the scheduled backfill can
            # re-select an item whose queued embed has not run yet) costs one
            # row read, never a second ONNX inference.
            return False
        doc_text = embed_text_for_item(embed_source_from_item(item))
        vec = (await asyncio.to_thread(embed_texts, [doc_text], cfg))[0]
        item.metadata_ = {**item.metadata_, EMBEDDING_KEY: vec, FINGERPRINT_KEY: fp}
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

    "Missing" = the item has no ``_embedding_fp`` OR its stored fingerprint no
    longer matches the configured embedder (drift after a model change). Defers a
    low-priority ``embed_item`` per selected id and returns how many were deferred;
    Scheduled by the maintenance tick (review-3 L2: a manual-only backfill left
    745k items unembedded for months). A run is skipped while a full batch of
    ``embed_item`` jobs is still queued, so the drain paces itself to the embed
    worker's throughput instead of stacking duplicate batches."""
    settings = get_settings()
    if not settings.semantic_enabled:
        return 0
    fp = embedder_fingerprint(settings.embedder_config)
    cap = settings.embed_backfill_batch
    async with SessionLocal() as session:
        outstanding = await _outstanding_embed_jobs(session)
        if outstanding >= cap:
            logger.debug(
                "embed_missing: %d embed_item job(s) still queued; skipping", outstanding
            )
            return 0
        rows = list((await session.execute(_NEVER_EMBEDDED_SQL, {"cap": cap})).scalars())
        if len(rows) < cap:
            rows += (
                await session.execute(_OTHER_MODEL_SQL, {"fp": fp, "cap": cap - len(rows)})
            ).scalars()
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
