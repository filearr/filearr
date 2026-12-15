"""Photos get upright thumbnails, and sideways ones made earlier are replaced
without touching any other category's cache."""

from __future__ import annotations

import io
import os

import pytest
from PIL import Image
from sqlalchemy import select

from filearr import thumbs as th
from filearr.config import get_settings
from filearr.models import Item, ThumbnailManifest

from .test_agent_thumbs import (
    _hdrs,
    _jpeg,
    _seed,
    _url,
    db_maker,  # noqa: F401 - fixture
)
from .test_agent_thumbs import client as agent_client  # noqa: F401 - fixture
from .test_thumbnails_p12 import _no_disk_guard, _seed_image, env  # noqa: F401 - fixtures

# Which stored quadrant is displayed at TL, TR, BL, BR for each EXIF orientation.
# agent/internal/thumbs/orientation_test.go holds the same table.
UPRIGHT = {
    1: "RGBW", 2: "GRWB", 3: "WBGR", 4: "BWRG",
    5: "RBGW", 6: "BRWG", 7: "WGBR", 8: "GWRB",
}
COLOURS = {"R": (255, 0, 0), "G": (0, 255, 0), "B": (0, 0, 255), "W": (255, 255, 255)}


def _photo(orientation: int | None, fmt: str = "JPEG", size=(800, 400)) -> bytes:
    w, h = size
    img = Image.new("RGB", size)
    for i, name in enumerate("RGBW"):
        x, y = (i % 2) * w // 2, (i // 2) * h // 2
        img.paste(COLOURS[name], (x, y, x + w // 2, y + h // 2))
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    buf = io.BytesIO()
    img.save(buf, fmt, exif=exif)
    return buf.getvalue()


def _distance(a, b) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def _corners(data: bytes) -> str:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = img.size
    out = ""
    for y in (h // 4, 3 * h // 4):
        for x in (w // 4, 3 * w // 4):
            px = img.getpixel((x, y))
            out += min(COLOURS, key=lambda c: _distance(px, COLOURS[c]))  # noqa: B023
    return out


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF"])
@pytest.mark.parametrize("orientation", sorted(UPRIGHT))
def test_thumbnail_is_upright(tmp_path, fmt, orientation):
    src = tmp_path / f"p.{fmt.lower()}"
    src.write_bytes(_photo(orientation, fmt))
    tb = th.generate_image_thumb(str(src), th.TIER_GRID, get_settings())
    assert tb is not None
    assert _corners(tb.data) == UPRIGHT[orientation]
    assert (tb.height > tb.width) == (orientation >= 5)


@pytest.mark.parametrize("orientation", [None, 0, 9])
def test_missing_or_invalid_orientation_is_left_alone(tmp_path, orientation):
    src = tmp_path / "p.jpg"
    src.write_bytes(_photo(orientation))
    tb = th.generate_image_thumb(str(src), th.TIER_GRID, get_settings())
    assert _corners(tb.data) == UPRIGHT[1]


def test_broken_exif_keeps_the_thumbnail(tmp_path):
    raw = _photo(6)
    at = raw.index(b"Exif\x00\x00") + 6
    src = tmp_path / "p.jpg"
    src.write_bytes(raw[:at] + b"\xff" * 12 + raw[at + 12 :])
    assert th.generate_image_thumb(str(src), th.TIER_GRID, get_settings()) is not None


def test_only_image_keys_move_on():
    s = get_settings()
    assert th.generator_version(s, "image") == s.thumbnail_generator_version + 1
    for category in ("video", "audio", "document", "three-d-cad", None):
        assert th.generator_version(s, category) == s.thumbnail_generator_version


# --- replacing thumbnails made earlier --------------------------------------- #


async def _old_thumb(maker, settings, item_id, *, source="image", category=None) -> str:
    """Give the item a thumbnail from the previous generator."""
    async with maker() as s:
        item = (await s.execute(select(Item).where(Item.id == item_id))).scalar_one()
        if category:
            item.file_category = category
        key = th.cache_key(
            item.content_hash or item.quick_hash,
            settings.thumbnail_generator_version,
            th.TIER_GRID,
        )
        path = th.abs_path(settings, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:  # noqa: ASYNC230 - test setup
            fh.write(_jpeg())
        s.add(
            ThumbnailManifest(
                item_id=item.id, tier=th.TIER_GRID, cache_key=key, bytes=1, source=source
            )
        )
        await s.commit()
    return key


async def test_old_image_thumbnail_is_replaced_on_view(env, tmp_path):  # noqa: F811
    item_id = await _seed_image(env["maker"], tmp_path)
    (tmp_path / "pic.png").write_bytes(_photo(6))
    old = await _old_thumb(env["maker"], env["settings"], item_id)
    r = await env["client"].get(f"/api/v1/items/{item_id}/thumb?tier=grid")
    assert r.status_code == 200
    assert _corners(r.content) == UPRIGHT[6]
    assert r.headers["etag"].strip('"') != old
    assert "immutable" in r.headers["cache-control"]
    # The second view is a plain cache hit on the new one.
    again = await env["client"].get(f"/api/v1/items/{item_id}/thumb?tier=grid")
    assert again.headers["etag"] == r.headers["etag"]


async def test_old_thumbnail_is_kept_when_it_cannot_be_redone(env, tmp_path):  # noqa: F811
    item_id = await _seed_image(env["maker"], tmp_path)
    old = await _old_thumb(env["maker"], env["settings"], item_id)
    (tmp_path / "pic.png").unlink()  # e.g. the mount is down
    r = await env["client"].get(f"/api/v1/items/{item_id}/thumb?tier=grid")
    assert r.status_code == 200
    assert r.content == _jpeg()
    assert r.headers["etag"].strip('"') == old
    # Not for a year: the browser must ask again.
    assert r.headers["cache-control"] == "public, max-age=300"


async def test_old_video_thumbnail_is_left_alone(env, tmp_path):  # noqa: F811
    item_id = await _seed_image(env["maker"], tmp_path)
    old = await _old_thumb(
        env["maker"], env["settings"], item_id, source="video", category="video"
    )
    r = await env["client"].get(f"/api/v1/items/{item_id}/thumb?tier=grid")
    assert r.status_code == 200
    assert r.headers["etag"].strip('"') == old
    assert "immutable" in r.headers["cache-control"]


async def test_agent_upgrade_replaces_and_old_agent_never_downgrades(agent_client):  # noqa: F811
    c, maker, settings = agent_client
    agent_id, item_id, fp, ref = await _seed(maker)
    base = settings.thumbnail_generator_version
    old = th.cache_key("ch123", base, th.TIER_GRID)
    new = th.cache_key("ch123", base + 1, th.TIER_GRID)

    async def push(key, body):
        return await c.post(
            _url(agent_id), content=body, headers=_hdrs(fp, ref, "x.jpg", "grid", key=key)
        )

    async def view():
        return await c.get(f"/api/v1/items/{item_id}/thumb?tier=grid")

    # An agent that has not been upgraded keeps working; its image is provisional.
    sideways, turned = _jpeg(), _jpeg(30, 40)
    assert (await push(old, sideways)).status_code == 201
    r = await view()
    assert r.content == sideways
    assert r.headers["cache-control"] == "public, max-age=300"

    # After its upgrade the new image takes over ...
    assert (await push(new, turned)).status_code == 201
    r = await view()
    assert r.content == turned
    assert "immutable" in r.headers["cache-control"]

    # ... and a late upload under the old key changes nothing.
    assert (await push(old, sideways)).status_code == 200
    assert (await view()).content == turned
