"""Files whose extension lies, and images Pillow cannot open alone.

Live findings 2026-12 (review-3 L3-L8): TypeScript ``.ts`` probed as video, git
``.idx`` probed as subtitles, camera RAW and HEIC without dimensions or
thumbnails, RAR archives unlistable because of a compressed comment."""

from __future__ import annotations

import io
import json
import struct
import uuid
from datetime import UTC, datetime
from pathlib import Path
from zlib import crc32

import pytest
from alembic.config import Config
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import filearr.tasks.extract as extract_mod
from alembic import command
from filearr import imaging, thumbs, worker
from filearr.config import get_settings
from filearr.content_type import CONTENT_GROUP_KEY, content_group, is_ambiguous
from filearr.models import Item, Library
from filearr.tasks.archives import list_archive_members
from filearr.taxonomy_ops import reclassify_now

BACKEND_DIR = Path(__file__).resolve().parent.parent
TYPESCRIPT = b"export interface Foo {\n  bar: string; // caf\xc3\xa9\n}\n"
MPEG_TS = (b"\x47\x40\x00\x10" + b"\x00" * 184) * 20
GIT_PACK_IDX = b"\xfftOc\x00\x00\x00\x02" + bytes(range(256)) * 4
VOBSUB_IDX = b"# VobSub index file, v7 (do not modify this line!)\nsize: 720x576\n"


# --- content_group ---------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "head", "ext_group", "expected"),
    [
        ("src/a.ts", TYPESCRIPT, "video", "source-code"),
        ("src/a.mts", TYPESCRIPT, "video", "source-code"),
        ("src/utf16.ts", "let a = 1".encode("utf-16"), "video", "source-code"),
        ("src/latin1.ts", b"// caf\xe9\nlet a = 1;\n", "video", "source-code"),
        ("pkg/empty.d.ts", b"", "video", "source-code"),
        ("tv/a.ts", MPEG_TS, "video", None),
        ("tv/empty.ts", b"", "video", None),
        ("tv/a.m2ts", TYPESCRIPT, "video", None),
        (".git/objects/pack/p.idx", GIT_PACK_IDX, "subtitle", "other"),
        ("movie.idx", VOBSUB_IDX, "subtitle", None),
        ("_vti_cnf/logo.gif", b"vti_encoding:SR|utf8-nl\r\n", "animated-image", "config-data"),
        ("_vti_cnf/logo.gif", b"GIF89a", "animated-image", None),
        # An operator who re-homed the extension keeps their choice.
        ("src/a.ts", TYPESCRIPT, "script", None),
    ],
)
def test_content_group(name, head, ext_group, expected):
    assert content_group(name, head, ext_group) == expected


def test_only_colliding_names_are_read():
    assert is_ambiguous("a.TS") and is_ambiguous("x/_vti_cnf/a.jpg")
    assert not is_ambiguous("a.mkv") and not is_ambiguous("a.py")


# --- VobSub index without its stream ---------------------------------------- #


def test_idx_without_sub_is_unsupported_not_an_error(tmp_path):
    p = tmp_path / "movie.idx"
    p.write_bytes(VOBSUB_IDX)
    meta = extract_mod.extract_video(str(p))
    assert meta["unsupported"] is True and "_extract_error" not in meta


# --- HEIC ------------------------------------------------------------------- #


def test_heic_dimensions_and_thumbnail(tmp_path, monkeypatch):
    assert imaging.register_heif()
    p = tmp_path / "IMG_0001.HEIC"
    Image.new("RGB", (640, 480), "red").save(p, format="HEIF")
    # Undo the registration, so the code under test has to do it itself.
    for registry in (Image.OPEN, Image.SAVE):
        registry.pop("HEIF")
    Image.ID.remove("HEIF")
    monkeypatch.setattr(imaging, "_heif_state", None)
    meta = extract_mod.extract_image(str(p))
    assert (meta["width"], meta["height"]) == (640, 480)
    tb = thumbs.generate_image_thumb(str(p), thumbs.TIER_GRID, get_settings())
    assert tb is not None and tb.width > tb.height


# --- camera RAW (exiftool faked; real cameras need real files) --------------- #


def _jpeg(size, color="blue") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def fake_exiftool(tmp_path, monkeypatch):
    """Point settings at a script that prints canned JSON."""
    tool, out = tmp_path / "exiftool", tmp_path / "out.json"
    tool.write_text(f"#!/bin/sh\ncat '{out}'\n")
    tool.chmod(0o755)
    monkeypatch.setattr(get_settings(), "exiftool_path", str(tool))

    def answer(**tags):
        import base64

        out.write_text(json.dumps([{
            k: "base64:" + base64.b64encode(v).decode() if isinstance(v, bytes) else v
            for k, v in tags.items()
        }]))

    return answer


def test_raw_dimensions_come_from_exiftool_not_the_embedded_thumbnail(tmp_path, fake_exiftool):
    # TIFF-based: Pillow alone would happily report 160x120.
    p = tmp_path / "shot.DNG"
    Image.new("RGB", (160, 120)).save(p, format="TIFF")
    fake_exiftool(ImageSize="4032 3024", Orientation=1)
    assert extract_mod.extract_image(str(p)) == {"width": 4032, "height": 3024, "format": "DNG"}


def test_raw_thumbnail_uses_largest_decodable_preview_upright(tmp_path, fake_exiftool):
    p = tmp_path / "shot.erf"
    p.write_bytes(b"raw")
    fake_exiftool(
        Orientation=6,
        JpgFromRaw=b"\xff\xd8\xff broken" * 5000,
        PreviewImage=_jpeg((1200, 800)),
        ThumbnailImage=_jpeg((160, 120)),
    )
    tb = thumbs.generate_image_thumb(str(p), thumbs.TIER_GRID, get_settings())
    assert tb is not None
    assert tb.height > tb.width, "orientation 6 must turn the landscape preview to portrait"
    assert tb.height > 160, "the small thumbnail must not win over the preview"


def test_raw_previews_rank_by_pixels_not_bytes(tmp_path, fake_exiftool):
    p = tmp_path / "shot.erf"
    p.write_bytes(b"raw")
    bulky = io.BytesIO()
    Image.new("RGB", (160, 120)).save(bulky, format="TIFF")
    preview = _jpeg((640, 480))
    assert len(bulky.getvalue()) > len(preview)
    fake_exiftool(PreviewImage=preview, ThumbnailTIFF=bulky.getvalue())
    tb = thumbs.generate_image_thumb(str(p), thumbs.TIER_GRID, get_settings())
    assert tb is not None and tb.width > 160


def test_raw_preview_the_camera_already_rotated_is_left_alone(tmp_path, fake_exiftool):
    p = tmp_path / "shot.arw"
    p.write_bytes(b"raw")
    fake_exiftool(Orientation=6, PreviewImage=_jpeg((800, 1200)))
    tb = thumbs.generate_image_thumb(str(p), thumbs.TIER_GRID, get_settings())
    assert tb is not None and tb.height > tb.width


def test_generic_raw_extension_and_dicom_are_unsupported(tmp_path, fake_exiftool):
    p = tmp_path / "memory.raw"
    p.write_bytes(b"\x00" * 64)
    fake_exiftool(Error="Unknown file type")
    assert extract_mod.extract_image(str(p)) == {"unsupported": True}
    assert extract_mod.extract_image("/x/scan.dcm") == {"unsupported": True}
    assert thumbs.generate_image_thumb(str(p), thumbs.TIER_GRID, get_settings()) is None


def test_raw_without_exiftool_is_a_dependency_problem(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "exiftool_path", "no-such-exiftool")
    p = tmp_path / "shot.nef"
    p.write_bytes(b"raw")
    assert extract_mod.extract_image(str(p))["_extract_error_kind"] == "dependency"


# --- RAR with a compressed comment ------------------------------------------- #


def _rar3_with_compressed_comment() -> bytes:
    def block(kind: int, flags: int, body: bytes, data: bytes = b"") -> bytes:
        head = struct.pack("<BHH", kind, flags, 7 + len(body)) + body
        return struct.pack("<H", crc32(head) & 0xFFFF) + head + data

    def entry(kind: int, name: bytes, method: int, data: bytes, size: int) -> bytes:
        body = struct.pack(
            "<LLBLLBBHL", len(data), size, 2, crc32(data), 0x5A000000, 29, method,
            len(name), 0x20,
        ) + name
        return block(kind, 0x8000, body, data)

    return (
        b"Rar!\x1a\x07\x00"
        + block(0x73, 0, b"\x00" * 6)
        + entry(0x7A, b"CMT", 0x33, b"\x01\x02\x03\x04", 40)
        + entry(0x74, b"photos/one.jpg", 0x30, b"hello", 5)
        + block(0x7B, 0x4000, b"")
    )


def test_rar_with_compressed_comment_lists_without_any_tool(tmp_path, monkeypatch):
    import rarfile

    def no_tool(*_a, **_k):
        raise rarfile.RarCannotExec("Cannot find working tool")

    monkeypatch.setattr(rarfile, "tool_setup", no_tool)
    p = tmp_path / "photos.rar"
    p.write_bytes(_rar3_with_compressed_comment())
    archive = list_archive_members(str(p))["archive"]
    assert archive["member_count"] == 1
    assert archive["members"] == [{"name": "photos/one.jpg", "size": 5}]


# --- extract_item and taxonomy reclassify, real Postgres ---------------------- #


@pytest.fixture
async def db(pg_uri, monkeypatch):
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
    engine = create_async_engine(pg_uri.replace("postgresql://", "postgresql+psycopg://", 1))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM items"))
        await conn.execute(text("DELETE FROM libraries"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(extract_mod, "SessionLocal", maker)

    import filearr.tasks.index_sync as index_sync

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(index_sync.sync_items, "defer_async", _noop)
    monkeypatch.setattr(index_sync, "queue_for_search", _noop)
    monkeypatch.setattr(worker, "defer_index_sync", _noop)
    monkeypatch.setattr(get_settings(), "thumbs_enabled", False)
    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    yield maker
    await engine.dispose()


async def _video_item(maker, path: Path, **over) -> uuid.UUID:
    async with maker() as s:
        lib = Library(name=f"L-{uuid.uuid4()}", root_path=str(path.parent))
        s.add(lib)
        await s.flush()
        item = Item(**{
            "library_id": lib.id, "file_category": "video", "file_group": "video",
            "status": "active", "path": str(path), "rel_path": path.name,
            "filename": path.name, "extension": path.suffix.lstrip("."),
            "size": 100, "mtime": datetime.now(UTC),
            "metadata_": {}, "user_metadata": {}, "external_ids": {}, "tags": [], **over,
        })
        s.add(item)
        await s.commit()
        return item.id


async def _get(maker, item_id) -> Item:
    async with maker() as s:
        return (await s.execute(select(Item).where(Item.id == item_id))).scalar_one()


async def test_typescript_leaves_video_and_its_old_error_behind(db, tmp_path):
    p = tmp_path / "index.ts"
    p.write_bytes(TYPESCRIPT)
    item_id = await _video_item(db, p, title="index", metadata_={
        "title": "index", "_extract_error": "Invalid data found", "_extract_error_kind": "error",
    })
    await extract_mod.extract_item(str(item_id))
    item = await _get(db, item_id)
    assert (item.file_category, item.file_group) == ("development", "source-code")
    assert item.metadata_[CONTENT_GROUP_KEY] == "source-code"
    assert "_extract_error" not in item.metadata_ and "title" not in item.metadata_
    assert item.title is None

    # A taxonomy reclassify derives from the extension; it must not undo this.
    async with db() as s:
        await reclassify_now(s)
    assert (await _get(db, item_id)).file_group == "source-code"

    # The same path turning into a real recording goes back to video.
    p.write_bytes(MPEG_TS)
    await extract_mod.extract_item(str(item_id))
    item = await _get(db, item_id)
    assert item.file_category == "video" and CONTENT_GROUP_KEY not in item.metadata_


async def test_reclassify_drops_a_stamp_whose_group_is_gone(db, tmp_path):
    p = tmp_path / "a.ts"
    p.write_bytes(TYPESCRIPT)
    item_id = await _video_item(
        db, p, file_category="development", file_group="deleted-group",
        metadata_={CONTENT_GROUP_KEY: "deleted-group"},
    )
    async with db() as s:
        await reclassify_now(s)
    item = await _get(db, item_id)
    assert item.file_group == "video" and CONTENT_GROUP_KEY not in item.metadata_


