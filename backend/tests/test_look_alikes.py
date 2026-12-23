"""Similar photos: fingerprints from thumbnails, groups, and the report."""

import io
import os
import random
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from filearr import look_alikes as la
from filearr import thumbs as th
from filearr.config import get_settings
from filearr.models import ImagePrint, Item, Library, ThumbnailManifest
from filearr.reports import ReportParams, get_report, stream_report_rows
from tests.test_move_detection import session  # noqa: F401


def _photo(seed: int, size=(320, 240)) -> Image.Image:
    rnd = random.Random(seed)
    img = Image.new("RGB", (320, 240), (rnd.randrange(256),) * 3)
    draw = ImageDraw.Draw(img)
    for _ in range(25):
        x, y = rnd.randrange(300), rnd.randrange(220)
        color = tuple(rnd.randrange(256) for _ in range(3))
        draw.ellipse((x - 40, y - 40, x + 40, y + 40), fill=color)
    return img.resize(size)


def _webp(img: Image.Image, quality=80) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=quality)
    return buf.getvalue()


def _distance(a, b) -> int:
    return max((x ^ y).bit_count() for x, y in zip(a, b, strict=True))


def test_a_smaller_worse_copy_has_nearly_the_same_print():
    original = la.fingerprint(_webp(_photo(1)))
    copy = la.fingerprint(_webp(_photo(1, (200, 150)), quality=30))
    other = la.fingerprint(_webp(_photo(2)))
    assert _distance(original, copy) <= la.MAX_DISTANCE < _distance(original, other)


def test_a_plain_picture_has_no_print():
    assert la.fingerprint(_webp(Image.new("RGB", (320, 200), "white"))) is None
    assert la.fingerprint(b"not an image") is None


def test_a_slowly_changing_series_is_not_one_group():
    # Each picture is near the next one only.
    series = [(1 << (3 * n)) - 1 for n in range(5)]
    prints = np.array([[h, 5] for h in [*series, (1 << 60) - 1]], dtype=np.uint64)
    groups = la.group(prints)
    assert groups[0] == groups[1] != 0
    assert groups[0] != groups[4]
    assert groups[5] == 0  # alone


def test_both_prints_must_be_near():
    prints = np.array([[0, 0], [1, (1 << 40) - 1]], dtype=np.uint64)
    assert list(la.group(prints)) == [0, 0]


def test_grouping_finds_every_pair_within_the_limit():
    rnd = random.Random(7)
    rows = []
    for _ in range(300):
        h, v = rnd.getrandbits(64), rnd.getrandbits(64)
        rows.append((h, v))
        for bit in rnd.sample(range(64), la.MAX_DISTANCE):
            h ^= 1 << bit
        for bit in rnd.sample(range(64), la.MAX_DISTANCE):
            v ^= 1 << bit
        rows.append((h, v))
    groups = la.group(np.array(rows, dtype=np.uint64))
    assert all(groups[i] == groups[i + 1] != 0 for i in range(0, len(rows), 2))
    assert len(set(groups)) == 300


def test_grouping_a_large_collection_is_quick():
    rng = np.random.default_rng(1)
    prints = rng.integers(0, 2**63, size=(300_000, 2), dtype=np.uint64)
    prints[:20_000, 0] = prints[0, 0]  # many pictures with one print alike
    started = time.monotonic()
    la.group(prints)
    assert time.monotonic() - started < 30


@pytest.fixture
async def central(session, tmp_path, monkeypatch):  # noqa: F811
    from filearr import db

    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", maker)
    monkeypatch.setattr(get_settings(), "config_dir", str(tmp_path))
    await session.execute(text("DELETE FROM items"))
    lib = Library(name=f"la-{time.time()}", root_path="/la", enabled_categories=[])
    session.add(lib)
    await session.commit()
    session.lib = lib
    return session


def _store(key: str, img: Image.Image) -> None:
    path = Path(th.abs_path(get_settings(), key))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_webp(img))


async def _add(s, name: str, img: Image.Image, *, group="image", digest=None) -> Item:
    item = Item(
        library_id=s.lib.id, path=f"/la/{name}", rel_path=name, filename=name,
        extension=name.rsplit(".", 1)[-1], size=len(name) * 100, mtime=datetime.now(UTC),
        content_hash=digest or f"c{name}", quick_hash=f"q{name}", file_category="image",
        file_group=group, metadata_={"width": img.width, "height": img.height},
    )
    s.add(item)
    await s.flush()
    key = th.item_key(get_settings(), item, th.TIER_GRID)
    _store(key, img)
    s.add(
        ThumbnailManifest(
            item_id=item.id, tier=th.TIER_GRID, cache_key=key, bytes=1, source="image"
        )
    )
    await s.commit()
    return item


async def _report(s, scope=None) -> list[dict]:
    report = get_report("similar_photos")
    return [r async for r in stream_report_rows(s, report, ReportParams(), scope)]


async def test_similar_photos_are_reported_largest_first(central):
    await _add(central, "small.jpg", _photo(1, (160, 120)))
    await _add(central, "original.jpg", _photo(1))
    await _add(central, "other.jpg", _photo(2))
    out = await la.run(minutes=5)
    assert (out["read"], out["groups"], out["waiting"]) == (3, 1, 0)
    rows = await _report(central)
    assert [(r["rel_path"], r["files_in_group"]) for r in rows] == [
        ("original.jpg", 2), ("small.jpg", 2)
    ]
    assert rows[0]["resolution"] == "320x240"
    assert await _report(central, text("items.rel_path = 'small.jpg'")) == []


async def test_identical_files_and_raw_pairs_are_not_similar_photos(central):
    await _add(central, "a.jpg", _photo(1), digest="same")
    await _add(central, "b.jpg", _photo(1), digest="same")
    await _add(central, "c.jpg", _photo(2))
    await _add(central, "c.cr2", _photo(2), group="raw-photo")
    await la.run(minutes=5)
    assert await _report(central) == []


async def test_a_run_goes_on_where_the_last_one_stopped(central):
    for n in range(3):
        await _add(central, f"{n}.jpg", _photo(n))
    out = await la.run(minutes=0)
    assert (out["read"], out["waiting"]) == (0, 3)
    assert (await la.run(minutes=5))["read"] == 3
    assert (await la.run(minutes=5))["read"] == 0


async def test_a_changed_photo_leaves_its_group(central):
    a = await _add(central, "a.jpg", _photo(1))
    await _add(central, "b.jpg", _photo(1, (200, 150)))
    await la.run(minutes=5)
    assert len(await _report(central)) == 2
    row = (
        await central.execute(select(ThumbnailManifest).where(ThumbnailManifest.item_id == a.id))
    ).scalar_one()
    key = "ab" * 16
    _store(key, _photo(9))
    row.cache_key = key
    await central.commit()
    assert (await la.run(minutes=5))["read"] == 1
    assert await _report(central) == []


async def test_a_missing_thumbnail_is_tried_again_later(central):
    a = await _add(central, "a.jpg", _photo(1))
    os.unlink(th.abs_path(get_settings(), th.item_key(get_settings(), a, th.TIER_GRID)))
    await la.run(minutes=5)
    assert (await central.execute(select(ImagePrint))).all() == []
