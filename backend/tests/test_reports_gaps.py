"""Missing episodes and missing tracks: gaps in the numbers that file names carry."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from filearr.models import Item, ItemStatus, Library
from filearr.reports import ReportParams, get_report, stream_report_rows
from tests.test_move_detection import session  # noqa: F401


async def _library(s, name: str, paths: list[str], *, category="video", group="video-file"):
    lib = Library(name=name, root_path=f"/gaps/{name}", enabled_categories=[])
    s.add(lib)
    await s.flush()
    for p in paths:
        s.add(
            Item(
                library_id=lib.id, path=f"/gaps/{name}/{p}", rel_path=p,
                filename=p.rsplit("/", 1)[-1], extension=p.rsplit(".", 1)[-1], size=1,
                mtime=datetime(2026, 1, 1, tzinfo=UTC), status=ItemStatus.active,
                file_category=category, file_group=group,
            )
        )
    await s.commit()
    return lib


async def _rows(s, report: str, lib, scope=None) -> list[dict]:
    params = ReportParams(library_id=lib.id)
    return [r async for r in stream_report_rows(s, get_report(report), params, scope)]


def _eps(folder: str, season: int, numbers, name="Show") -> list[str]:
    return [f"{folder}/{name} - S{season:02d}E{n:02d} - Title.mkv" for n in numbers]


async def _episodes(s, name, paths):
    lib = await _library(s, name, paths)
    return [
        (r["show"], r["season"], r["missing"], r["missing_count"])
        for r in await _rows(s, "missing_episodes", lib)
    ]


async def test_gap_inside_and_at_the_start_of_a_season(session):  # noqa: F811
    paths = _eps("TV/Show (2001)/Season 01", 1, [1, 2, 5, 6, 8])
    paths += _eps("TV/Show (2001)/Season 02", 2, [2, 3])
    assert await _episodes(session, "gap-basic", paths) == [
        ("TV/Show (2001)", 1, "3-4, 7", 3),
        ("TV/Show (2001)", 2, "1", 1),
    ]


async def test_complete_seasons_and_specials_are_not_listed(session):  # noqa: F811
    paths = _eps("Show/Season 01", 1, range(1, 11)) + _eps("Show/Specials", 0, [3, 9])
    assert await _episodes(session, "gap-none", paths) == []


async def test_double_episodes_count_as_both(session):  # noqa: F811
    paths = [
        "A/Season 1/A - S01E01-E02 - One & Two.avi",
        "A/Season 1/A - S01E03E04.avi",
        "A/Season 1/A.S01E05-06.720p.mkv",
        "A/Season 1/A - S01E07 - 24 Hours.mkv",
        "A/Season 1/A.S01E08-720p.mkv",
        "A/Season 1/A - 1x09 - Old style.avi",
    ]
    assert await _episodes(session, "gap-double", paths) == []


async def test_one_folder_per_episode_and_loose_files(session):  # noqa: F811
    paths = [f"Show/Show.S01E{n:02d}.720p-GRP/show.s01e{n:02d}.mkv" for n in (1, 2, 4)]
    paths += [f"Other.S01E{n:02d}.mkv" for n in (1, 3)] + ["Third.S01E01.mkv"]
    assert await _episodes(session, "gap-folders", paths) == [
        ("Other", 1, "2", 1), ("Show", 1, "3", 1),
    ]


async def test_numbers_that_run_on_across_seasons(session):  # noqa: F811
    paths = _eps("Anime/Season 01", 1, range(1, 27)) + _eps("Anime/Season 02", 2, [27, 28, 30])
    assert await _episodes(session, "gap-absolute", paths) == [("Anime", 2, "29", 1)]


async def test_missing_season_is_named(session):  # noqa: F811
    lib = await _library(
        session, "gap-season",
        _eps("S/Season 01", 1, [1, 2]) + _eps("S/Season 04", 4, [1, 2])
        + _eps("Daily/2019", 2019, [1, 2]),
    )
    rows = await _rows(session, "missing_episodes", lib)
    assert [(r["show"], r["season"], r["missing"], r["missing_seasons"]) for r in rows] == [
        ("S", 4, "", "2-3")
    ]


async def test_subtitles_do_not_stand_in_for_an_episode(session):  # noqa: F811
    lib = await _library(session, "gap-subs", _eps("S/Season 01", 1, [1, 3]))
    session.add(
        Item(
            library_id=lib.id, path="/x", rel_path="S/Season 01/S - S01E02.srt",
            filename="S - S01E02.srt", extension="srt", size=1,
            mtime=datetime(2026, 1, 1, tzinfo=UTC), file_category="video", file_group="subtitle",
        )
    )
    await session.commit()
    [row] = await _rows(session, "missing_episodes", lib)
    assert row["missing"] == "2"


@pytest.mark.parametrize("report", ["missing_episodes", "missing_tracks"])
async def test_limited_user_sees_only_their_files(session, report):  # noqa: F811
    lib = await _library(session, f"gap-scope-{report}", _eps("S/Season 01", 1, [1, 3]))
    assert await _rows(session, report, lib, text("false")) == []


async def _tracks(s, name, paths):
    lib = await _library(s, name, paths, category="audio", group="audio-lossless")
    return [(r["album"], r["disc"], r["missing"]) for r in await _rows(s, "missing_tracks", lib)]


async def test_track_gaps_in_common_name_styles(session):  # noqa: F811
    paths = [f"A/Plain/{n:02d} Song.flac" for n in (1, 2, 4, 5)]
    paths += [f"A/Dots/{n:02d}. Artist - Song.mp3" for n in (2, 3, 4)]
    paths += [f"A/Long/Artist - Album (disc 1) - 01 - {n:02d} - Song.mp3" for n in (1, 2, 3, 5)]
    paths += [f"A/Discs/1-{n:02d} Song.flac" for n in (1, 2, 3, 4)]
    paths += [f"A/Discs/2-{n:02d} Song.flac" for n in (1, 2, 4)]
    assert await _tracks(session, "gap-tracks", paths) == [
        ("A/Discs", 2, "3"), ("A/Dots", 1, "1"), ("A/Long", 1, "4"), ("A/Plain", 1, "3"),
    ]


async def test_folders_that_are_not_an_album_are_left_out(session):  # noqa: F811
    paths = [f"Full/{n:02d} Song.flac" for n in range(1, 13)]
    paths += ["Loose/07 Song.mp3", "Loose/12 Other.mp3", "Loose/31 Third.mp3"]
    paths += [f"Codes/{n} Song.flac" for n in (101, 102, 103, 104)]
    paths += [f"Years/{y} - Song.mp3" for y in (1998, 1999, 2001)]
    paths += ["Mixed/01 A.mp3", "Mixed/03 B.mp3", "Mixed/04 C.mp3"]
    paths += [f"Mixed/Song {c}.mp3" for c in "abcdef"]
    assert await _tracks(session, "gap-notalbum", paths) == []
