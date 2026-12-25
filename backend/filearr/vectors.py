"""Where the semantic-search vector of an item is kept (``item_embeddings``).

It used to sit inside ``items.metadata``: 384 numbers as JSON text, about 5 KB, read
and decompressed by every report and job that wanted one small fact beside it. Here it
is 1.5 KB of float32, read only by who needs it.

The bytes are big-endian because Postgres writes them that way (``float4send``), which
lets the move out of the metadata run inside the database. float32 is what the model
returns, so a vector comes back exactly as it was and no search document changes.

``fp`` names the model a vector was made with, ``text_hash`` the text. Vectors can be
worked out again, so a backup leaves them out by default (``FILEARR_BACKUP_VECTORS``).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
import xxhash
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.embed import EMBEDDING_KEY, FINGERPRINT_KEY, EmbedderConfig, embedder_fingerprint
from filearr.models import ItemEmbedding

log = logging.getLogger("filearr.vectors")

TABLE = "item_embeddings"
#: Enough of the fingerprint to tell models apart; the index holds one per item.
FP_CHARS = 16


def short_fp(cfg: EmbedderConfig) -> str:
    return embedder_fingerprint(cfg)[:FP_CHARS]


def text_hash(doc_text: str) -> str:
    return xxhash.xxh3_64_hexdigest(doc_text.encode("utf-8", "surrogatepass"))


def pack(vector: Sequence[float]) -> bytes:
    return np.asarray(vector, dtype=">f4").tobytes()


def unpack(raw: bytes) -> list[float]:
    return np.frombuffer(raw, dtype=">f4").astype(float).tolist()


def _old_vector(item: Any, cfg: EmbedderConfig) -> list[float] | None:
    """The vector of an item that has not been moved out of the metadata yet."""
    meta = item.metadata_ or {}
    vector = meta.get(EMBEDDING_KEY)
    if isinstance(vector, list) and vector and meta.get(FINGERPRINT_KEY) == embedder_fingerprint(
        cfg
    ):
        return vector
    return None


async def current(
    session: AsyncSession, items: Iterable[Any], cfg: EmbedderConfig
) -> dict[uuid.UUID, list[float]]:
    """``{item id: vector}`` for the items that have one of the configured model."""
    items = list(items)
    rows = await session.execute(
        select(ItemEmbedding.item_id, ItemEmbedding.vector).where(
            ItemEmbedding.item_id.in_([i.id for i in items]), ItemEmbedding.fp == short_fp(cfg)
        )
    )
    found = {item_id: unpack(raw) for item_id, raw in rows}
    for item in items:
        if item.id not in found and (old := _old_vector(item, cfg)) is not None:
            found[item.id] = old
    return found


async def for_projection(session: AsyncSession, items: Iterable[Any]) -> dict:
    """What ``build_doc`` needs; empty while semantic search is off."""
    from filearr.config import get_settings

    settings = get_settings()
    if not settings.semantic_enabled:
        return {}
    return await current(session, items, settings.embedder_config)


async def has_current(session: AsyncSession, item: Any, cfg: EmbedderConfig) -> bool:
    return bool(await current(session, [item], cfg))


async def store(
    session: AsyncSession, item_id: uuid.UUID, vector: Sequence[float], *,
    cfg: EmbedderConfig, of_text: str,
) -> None:
    if not np.isfinite(np.asarray(vector, dtype=float)).all():
        raise ValueError("the model returned a vector that is not made of numbers")
    values = {"fp": short_fp(cfg), "text_hash": text_hash(of_text), "vector": pack(vector)}
    await session.execute(
        insert(ItemEmbedding)
        .values(item_id=item_id, **values)
        .on_conflict_do_update(index_elements=["item_id"], set_=values)
    )


async def forget(session: AsyncSession, item_ids: Sequence[uuid.UUID]) -> None:
    """The text of these items changed: the backfill makes new vectors."""
    if item_ids:
        await session.execute(delete(ItemEmbedding).where(ItemEmbedding.item_id.in_(item_ids)))


# --- moving the old vectors out of the metadata ------------------------------- #

#: Answered by the partial index ix_items_embedding_fp, which is empty afterwards.
_LEFT = text(
    "SELECT EXISTS (SELECT 1 FROM items WHERE status = 'active' AND metadata ? '_embedding_fp')"
)
_STEP = text(
    """
WITH part AS MATERIALIZED (
  -- A row somebody is writing (a scan, an extract) waits for the next run: no deadlock.
  SELECT id, metadata FROM items WHERE id > :last ORDER BY id LIMIT :n
  FOR NO KEY UPDATE SKIP LOCKED
), old AS MATERIALIZED (
  SELECT id, metadata FROM part WHERE metadata ? '_embedding_fp' OR metadata ? '_embedding'
), stored AS (
  INSERT INTO item_embeddings (item_id, fp, vector)
  SELECT id, left(metadata ->> '_embedding_fp', :fp_chars),
         (SELECT string_agg(float4send(x::float4), ''::bytea ORDER BY n)
          FROM jsonb_array_elements_text(metadata -> '_embedding') WITH ORDINALITY e(x, n))
  FROM old
  WHERE metadata ->> '_embedding_fp' IS NOT NULL
    -- One odd value must not stop the move; its file simply gets a new vector.
    AND CASE WHEN jsonb_typeof(metadata -> '_embedding') = 'array' THEN
          jsonb_array_length(metadata -> '_embedding') > 0
          AND NOT metadata -> '_embedding' @? 'strict $[*] ? (@.type() != "number")'
          AND NOT metadata -> '_embedding' @? 'strict $[*] ? (@.abs() > 1e30)'
        ELSE false END
  ON CONFLICT (item_id) DO NOTHING
), moved AS (
  UPDATE items i SET metadata = i.metadata - '_embedding' - '_embedding_fp'
  FROM old WHERE i.id = old.id RETURNING i.id
)
SELECT (SELECT max(id::text) FROM part) AS last, (SELECT count(*) FROM moved) AS moved
"""
)
MOVE_BATCH = 500


async def old_ones_left(session: AsyncSession) -> bool:
    return bool(await session.scalar(_LEFT))


async def move_old(*, pause_s: float = 0.02) -> int:
    """Move every vector that is still inside the metadata. One pass in short
    transactions; after an interruption the next run goes on with what is left."""
    from filearr import db, maintmode

    started = time.monotonic()
    moved, last, said = 0, uuid.UUID(int=0), 0
    while True:
        if await maintmode.is_active_standalone():
            break
        async with db.SessionLocal() as session:
            row = (
                await session.execute(
                    _STEP, {"last": last, "n": MOVE_BATCH, "fp_chars": FP_CHARS}
                )
            ).one()
            await session.commit()
        if row.last is None:
            break
        last = uuid.UUID(row.last)
        moved += row.moved
        if moved - said >= 100_000:
            said = moved
            log.info("search vectors: %d moved to their own table so far", moved)
        if row.moved:
            await asyncio.sleep(pause_s)
    log.info(
        "search vectors: %d moved to their own table in %.0f s", moved, time.monotonic() - started
    )
    return moved


