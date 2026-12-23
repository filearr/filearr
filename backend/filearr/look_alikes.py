"""Similar photos: resized, re-saved or lightly edited copies that differ byte for byte.

A nightly run reads the small thumbnails Filearr already keeps (never the photos), and
stores two 64-bit prints per picture: whether each cell of an 8x8 grid is brighter than
its neighbour to the left, and than the one above. Copies of one picture differ in a
few bits; other pictures in about half of them. Two pictures are alike when *both*
prints differ in at most :data:`MAX_DISTANCE` bits.

Each group has one picture that all others in it are near to. Without that rule a series
of shots, each a little different from the last, would end up as one group whose ends
have nothing in common.

RAW files take no part: a RAW and the JPEG made from it are meant to exist together.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time

import numpy as np
from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from filearr import db
from filearr import thumbs as th
from filearr.config import get_settings
from filearr.models import ImagePrint, Item, ItemStatus, ThumbnailManifest

log = logging.getLogger("filearr.look_alikes")

MAX_DISTANCE = 3
BATCH = 500
#: A picture this even (grey levels, 0-255) has a print of noise only.
_MIN_CONTRAST = 4.0
#: Pictures compared with one that share part of their print; more are alike anyway.
_MAX_NEIGHBOURS = 500


def fingerprint(data: bytes) -> tuple[int, int] | None:
    """The two prints of an encoded picture, or None (plain, or not readable)."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            grey = img.convert("L")
    except Exception:  # noqa: BLE001 - as for thumbnails: unreadable means none
        return None
    if np.asarray(grey, dtype=np.float32).std() < _MIN_CONTRAST:
        return None
    box = Image.Resampling.BOX
    across = np.asarray(grey.resize((9, 8), box), dtype=np.int16)
    down = np.asarray(grey.resize((8, 9), box), dtype=np.int16)
    bits = (across[:, 1:] > across[:, :-1], down[1:, :] > down[:-1, :])
    return tuple(int.from_bytes(np.packbits(b).tobytes(), "big") for b in bits)


def _pairs(prints: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Every pair of rows alike. With at most 3 different bits, one of the four 16-bit
    parts of a print is equal; so each pair shares one of 16 combined keys."""
    h, v = prints[:, 0], prints[:, 1]
    mask = np.uint64(0xFFFF)
    left, right = [], []
    for i in range(4):
        for j in range(4):
            key = ((h >> np.uint64(16 * i)) & mask) << np.uint64(16)
            key |= (v >> np.uint64(16 * j)) & mask
            order = np.argsort(key, kind="stable")
            key = key[order]
            at = np.arange(len(key))
            for step in range(1, _MAX_NEIGHBOURS + 1):
                at = at[at + step < len(key)]
                at = at[key[at] == key[at + step]]
                if not len(at):
                    break
                a, b = order[at], order[at + step]
                near = (np.bitwise_count(h[a] ^ h[b]) <= MAX_DISTANCE) & (
                    np.bitwise_count(v[a] ^ v[b]) <= MAX_DISTANCE
                )
                left.append(a[near])
                right.append(b[near])
    if not left:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    a, b = np.concatenate(left), np.concatenate(right)
    pair = np.unique(np.minimum(a, b) * len(prints) + np.maximum(a, b))
    return pair // len(prints), pair % len(prints)


def _own_numbers(prints: np.ndarray) -> np.ndarray:
    mixed = prints[:, 0] ^ (prints[:, 1] * np.uint64(0x9E3779B97F4A7C15))
    return np.maximum((mixed & np.uint64(2**63 - 1)).astype(np.int64), 1)


def group(prints: np.ndarray) -> np.ndarray:
    """A group number per row of distinct ``(across, down)`` prints; 0 = nothing alike.
    The number comes from the group's first print, so it stays the same between runs."""
    a, b = _pairs(prints)
    out = np.zeros(len(prints), dtype=np.int64)
    if not len(a):
        return out
    start, end = np.concatenate([a, b]), np.concatenate([b, a])
    order = np.lexsort((end, start))
    start, end = start[order], end[order]
    nodes, first = np.unique(start, return_index=True)
    last = np.append(first[1:], len(start))
    # Pictures with the most look-alikes first: they make the best centre.
    own = _own_numbers(prints)
    for k in np.argsort(first - last, kind="stable"):
        node = nodes[k]
        if out[node]:
            continue
        members = end[first[k] : last[k]]
        members = members[out[members] == 0]
        if len(members):
            out[node] = out[members] = own[node]
    return out


def _signed(value: int) -> int:
    return value - 2**64 if value >= 2**63 else value


def _read(keys: list[tuple]) -> list[dict]:
    """Prints of ``[(item id, cache key)]``, for a worker thread. A thumbnail that is
    gone is left out: the next run tries again."""
    settings, rows = get_settings(), []
    for item_id, key in keys:
        try:
            with open(th.abs_path(settings, key), "rb") as f:
                found = fingerprint(f.read())
        except (OSError, ValueError):
            continue
        across, down = (_signed(p) for p in found) if found else (None, None)
        rows.append({"item_id": item_id, "cache_key": key, "across": across, "down": down})
    return rows


def _to_read():
    return (
        select(ThumbnailManifest.item_id, ThumbnailManifest.cache_key)
        .join(Item, Item.id == ThumbnailManifest.item_id)
        .outerjoin(ImagePrint, ImagePrint.item_id == ThumbnailManifest.item_id)
        .where(
            ThumbnailManifest.tier == th.TIER_GRID,
            Item.status == ItemStatus.active,
            Item.file_category == "image",
            Item.file_group.is_distinct_from("raw-photo"),
            Item.sidecar_of.is_(None),
            or_(
                ImagePrint.item_id.is_(None),
                ImagePrint.cache_key != ThumbnailManifest.cache_key,
            ),
        )
    )


async def run(*, minutes: float) -> dict:
    """Read new thumbnails for at most ``minutes``, then group all prints again."""
    deadline = time.monotonic() + minutes * 60
    out = {"read": 0, "waiting": 0, "groups": 0}
    last = None
    while time.monotonic() < deadline:
        page = _to_read().order_by(ThumbnailManifest.item_id).limit(BATCH)
        if last is not None:
            page = page.where(ThumbnailManifest.item_id > last)
        async with db.SessionLocal() as session:
            keys = [tuple(r) for r in (await session.execute(page)).all()]
        if not keys:
            break
        last = keys[-1][0]
        rows = await asyncio.to_thread(_read, keys)
        if not rows:
            continue
        async with db.SessionLocal() as session:
            # Only items that still exist: a purge may have run meanwhile.
            alive = set(
                (
                    await session.execute(
                        select(Item.id)
                        .where(Item.id.in_([r["item_id"] for r in rows]))
                        .with_for_update(key_share=True)
                    )
                ).scalars()
            )
            rows = [r for r in rows if r["item_id"] in alive]
            if not rows:
                continue
            stmt = pg_insert(ImagePrint)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["item_id"],
                    set_={c: stmt.excluded[c] for c in ("cache_key", "across", "down")},
                ),
                rows,
            )
            await session.commit()
        out["read"] += len(rows)
    async with db.SessionLocal() as session:
        out["waiting"] = (
            await session.execute(select(func.count()).select_from(_to_read().subquery()))
        ).scalar_one()
        out["groups"] = await _regroup(session)
    log.info(
        "Similar photos: read %d thumbnails, %d wait for the next run, %d groups",
        out["read"], out["waiting"], out["groups"],
    )
    return out


async def _regroup(session) -> int:
    rows = (
        await session.execute(
            select(ImagePrint.across, ImagePrint.down)
            .where(ImagePrint.across.is_not(None))
            .distinct()
            .order_by(ImagePrint.across, ImagePrint.down)
        )
    ).all()
    await session.rollback()  # no transaction stays open while this computes
    signed = np.array([tuple(r) for r in rows], dtype=np.int64).reshape(-1, 2)
    numbers = await asyncio.to_thread(group, signed.astype(np.uint64))
    # One picture saved twice gives one print: that is a group too, by itself. The
    # number is never 0 for it, so that the report can look at the files.
    alone = numbers == 0
    numbers[alone] = _own_numbers(signed[alone].astype(np.uint64))
    await session.execute(
        text(
            "CREATE TEMP TABLE new_groups (across bigint, down bigint, number bigint)"
            " ON COMMIT DROP"
        )
    )
    for i in range(0, len(signed), 20_000):
        part = slice(i, i + 20_000)
        await session.execute(
            text(
                "INSERT INTO new_groups SELECT * FROM unnest("
                "CAST(:a AS bigint[]), CAST(:d AS bigint[]), CAST(:n AS bigint[]))"
            ),
            {"a": signed[part, 0].tolist(), "d": signed[part, 1].tolist(),
             "n": numbers[part].tolist()},
        )
    # A group counts from two pictures on; the others get no number.
    await session.execute(
        text(
            "WITH sized AS (SELECT p.item_id, CASE WHEN count(*) OVER (PARTITION BY g.number) > 1"
            " THEN g.number END AS number FROM image_prints p"
            " LEFT JOIN new_groups g ON g.across = p.across AND g.down = p.down)"
            " UPDATE image_prints p SET group_number = s.number FROM sized s"
            " WHERE s.item_id = p.item_id AND p.group_number IS DISTINCT FROM s.number"
        )
    )
    count = (
        await session.execute(select(func.count(ImagePrint.group_number.distinct())))
    ).scalar_one()
    await session.commit()
    return count
