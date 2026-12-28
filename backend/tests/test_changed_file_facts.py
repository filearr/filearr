"""What a re-read file keeps in ``items.metadata``: nothing that described its old
contents, and everything that has another source."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from filearr.models import Item, ItemVersion, Library
from tests.test_extract_clear_stale import _set_extractor, db, pg  # noqa: F401

OTHER_SOURCES = {
    "nfo_plot": "from the .nfo", "jr_rating": 5, "_sniffed_mime": "video/x-matroska",
}


@pytest.fixture
def item(db, tmp_path):  # noqa: F811
    async def make(*, read_before=False, title=None, year=None, metadata=None):
        path = tmp_path / "movie.mkv"
        path.write_bytes(b"new contents")
        async with db() as s:
            lib = Library(name=f"l-{datetime.now(UTC).timestamp()}", root_path=str(tmp_path))
            s.add(lib)
            await s.flush()
            row = Item(
                library_id=lib.id, file_category="video", file_group="video",
                status="active", path=str(path), rel_path="movie.mkv",
                filename="movie.mkv", extension="mkv", size=12, mtime=datetime.now(UTC),
                # A scan clears the hashes of a file that changed.
                quick_hash="old" if read_before else None,
                title=title, year=year, metadata_=metadata or {},
            )
            s.add(row)
            await s.commit()
            return str(row.id)

    return make


async def _load(Session, item_id):
    async with Session() as s:
        return (await s.execute(select(Item).where(Item.id == item_id))).scalar_one()


async def _extract(monkeypatch, item_id, found):
    from filearr.tasks.extract import extract_item

    def run(_path):
        if isinstance(found, Exception):
            raise found
        return dict(found)

    _set_extractor(monkeypatch, run)
    await extract_item(item_id)


async def test_a_changed_file_loses_the_facts_of_its_old_contents(db, item, monkeypatch):  # noqa: F811
    iid = await item(metadata={
        "hdr": True, "duration": 10.0, "digests": {"sha256": "old"},
        "_exif_error": "old", **OTHER_SOURCES,
    })
    await _extract(monkeypatch, iid, {"duration": 20.0})
    assert (await _load(db, iid)).metadata_ == {"duration": 20.0, **OTHER_SOURCES}
    async with db() as s:
        patch = (await s.execute(
            select(ItemVersion.patch).where(ItemVersion.item_id == iid)
        )).scalar_one()
    assert patch["duration"] == 20.0 and patch["hdr"] is None  # the history says it went


async def test_an_unchanged_file_keeps_them(db, item, monkeypatch):  # noqa: F811
    iid = await item(read_before=True, metadata={"hdr": True, "digests": {"sha256": "x"}})
    await _extract(monkeypatch, iid, {"duration": 20.0})
    assert (await _load(db, iid)).metadata_ == {
        "hdr": True, "digests": {"sha256": "x"}, "duration": 20.0}


async def test_a_failed_reading_keeps_them_until_one_succeeds(db, item, monkeypatch):  # noqa: F811
    iid = await item(metadata={"hdr": True, **OTHER_SOURCES})
    await _extract(monkeypatch, iid, RuntimeError("broken pipe"))
    meta = (await _load(db, iid)).metadata_
    assert meta["hdr"] is True and "broken pipe" in meta["_extract_error"]
    # The hashes are known by now, so nothing else says that the file had changed.
    await _extract(monkeypatch, iid, {"duration": 20.0})
    assert (await _load(db, iid)).metadata_ == {"duration": 20.0, **OTHER_SOURCES}


async def test_the_title_and_year_follow_the_tags(db, item, monkeypatch):  # noqa: F811
    iid = await item(title="Old", year=1999, metadata={"title": "Old", "year": 1999})
    await _extract(monkeypatch, iid, {"title": "New", "year": 2001})
    row = await _load(db, iid)
    assert (row.title, row.year) == ("New", 2001)


async def test_a_title_from_elsewhere_stays(db, item, monkeypatch):  # noqa: F811
    iid = await item(title="From the nfo", year=2000, metadata={"title": "tag", "year": 1999})
    await _extract(monkeypatch, iid, {"title": "New tag", "year": 2001})
    row = await _load(db, iid)
    assert (row.title, row.year) == ("From the nfo", 2000)


async def test_recognised_text_stays_while_the_bytes_are_the_same(db, item, monkeypatch):  # noqa: F811
    """A file that was only touched: the text pass skips it and returns nothing."""
    from filearr.tasks.extract import _read_hashes

    iid = await item()
    row = await _load(db, iid)
    quick, _mid, full = _read_hashes(row.path, row.size, True)
    for source, kept in ((full or quick, True), ("other", False)):
        async with db() as s:
            r = await s.get(Item, row.id)
            r.quick_hash = r.content_hash = None
            r.metadata_ = {"ocr_text": "hello", "ocr_source_hash": source,
                           "ocr_text_truncated": False}
            await s.commit()
        await _extract(monkeypatch, iid, {"duration": 1.0})
        assert ("ocr_text" in (await _load(db, iid)).metadata_) is kept
