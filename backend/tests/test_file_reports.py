"""The clean-up reports: vanished files, films kept more than once, leftover folders."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import update

from filearr.models import Item, ItemStatus, Library
from filearr.reports import ReportParams, get_report, stream_report_rows
from tests.test_move_detection import session  # noqa: F401


async def _library(s, name, files, **lib_kw):
    """``files``: ``{path: {column: value}}``."""
    lib = Library(name=name, root_path=f"/fr/{name}", **{"enabled_categories": [], **lib_kw})
    s.add(lib)
    await s.flush()
    for p, kw in files.items():
        base = {
            "size": 1000, "file_category": "video", "file_group": "video-file",
            "status": ItemStatus.active, "mtime": datetime(2026, 1, 1, tzinfo=UTC),
        }
        s.add(Item(library_id=lib.id, path=f"/fr/{name}/{p}", rel_path=p,
                   filename=p.rsplit("/", 1)[-1],
                   extension=p.rsplit(".", 1)[-1].lower(), **{**base, **kw}))
    await s.commit()
    return lib


async def _rows(s, report, lib=None, scope=None):
    params = ReportParams(library_id=lib.id if lib else None)
    return [r async for r in stream_report_rows(s, get_report(report), params, scope)]


@pytest.fixture
async def s(session):  # noqa: F811
    from sqlalchemy import text

    await session.execute(text("DELETE FROM items"))
    await session.execute(text("DELETE FROM libraries"))
    await session.commit()
    return session


# ---- vanished files --------------------------------------------------------- #
GONE = {"status": ItemStatus.missing}


async def test_vanished_files_say_whether_a_copy_is_left(s):
    lib = await _library(s, "van", {
        "Old/a.mkv": {**GONE, "size": 500, "quick_hash": "qa"},
        "Old/b.mkv": {**GONE, "size": 700, "quick_hash": "qb"},
        "Old/sub/c.mkv": {**GONE, "size": 5, "quick_hash": "qc"},
        "Old/here.mkv": {},
        "Old/binned.mkv": {"status": ItemStatus.trashed},
    })
    await _library(s, "van2", {"copy of a.mkv": {"size": 500, "quick_hash": "qa"}})
    rows = await _rows(s, "vanished_files", lib)
    assert [(r["folder"], r["missing_files"], r["copy_elsewhere"], r["no_copy"], r["size"],
             r["size_without_copy"]) for r in rows] == [
        ("Old", 2, 1, 1, 1200, 700), ("Old/sub", 1, 0, 1, 5, 5)]


async def test_a_vanished_file_with_other_contents_has_no_copy(s):
    lib = await _library(s, "van3", {
        "a": {**GONE, "quick_hash": "q", "content_hash": "c1"},
        "b": {**GONE, "quick_hash": "m", "mid_hash": "m1"},
        "empty": {**GONE, "size": 0, "quick_hash": "e"},
        "unread": {**GONE},
    })
    await _library(s, "van4", {
        "a": {"quick_hash": "q", "content_hash": "c2"},
        "b": {"quick_hash": "m", "mid_hash": "m2"},
        "empty": {"size": 0, "quick_hash": "e"},
        "unread": {},
    })
    (row,) = await _rows(s, "vanished_files", lib)
    assert (row["missing_files"], row["copy_elsewhere"]) == (4, 0)


async def test_what_does_not_prove_that_a_copy_is_left(s):
    lib = await _library(s, "van7", {
        "same/file": {**GONE, "quick_hash": "p"},
        "unsure": {**GONE, "quick_hash": "u"},
        "off": {**GONE, "quick_hash": "o"},
    })
    await _library(s, "van8", {
        "file": {"quick_hash": "p"},  # the same file, seen by a library that was not scanned
        "u1": {"quick_hash": "u", "content_hash": "1"},
        "u2": {"quick_hash": "u", "content_hash": "2"},
    })
    await _library(s, "van9", {"o": {"quick_hash": "o"}}, enabled=False)
    await s.execute(update(Item).where(Item.quick_hash == "p").values(path="/one/place"))
    await s.commit()
    assert sum(r["copy_elsewhere"] for r in await _rows(s, "vanished_files", lib)) == 0


async def test_the_vanished_file_itself_is_no_copy(s):
    """Listed by another library, under another name, or as a link to it."""
    from sqlalchemy import text

    from filearr.models import Agent

    same = {"quick_hash": "q", "content_hash": "c", "size": 100}
    outer = await _library(s, "O", {
        "p/1": {**same, **GONE}, "p/2": {**same, "quick_hash": "r", "content_hash": "r",
                                         "dev": 1, "inode": 5, **GONE}})
    inner = await _library(s, "I", {"1": same})
    await _library(s, "L", {
        "link": {**same, "symlink_target": "/fr/O/p/1"},
        "name": {**same, "quick_hash": "r", "content_hash": "r", "dev": 2, "inode": 5}})
    agent = Agent(name="X", hostname="X", platform="linux", last_seen_at=datetime.now(UTC))
    s.add(agent)
    await s.flush()
    for lib, root in ((outer, "/d"), (inner, "/d/p")):
        await s.execute(text("UPDATE libraries SET root_path = :r, source_agent_id = :a"
                             " WHERE id = :l"), {"r": root, "a": agent.id, "l": lib.id})
        await s.execute(text("UPDATE items SET path = rel_path WHERE library_id = :l"),
                        {"l": lib.id})
    await s.commit()
    [r] = await _rows(s, "vanished_files", outer)
    assert (r["missing_files"], r["copy_elsewhere"]) == (2, 0)


async def test_a_copy_the_caller_may_not_see_is_not_counted(s):
    lib = await _library(s, "van5", {"a": {**GONE, "quick_hash": "q"}})
    await _library(s, "van6", {"a": {"quick_hash": "q"}})
    (row,) = await _rows(s, "vanished_files", scope=Item.library_id == lib.id)
    assert row["copy_elsewhere"] == 0


# ---- films ------------------------------------------------------------------ #
def _film(title="Film", year=2001, height=1080, size=1000, **kw):
    n = kw.pop("n", height)
    meta = {"height": height, "width": height * 16 // 9, "duration": 6000.0, "video_codec": "h264",
            **kw.pop("meta", {})}
    return {"title": title, "year": year, "size": size, "quick_hash": f"{title}{year}{n}{size}",
            "metadata_": meta, **kw}


async def _films(s, scope=None):
    return [r["rel_path"] for r in await _rows(s, "film_copies", scope=scope)]


async def test_one_film_in_two_libraries_best_first(s):
    await _library(s, "sd", {
        "The Film (2001)/f.avi": _film(title="The Film", height=480, size=700),
        "Single (2002)/s.mkv": _film(title="Single", year=2002),
        "Film (1980)/f.mkv": _film(year=1980),
    })
    await _library(s, "hd", {"Film (2001)/f.mkv": _film(title="film", size=9000)})
    rows = await _rows(s, "film_copies")
    assert [(r["library"], r["copies"], r["resolution"], r["minutes"]) for r in rows] == [
        ("hd", 2, "1920x1080", 100), ("sd", 2, "853x480", 100)]


async def test_what_is_not_a_second_copy_of_a_film(s):
    await _library(s, "not", {
        # episodes, parts, extras, a disc, a short clip, subtitles
        "Show/Show S01E01.mkv": _film(title="Show", n=1),
        "Show/Show S01E02.mkv": _film(title="Show", n=2),
        "P (2001)/P (2001) cd1.avi": _film(title="P", n=1),
        "P (2001)/P (2001) cd2.avi": _film(title="P", n=2),
        "T (2001)/T.mkv": _film(title="T", n=1),
        "T (2001)/T-trailer.mkv": _film(title="T", n=2),
        "T (2001)/Extras/making of.mkv": _film(title="T", n=3),
        "D (2001)/BDMV/STREAM/00001.m2ts": _film(title="D", n=1),
        "D (2001)/BDMV/STREAM/00002.m2ts": _film(title="D", n=2),
        "C (2001)/C.mkv": _film(title="C", n=1),
        "C (2001)/clip.mkv": _film(title="C", n=2, meta={"duration": 30.0}),
        "C (2001)/C.srt": _film(title="C", n=3, file_group="subtitle"),
        # the same bytes twice: that is in the duplicate reports
        "I/a.mkv": _film(title="I", n=1),
        "I/b.mkv": _film(title="I", n=1),
        # two names of one file
        "H/a.mkv": _film(title="H", n=1, dev=1, inode=7),
        "H/b.mkv": _film(title="H", n=2, dev=1, inode=7),
        # two films with one title and year
        "X/a.mkv": _film(title="X", n=1, external_ids={"imdb": "tt1"}),
        "X/b.mkv": _film(title="X", n=2, external_ids={"imdb": "tt2"}),
    })
    assert await _films(s) == []


async def test_equal_inodes_on_two_machines_are_two_files(s):
    from filearr.models import Agent

    agent = Agent(name="nas", hostname="nas", platform="linux", cert_fingerprint="FP:inode")
    s.add(agent)
    await s.flush()
    await _library(s, "here", {"M/a.mkv": _film(title="M", n=1, dev=1, inode=7)})
    await _library(s, "there", {
        "M/b.mkv": _film(title="M", n=2, dev=1, inode=7, source_agent_id=agent.id)})
    assert len(await _films(s)) == 2


async def test_an_edited_title_counts_and_identical_copies_do_not(s):
    await _library(s, "edit", {
        "c1.mkv": _film(title="Crash", n=1, user_metadata={"title": "Crash (Cronenberg)"}),
        "c2.mkv": _film(title="Crash", n=2),
        "y1.mkv": _film(title="Y", n=1), "y2.mkv": _film(title="Z", n=2, user_metadata={
            "title": "Y", "year": 2001}),
        "i1.mkv": _film(title="I", n=1, content_hash="c"), "i2.mkv": _film(title="I", n=1),
    })
    assert sorted(await _films(s)) == ["y1.mkv", "y2.mkv"]


async def test_a_film_whose_title_ends_in_a_part_number_counts(s):
    await _library(s, "part", {
        "Saga Part 2 (2001)/Saga Part 2 (2001) 720p.mkv": _film(title="Saga Part 2", height=720),
        "Saga Part 2 (2001)/Saga Part 2 (2001) 1080p.mkv": _film(title="Saga Part 2"),
    })
    assert len(await _films(s)) == 2


async def test_film_copies_the_caller_may_not_see(s):
    a = await _library(s, "fa", {"a.mkv": _film(height=720)})
    await _library(s, "fb", {"b.mkv": _film()})
    assert len(await _films(s)) == 2
    assert await _films(s, Item.library_id == a.id) == []


# ---- leftovers -------------------------------------------------------------- #
IMG = {"file_category": "image", "file_group": "raster-image"}
NFO = {"file_category": "document", "file_group": "text"}
SRT = {"file_group": "subtitle"}


async def test_folders_with_only_companion_files(s):
    lib = await _library(s, "left", {
        "Gone (2001)/Gone.nfo": NFO,
        "Gone (2001)/poster.jpg": IMG,
        "Gone (2001)/Subs/en.srt": SRT,
        "Here (2002)/Here.mkv": {},
        "Here (2002)/Here.nfo": NFO,
        "Here (2002)/Subs/en.srt": SRT,
        "Here (2002)/More/back.nfo": NFO,
        "Album/CD1/01.flac": {"file_category": "audio", "file_group": "audio-lossless"},
        "Album/Scans/cover.jpg": IMG,
        # media further down
        "Show/tvshow.nfo": NFO,
        "Show/Season 1/e.mkv": {},
        "Show/Season 2/season.nfo": NFO,
        # a photo is not a companion
        "Holiday/beach.jpg": IMG,
        "Posters/cover.jpg": IMG,
        # an image of the film
        "Disc (2003)/Disc.iso": {"file_category": "archive", "file_group": "disk-image"},
        "Disc (2003)/Disc.nfo": NFO,
        "loose.nfo": NFO,
    })
    rows = await _rows(s, "leftover_folders", lib)
    assert [(r["folder"], r["files"]) for r in rows] == [
        ("Gone (2001)", 3), ("Show/Season 2", 1)]


async def test_no_leftovers_where_files_are_filtered(s):
    lib = await _library(s, "leftf", {"Gone/a.nfo": NFO}, enabled_categories=["video"])
    assert await _rows(s, "leftover_folders", lib) == []
    await s.execute(update(Library).values(enabled_categories=[]))
    await s.commit()
    assert len(await _rows(s, "leftover_folders", lib)) == 1
    # A caller who cannot see everything may be missing the media.
    assert await _rows(s, "leftover_folders", lib, Item.library_id == lib.id) == []
    await s.execute(update(Library).values(exclude_globs=["*.mkv"]))
    await s.commit()
    assert await _rows(s, "leftover_folders", lib) == []


# ---- audio in another language ---------------------------------------------- #
def _spoken(*audio, subs=(), **kw):
    """``audio``: a language, or ``(language, title)``."""
    tracks = [{"codec": "ac3", **dict(zip(("language", "title"), (a if isinstance(a, tuple)
               else (a,)), strict=False))} for a in audio]
    tracks = [{k: v for k, v in t.items() if v} for t in tracks]
    return {"metadata_": {"audio_tracks": tracks,
                          "subtitle_tracks": [{"language": x} for x in subs]}, **kw}


async def test_folders_whose_videos_are_in_another_language(s):
    await _library(s, "A", {
        "Show/Season 1/1.mkv": _spoken("jpn", subs=["eng"], size=10),
        "Show/Season 1/2.mkv": _spoken("jpn", "ger", size=20),
        "Show/Season 1/3.mkv": _spoken("jpn", "eng", size=40),
        "Film/f.mkv": _spoken("fre", ("eng", "Director's Commentary"), size=500),
    })
    rows = await _rows(s, "foreign_audio")
    assert [(r["folder"], r["files"], r["audio"], r["with_subtitles"], r["size"], r["example"])
            for r in rows] == [
        ("Film", 1, "fre", 0, 500, "f.mkv"),
        ("Show/Season 1", 2, "ger+jpn, jpn", 1, 30, "1.mkv")]


async def test_what_is_not_audio_in_another_language(s):
    lib = await _library(s, "A", {
        "a/1.mkv": _spoken("eng"), "a/2.mkv": _spoken("EN"), "a/3.mkv": _spoken("en-US"),
        # Not labelled, or no words: nobody knows.
        "a/4.mkv": _spoken("jpn", None), "a/5.mkv": _spoken("zxx"), "a/6.mkv": _spoken("und"),
        "a/7.mkv": {"metadata_": {}}, "a/8.mkv": {"metadata_": {"audio_tracks": None}},
        "a/9.mkv": _spoken(("ger", "Commentary")),
        "a/Trailers/t.mkv": _spoken("ger"), "a/f-trailer.mkv": _spoken("ger"),
        "a/gone.mkv": _spoken("ger", **GONE),
        "a/link.mkv": _spoken("ger", symlink_target="/x"),
        "a/song.mka": _spoken("ger", file_category="audio", file_group="lossy-audio"),
    })
    assert await _rows(s, "foreign_audio") == []
    assert await _rows(s, "foreign_audio", lib) == []


async def test_the_wanted_language_is_a_setting(s, monkeypatch):
    from filearr.config import get_settings

    await _library(s, "A", {"d/1.mkv": _spoken("ger", subs=["eng"]), "e/2.mkv": _spoken("eng")})
    monkeypatch.setattr(get_settings(), "audio_languages", "ger, deu,de")
    assert [r["folder"] for r in await _rows(s, "foreign_audio")] == ["e"]
    # Nonsense is ignored, never put into the pattern.
    monkeypatch.setattr(get_settings(), "audio_languages", ".*, e|g")
    assert [r["folder"] for r in await _rows(s, "foreign_audio")] == ["d"]


async def test_audio_of_files_the_caller_may_not_see(s):
    a = await _library(s, "A", {"d/1.mkv": _spoken("ger")})
    await _library(s, "B", {"d/1.mkv": _spoken("ger")})
    rows = await _rows(s, "foreign_audio", scope=Item.library_id == a.id)
    assert [r["library"] for r in rows] == ["A"]
