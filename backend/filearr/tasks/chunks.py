"""LLM/RAG M2 — the per-item chunk pass + backfill (design §4 tier 2).

* :func:`chunk_item` — (re)chunk one item's extracted text into ``doc_chunks``
  and refresh its slice of the Meili chunks projection. Deferred after the
  extract commit (invariant 5) for items whose library opted in; gated by the
  ``_chunks_fp`` fingerprint stamp so an unchanged document no-ops.
* :func:`chunk_missing` — the bounded backfill: defers ``chunk_item`` for
  opted-in items without a stamp, capped per run. Scheduled like
  ``embed_missing``.
* :func:`check_chunks_index` — nightly: adds passages the chunks index lacks and
  removes those without a row or whose file is gone.
* :func:`rebuild_chunks_index` — drop + re-project the whole chunks index
  from Postgres truth (invariant 1); persisted per-chunk embeddings mean a
  rebuild never re-embeds.

Chunking runs on the ``embed`` queue at embed priority: it embeds chunk
vectors (the expensive part) and must never starve extraction.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import delete, select, text, update

from filearr.chunking import (
    CHUNKS_FP_KEY,
    build_chunk_doc,
    chunk_text,
    chunks_fingerprint,
    chunks_index_uid,
    delete_item_chunk_docs,
    ensure_chunks_index,
    source_text,
    upsert_chunk_docs,
)
from filearr.config import get_settings
from filearr.db import SessionLocal
from filearr.embed import embed_texts
from filearr.models import DocChunk, Item, ItemStatus, Library
from filearr.worker import proc_app

# The partial index ix_items_needs_chunks holds exactly these rows, as long as the
# text stays the same as the index's.
NEEDS_CHUNKS = text(
    "items.status = 'active' AND (items.metadata ? 'body_text' OR items.metadata ? 'ocr_text')"
    " AND NOT items.metadata ? '_chunks_fp'"
)
if CHUNKS_FP_KEY != "_chunks_fp":
    raise RuntimeError("NEEDS_CHUNKS is out of step with CHUNKS_FP_KEY")

logger = logging.getLogger(__name__)

#: Held by the rebuild and the check: each would see the other's half-done work.
CHUNKS_INDEX_LOCK = "chunks-index"

#: Files per read and passages per write of the check.
_REPAIR_ITEMS = 100
_REPAIR_DOCS = 500

@proc_app.task(queue="embed", name="filearr.tasks.chunks.chunk_item", retry=2)
async def chunk_item(item_id: str) -> int:
    """(Re)chunk one item; returns the number of chunks stored.

    No-op when the owning library is not opted in, the item is gone/inactive,
    there is no extracted text (any stale chunks are then dropped), or the
    fingerprint stamp is already current."""
    import hashlib

    settings = get_settings()
    async with SessionLocal() as session:
        item = (
            await session.execute(select(Item).where(Item.id == item_id))
        ).scalar_one_or_none()
        if item is None or item.status != ItemStatus.active:
            return 0
        library = await session.get(Library, item.library_id)
        if library is None or not library.chunking_enabled:
            return 0

        text = source_text(item.effective_metadata)
        if not text:
            # Text disappeared (re-extract) -> drop any stale chunk rows + docs.
            had = bool(
                (
                    await session.execute(
                        select(DocChunk.id).where(DocChunk.item_id == item.id).limit(1)
                    )
                ).scalar_one_or_none()
            )
            meta = {k: v for k, v in item.metadata_.items() if k != CHUNKS_FP_KEY}
            if "body_text" in meta or "ocr_text" in meta:
                # Blank text. Marked as done, or NEEDS_CHUNKS finds it at every run.
                meta[CHUNKS_FP_KEY] = chunks_fingerprint("", settings)
            if had or meta != item.metadata_:
                await session.execute(
                    delete(DocChunk).where(DocChunk.item_id == item.id)
                )
                item.metadata_ = meta
                await session.commit()
            if had:
                await delete_item_chunk_docs(str(item.id))
            return 0

        fp = chunks_fingerprint(text, settings)
        if item.metadata_.get(CHUNKS_FP_KEY) == fp:
            return 0  # current — nothing to do

        pieces = chunk_text(
            text, size=settings.chunk_size_chars, overlap=settings.chunk_overlap_chars
        )[: settings.chunk_max_per_item]

        vectors: list[list[float] | None]
        if settings.semantic_enabled and pieces:
            vectors = list(
                await asyncio.to_thread(embed_texts, pieces, settings.embedder_config)
            )
        else:
            vectors = [None] * len(pieces)

        # Wholesale replace: simpler and safer than diffing chunk windows.
        await session.execute(delete(DocChunk).where(DocChunk.item_id == item.id))
        rows = [
            DocChunk(
                item_id=item.id,
                chunk_no=i,
                text_=piece,
                sha256=hashlib.sha256(piece.encode()).hexdigest(),
                embedding=vec,
            )
            for i, (piece, vec) in enumerate(zip(pieces, vectors, strict=True))
        ]
        session.add_all(rows)
        item.metadata_ = {**item.metadata_, CHUNKS_FP_KEY: fp}
        await session.commit()

        # Refresh the projection slice AFTER the commit (invariant 5).
        try:
            await ensure_chunks_index()
            await delete_item_chunk_docs(str(item.id))
            await upsert_chunk_docs([build_chunk_doc(c, item) for c in rows])
        except Exception:
            # Marked as done, neither a retry nor the backfill would look at it again.
            await session.execute(
                update(Item)
                .where(Item.id == item.id)
                .values(metadata_=Item.metadata_.op("-")(CHUNKS_FP_KEY))
                .execution_options(synchronize_session=False)
            )
            await session.commit()
            raise
        return len(rows)


async def _outstanding_chunk_jobs(session) -> int:
    """Queued or running ``chunk_item`` jobs (0 without procrastinate's schema)."""
    if (
        await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
    ).scalar() is None:
        return 0
    return (
        await session.execute(
            text(
                "SELECT count(*) FROM procrastinate_jobs "
                "WHERE task_name = 'filearr.tasks.chunks.chunk_item' "
                "AND status IN ('todo', 'doing')"
            )
        )
    ).scalar_one()


# No retry: it runs again in 10 minutes, and a retry of a task with a queueing lock
# collides with that run.
@proc_app.task(
    queue="embed",
    name="filearr.tasks.chunks.chunk_missing",
    lock="chunk-missing",
    queueing_lock="chunk-missing",
)
async def chunk_missing() -> dict:
    """Bounded backfill over opted-in libraries. Defers ``chunk_item`` for items with
    extractable text whose ``_chunks_fp`` stamp is absent: they were there before
    their library opted in, or their own job failed. A config/embedder change is
    picked up lazily per item by ``chunk_item``'s own fingerprint check.

    Does nothing while passage jobs are queued: those files have no stamp yet and
    would be queued twice."""
    settings = get_settings()
    async with SessionLocal() as session:
        lib_ids = [
            lid
            for (lid,) in (
                await session.execute(
                    select(Library.id).where(Library.chunking_enabled.is_(True))
                )
            ).all()
        ]
        if not lib_ids:
            return {"deferred": 0, "skipped": "no library has chunking enabled"}
        waiting = await _outstanding_chunk_jobs(session)
        if waiting:
            return {"deferred": 0, "skipped": f"{waiting} passage job(s) still queued"}
        rows = (
            (
                await session.execute(
                    select(Item.id)
                    .where(
                        Item.status == ItemStatus.active,
                        Item.library_id.in_(lib_ids),
                        NEEDS_CHUNKS,
                    )
                    .order_by(Item.id)
                    .limit(settings.chunk_backfill_batch)
                )
            )
            .scalars()
            .all()
        )
    deferrer = proc_app.configure_task(
        "filearr.tasks.chunks.chunk_item",
        queue=settings.queue_embed,
        priority=settings.embed_priority,
    )
    for start in range(0, len(rows), 1000):
        await deferrer.batch_defer_async(
            *({"item_id": str(iid)} for iid in rows[start : start + 1000])
        )
    if rows:
        logger.info("chunk_missing: deferred %d chunk_item job(s)", len(rows))
    return {"deferred": len(rows)}


@proc_app.task(
    queue="embed",
    name="filearr.tasks.chunks.rebuild_chunks_index",
    lock=CHUNKS_INDEX_LOCK,
    queueing_lock="rebuild-chunks-index",
)
async def rebuild_chunks_index() -> dict:
    """Re-project the WHOLE chunks index from Postgres truth (invariant 1).

    Deletes every doc then streams the doc_chunks rows back in batches. The
    chunks index is small relative to items (only opted-in text-bearing docs),
    so a plain delete-all + re-add is sufficient — no shadow-swap machinery."""
    from filearr.search import client

    await ensure_chunks_index()
    async with client() as c:
        await c.index(chunks_index_uid()).delete_all_documents()

    total = 0
    batch: list[dict] = []
    async with SessionLocal() as session:
        result = await session.stream(
            select(DocChunk, Item)
            .join(Item, Item.id == DocChunk.item_id)
            .where(Item.status == ItemStatus.active)
            .execution_options(yield_per=500)
        )
        async for chunk, item in result:
            batch.append(build_chunk_doc(chunk, item))
            if len(batch) >= 500:
                await upsert_chunk_docs(batch, wait=True)
                total += len(batch)
                batch = []
    if batch:
        await upsert_chunk_docs(batch, wait=True)
        total += len(batch)
    logger.info("rebuild_chunks_index: projected %d chunk doc(s)", total)
    return {"projected": total}


async def _indexed_passages() -> set[str] | None:
    """Ids of every document in the chunks index; None when there is no index."""
    from meilisearch_python_sdk.errors import MeilisearchApiError

    from filearr.search import client
    from filearr.tasks.reconcile import _meili_document_ids

    async with client() as c:
        index = c.index(chunks_index_uid())
        try:
            await index.get_stats()
        except MeilisearchApiError as exc:
            if exc.code == "index_not_found":
                return None
            raise
        return await _meili_document_ids(index)


@proc_app.task(
    queue="embed",
    name="filearr.tasks.chunks.check_chunks_index",
    lock=CHUNKS_INDEX_LOCK,
    queueing_lock="check-chunks-index",
)
async def check_chunks_index() -> dict:
    """Make the chunks index hold exactly the passages of active files.

    Compares ids, not counts: a file that went missing and a new one cancel each other
    out in a count. Repairs only the difference, so passages stay searchable
    meanwhile, unlike :func:`rebuild_chunks_index`, which empties the index first."""
    from filearr.search import _ack_write, client

    # The index first: a passage written after this moment then looks missing and is
    # written once more, instead of looking like a stray and being deleted.
    indexed = await _indexed_passages()
    wanted: dict[str, object] = {}
    async with SessionLocal() as session:
        result = await session.stream(
            select(DocChunk.item_id, DocChunk.chunk_no)
            .join(Item, Item.id == DocChunk.item_id)
            .where(Item.status == ItemStatus.active)
            .execution_options(yield_per=5000)
        )
        async for item_id, no in result:
            wanted[f"{item_id}_{no}"] = item_id
    if indexed is None:
        if not wanted:
            return {"passages": 0, "added": 0, "removed": 0}
        indexed = set()

    strays = sorted(indexed - wanted.keys())
    missing = wanted.keys() - indexed
    if missing:
        await ensure_chunks_index()
    added = 0
    items = sorted({wanted[i] for i in missing})
    for start in range(0, len(items), _REPAIR_ITEMS):
        async with SessionLocal() as session:
            rows = await session.execute(
                select(DocChunk, Item)
                .join(Item, Item.id == DocChunk.item_id)
                .where(
                    DocChunk.item_id.in_(items[start : start + _REPAIR_ITEMS]),
                    Item.status == ItemStatus.active,
                )
                .order_by(DocChunk.item_id, DocChunk.chunk_no)
            )
            docs = [d for c, i in rows if (d := build_chunk_doc(c, i))["id"] in missing]
        for at in range(0, len(docs), _REPAIR_DOCS):
            await upsert_chunk_docs(docs[at : at + _REPAIR_DOCS], wait=True)
        added += len(docs)
    if strays:
        async with client() as c:
            for start in range(0, len(strays), 1000):
                info = await c.index(chunks_index_uid()).delete_documents(
                    strays[start : start + 1000]
                )
                await _ack_write(c, info, "stray passages")
    logger.info(
        "passages check: %d passages, %d were missing from search (added), "
        "%d without a file (removed)",
        len(wanted), added, len(strays),
    )
    return {"passages": len(wanted), "added": added, "removed": len(strays)}
