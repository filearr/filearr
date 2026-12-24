"""Copied folders and the size history of libraries."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from filearr import db, folder_copies, growth
from filearr.models import FolderCopy, Item, ItemStatus, LibrarySize, ScanRun
from filearr.reports import ReportParams, get_report, stream_report_rows
from tests.test_file_reports import _library
from tests.test_move_detection import session  # noqa: F401


@pytest.fixture
async def s(session, monkeypatch):  # noqa: F811
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", maker)
    for t in ("scan_runs", "items", "libraries"):
        await session.execute(text(f"DELETE FROM {t}"))
    await session.commit()
    return session


def f(key, size=100, full=True, **kw):
    return {"quick_hash": key, "content_hash": f"c{key}" if full else None, "size": size, **kw}


async def _copied(s) -> dict:
    await folder_copies.run()
    rows = await s.execute(select(FolderCopy))
    return {r.folder: r for r in rows.scalars()}


async def test_a_copied_folder_and_where_its_copy_is(s):
    a = await _library(s, "A", {
        "Old/Trip/1.jpg": f("1"), "Old/Trip/sub/2.jpg": f("2"), "Old/Trip/x.nfo": {},
        "Old/keep.jpg": f("only here"),
    })
    b = await _library(s, "B", {
        "2012/Trip/1.jpg": f("1"), "2012/Trip/sub/2.jpg": f("2"), "2012/Trip/3.jpg": f("3"),
    })
    got = await _copied(s)
    # Neither "Old" (keep.jpg) nor "2012/Trip" (3.jpg), nor "Old/Trip/sub" by itself.
    # "2012/Trip/sub" has one file only.
    assert list(got) == ["Old/Trip"]
    r = got["Old/Trip"]
    assert (r.library_id, r.files, r.bytes, r.not_compared, r.read_in_full) == (
        a.id, 2, 200, 1, True)
    assert (r.copy_library_id, r.copy_folder, r.copy_files) == (b.id, "2012/Trip", 2)


async def test_copies_inside_the_folder_do_not_count(s):
    await _library(s, "A", {
        "D/a/1": f("1"), "D/b/1": f("1"), "D/a/2": f("2"), "D/b/2": f("2"),
        # A name that sorts between "D/" and "D/a/", with nothing copied.
        "D-x/9": f("9"), "D-x/8": f("8"),
    })
    await folder_copies.run()
    rows = [r async for r in stream_report_rows(
        s, get_report("copied_folders"), ReportParams(), None)]
    # All copies are in D, so D itself must stay, and only one of the two can go.
    assert [(r["folder"], r["copy_folder"], r["files_there"]) for r in rows] == [
        ("D/a", "D/b", 2)]


async def test_all_listed_folders_can_go_together(s):
    await _library(s, "A", {
        # b has all of a, and c the rest of b: b can go, but then a must stay.
        "a/1": f("1"), "a/2": f("2"),
        "b/x/1": f("1"), "b/y/2": f("2"), "b/3": f("3"),
        "c/3": f("3"), "c/own": f("4"),
        # 25 equal folders: one stays.
        **{f"many/{i:02d}/{n}": f(n) for i in range(25) for n in ("m1", "m2")}, "many/x": f("x"),
    })
    got = await _copied(s)
    assert "b" in got and "a" not in got and "c" not in got
    assert sum(k.startswith("many/") for k in got) == 24


async def test_a_library_inside_another_is_no_copy(s):
    from sqlalchemy import update

    from filearr.models import Library

    outer = await _library(s, "O", {"photos/1": f("1"), "photos/2": f("2"), "x/2": f("2")})
    inner = await _library(s, "I", {"1": f("1"), "2": f("2")})
    await s.execute(update(Library).values(root_path="/data").where(Library.id == outer.id))
    await s.execute(
        update(Library).values(root_path="/data/photos/").where(Library.id == inner.id))
    await s.execute(text("UPDATE items SET path = '/data/' || rel_path WHERE library_id = :l"),
                    {"l": outer.id})
    await s.execute(text("UPDATE items SET path = '/data/photos/' || rel_path"
                         " WHERE library_id = :l"), {"l": inner.id})
    await s.commit()
    assert await _copied(s) == {}
    for lib, folder in ((outer, "photos"), (inner, "")):
        assert (await folder_copies.check(s, lib.id, folder))["copied"] == 1  # x/2


async def test_a_folder_is_not_its_own_copy_after_the_root_was_changed(s):
    lib = await _library(s, "A", {"a/1": f("1"), "a/2": f("2")})
    await s.execute(text("UPDATE libraries SET root_path = '/moved'"))  # not scanned since
    await s.commit()
    assert (await folder_copies.check(s, lib.id, "a"))["copied"] == 0
    assert (await folder_copies.check(s, lib.id, ""))["copied"] == 0


async def test_two_names_of_one_file_are_no_copies(s):
    lib = await _library(s, "A", {
        "a/1": f("1", dev=1, inode=1), "a/2": f("2", dev=1, inode=2),
        "b/1": f("1", dev=1, inode=1), "b/2": f("2", dev=1, inode=2),
        "c/3": f("3", dev=1, inode=3), "c/4": f("4", dev=1, inode=4),
        "d/3": f("3", dev=1, inode=5), "d/4": f("4", dev=1, inode=6), "d/5": f("5"),
    })
    # The same share, mounted a second time.
    twice = await _library(s, "B", {"1": f("8", dev=1, inode=8), "2": f("9", dev=1, inode=9)})
    await _library(s, "C", {"1": f("8", dev=2, inode=8), "2": f("9", dev=2, inode=9)})
    assert list(await _copied(s)) == ["c"]
    assert (await folder_copies.check(s, twice.id, ""))["copied"] == 0
    assert (await folder_copies.check(s, lib.id, "a"))["copied"] == 0
    assert (await folder_copies.check(s, lib.id, "c"))["copied"] == 2


async def test_a_library_that_may_be_gone_proves_nothing(s):
    a = await _library(s, "A", {"a/1": f("1"), "a/2": f("2"), "own": f("3")})
    b = await _library(s, "B", {"b/1": f("1"), "b/2": f("2"), "own": f("4")})

    async def copied():
        return "a" in await _copied(s), (await folder_copies.check(s, a.id, "a"))["copied"]

    assert await copied() == (True, 2)
    at = datetime(2026, 12, 1, tzinfo=UTC)
    s.add(ScanRun(library_id=b.id, status="failed", started_at=at))
    await s.commit()
    assert await copied() == (False, 0)
    s.add(ScanRun(library_id=b.id, status="finished", started_at=at.replace(day=2)))
    s.add(ScanRun(library_id=b.id, status="running", started_at=at.replace(day=3)))
    await s.commit()
    assert await copied() == (True, 2)
    await s.execute(text("UPDATE libraries SET enabled = false WHERE id = :b"), {"b": b.id})
    await s.commit()
    assert await copied() == (False, 0)


async def test_copies_spread_over_several_folders(s):
    await _library(s, "A", {
        "all/1": f("1"), "all/2": f("2"), "all/3": f("3"),
        "x/one": f("1"), "x/two": f("2"), "y/three": f("3"), "x/own": f("4"), "y/own": f("5"),
    })
    got = await _copied(s)
    assert list(got) == ["all"]
    assert (got["all"].copy_folder, got["all"].copy_files) == ("x", 2)


async def test_equal_samples_with_other_contents_are_not_copies(s):
    await _library(s, "A", {
        "a/1": f("1"), "a/2": {**f("2"), "content_hash": "other"},
        "b/1": f("1"), "b/2": f("2"),
        # One side was not read in full, the other was read twice with two results.
        "c/1": f("1", full=False), "c/2": f("2", full=False), "z/2": f("2"),
    })
    got = await _copied(s)
    assert "a" not in got and "c" not in got
    lib = (await s.execute(text("SELECT id FROM libraries"))).scalar_one()
    assert (await folder_copies.check(s, lib, "c"))["copied"] == 1  # only 1, as in the job
    assert (await folder_copies.check(s, lib, "a"))["copied"] == 1


async def test_an_agents_full_checksum_needs_no_samples(s):
    big = 10**6
    a = await _library(s, "A", {
        "a/1": f("1", size=big, mid_hash="m1"), "a/2": f("2", size=big, mid_hash="m2")})
    await _library(s, "B", {
        "b/1": f("1", size=big), "b/2": f("2", size=big), "b/own": f("3"),
        # Two samples of a large file are not enough.
        "c/1": f("8", size=big, full=False), "d/1": f("8", size=big, full=False)})
    assert list(await _copied(s)) == [""]  # all of A
    got = await folder_copies.check(s, a.id, "a")
    assert (got["copied"], got["copied_by_samples"]) == (2, 0)


async def test_samples_only_is_said(s):
    await _library(s, "A", {
        "a/1": f("1", full=False), "a/2": f("2", full=False),
        "b/1": f("1", full=False), "b/2": f("2", full=False),
        "m/1": f("3", full=False, mid_hash="m1"), "m/2": f("4"),
        "n/1": f("3", full=False, mid_hash="m2"), "n/2": f("4"),
    })
    got = await _copied(s)
    assert set(got) == {"a"} and not got["a"].read_in_full


async def test_what_does_not_make_a_folder_copied(s):
    gone = {"status": ItemStatus.missing}
    await _library(s, "A", {
        "a/1": f("1"), "a/2": f("2"), "gone/1": f("1", **gone), "gone/2": f("2", **gone),
        "e/1": f("e", size=0), "e/2": f("e", size=0), "l/1": f("1", symlink_target="../a/1"),
        "l/2": f("2", symlink_target="../a/2"),
        # Mostly files nobody could compare.
        "u/1": f("7"), "u/2": f("8"), "u/x": {}, "u/y": {}, "u/z": {},
        "v/1": f("7"), "v/own": f("8b"), "w/2": f("8"), "w/own": f("9"),
    })
    assert await _copied(s) == {}


async def test_a_second_run_replaces_the_first(s):
    await _library(s, "A", {"a/1": f("1"), "a/2": f("2"), "b/1": f("1"), "b/2": f("2")})
    assert len(await _copied(s)) == 1
    await s.execute(text("DELETE FROM items WHERE rel_path LIKE 'b/%'"))
    await s.commit()
    assert await _copied(s) == {}


async def test_who_cannot_see_every_library_gets_no_rows(s):
    lib = await _library(s, "A", {"a/1": f("1"), "a/2": f("2"), "b/1": f("1"), "b/2": f("2")})
    await folder_copies.run()
    rows = [r async for r in stream_report_rows(
        s, get_report("copied_folders"), ReportParams(), Item.library_id == lib.id)]
    assert rows == []


# ---- growth ----------------------------------------------------------------- #
DAY = date(2026, 12, 24)


async def test_sizes_are_stored_once_a_day_and_the_past_comes_from_scans(s):
    lib = await _library(s, "A", {"1": f("1", size=10), "2": f("2", size=5),
                                  "3": f("3", status=ItemStatus.missing)})

    def run(day, files, **kw):
        at = datetime(2026, 12, day, 6, tzinfo=UTC)
        return ScanRun(**{"library_id": lib.id, "status": "finished", "started_at": at,
                          "finished_at": at, "stats": {"seen": files, "bytes_seen": files * 10},
                          **kw})

    s.add_all([run(1, 7), run(2, 1, rel_path="sub"), run(3, 1, status="failed"), run(4, 8),
               run(5, 0, stats={})])
    await s.commit()
    assert await growth.record(DAY) == {"libraries": 1, "past_days": 2}
    assert await growth.record(DAY) == {"libraries": 1, "past_days": 0}
    rows = (await s.execute(select(LibrarySize).order_by(LibrarySize.day))).scalars().all()
    assert [(r.day.day, r.files, r.bytes) for r in rows] == [(1, 7, 70), (4, 8, 80), (24, 2, 15)]
    assert await growth.since(s, DAY) == {lib.id: (date(2026, 12, 1), 7, 70)}


async def test_growth_is_measured_over_thirty_days_if_known(s):
    lib = await _library(s, "A", {})
    for m, d, files in ((10, 1, 1), (11, 20, 2), (12, 1, 3), (12, 24, 4)):
        s.add(LibrarySize(library_id=lib.id, day=date(2026, m, d), files=files, bytes=files))
    await s.commit()
    assert (await growth.since(s, DAY))[lib.id][1] == 2


# ---- one folder ------------------------------------------------------------- #
async def test_what_of_a_folder_exists_elsewhere(s):
    a = await _library(s, "A", {
        "F_1/full": f("1"), "F_1/sub/samples": f("2", full=False), "F_1/x.nfo": {},
        "F_1/small": f("3", size=5), "F_1/big": f("4", size=50),
        "F_1/twice": f("5"), "F_1/sub/twice": f("5"),  # both copies are in the folder
        "F_1/other": {**f("6"), "content_hash": "x"},
        "F_1/gone": f("7", status=ItemStatus.missing), "F_1/empty": f("8", size=0),
        "Fx1/five": f("5b"),  # "_" is no wildcard
    })
    b = await _library(s, "B", {"1": f("1"), "2": f("2"), "6": f("6"), "4": f("4", size=51)})
    got = await folder_copies.check(s, a.id, "F_1")
    first = [x["rel_path"] for x in got.pop("largest_only_here")]
    assert got == {"files": 8, "copied": 2, "copied_by_samples": 1, "not_compared": 1,
                   "only_here": 5, "only_here_bytes": 355}
    assert first == ["F_1/other", "F_1/sub/twice", "F_1/twice", "F_1/big", "F_1/small"]
    # Who cannot see the other library is not told what is in it.
    assert (await folder_copies.check(s, a.id, "F_1", Item.library_id == a.id))["copied"] == 0
    whole = await folder_copies.check(s, b.id, "")
    assert (whole["files"], whole["copied"]) == (4, 2)
    assert (await folder_copies.check(s, a.id, "none"))["files"] == 0


async def _agent(s, platform="linux"):
    from filearr.models import Agent

    agent = Agent(name="X", hostname="X", platform=platform, last_seen_at=datetime.now(UTC))
    s.add(agent)
    await s.flush()
    return agent.id


async def _at(s, lib, root, agent=None):
    """Move a library to ``root``. Agents store the relative path as the path."""
    await s.execute(text("UPDATE libraries SET root_path = :r, source_agent_id = :a"
                         " WHERE id = :l"), {"r": root, "a": agent, "l": lib.id})
    await s.execute(text("UPDATE items SET path = :r || rel_path WHERE library_id = :l"),
                    {"r": "" if agent else f"{root}/", "l": lib.id})
    await s.commit()


@pytest.mark.parametrize(("platform", "outer_root", "inner_root"), [
    ("linux", "/data", "/data/photos"),
    ("windows", "C:\\Data", "c:\\data\\Photos"),
])
async def test_libraries_inside_each_other_on_an_agent(s, platform, outer_root, inner_root):
    agent = await _agent(s, platform)
    outer = await _library(s, "O", {"photos/1": f("1"), "photos/2": f("2")})
    inner = await _library(s, "I", {"1": f("1"), "2": f("2")})
    await _at(s, outer, outer_root, agent)
    await _at(s, inner, inner_root, agent)
    assert await _copied(s) == {}
    assert (await folder_copies.check(s, outer.id, "photos"))["copied"] == 0
    assert (await folder_copies.check(s, inner.id, ""))["copied"] == 0


async def test_a_root_changed_but_not_scanned_since(s):
    outer = await _library(s, "O", {"photos/1": f("1"), "photos/2": f("2")})
    inner = await _library(s, "I", {"1": f("1"), "2": f("2")})
    await _at(s, outer, "/data")
    await _at(s, inner, "/data/photos")
    await s.execute(text("UPDATE libraries SET root_path = '/new' WHERE id = :l"),
                    {"l": outer.id})
    await s.commit()
    assert await _copied(s) == {}
    assert (await folder_copies.check(s, inner.id, ""))["copied"] == 0


async def test_a_file_that_only_the_inner_library_lists(s):
    outer = await _library(s, "O", {
        "p/1": f("1"), "p/2": f("2"), "q/1": f("1"), "q/2": f("2"), "q/own": f("3")})
    inner = await _library(s, "I", {"1": f("1"), "only": f("9")})
    await _at(s, outer, "/data")
    await _at(s, inner, "/data/p")
    assert await _copied(s) == {}
    got = await folder_copies.check(s, outer.id, "p")
    assert (got["files"], got["copied"]) == (3, 2)
    assert [x["rel_path"] for x in got["largest_only_here"]] == ["p/only"]
    # An access limit applies to those files too.
    got = await folder_copies.check(s, outer.id, "p", Item.library_id == outer.id)
    assert (got["files"], got["copied"]) == (2, 2)
    # Out of date or not, nobody knows: said, but not counted as the last copy.
    await s.execute(text("UPDATE libraries SET enabled = false WHERE id = :l"), {"l": inner.id})
    await s.commit()
    got = await _copied(s)
    assert (got["p"].files, got["p"].not_compared) == (2, 1)
    got = await folder_copies.check(s, outer.id, "p")
    assert (got["files"], got["copied"], got["not_compared"]) == (3, 2, 1)


async def test_a_hidden_name_of_the_copy_changes_nothing(s):
    a = await _library(s, "A", {"x/1": f("1", dev=1, inode=1)})
    b = await _library(s, "B", {"1": f("1", dev=1, inode=2)})
    await _library(s, "H", {"1": f("1", dev=1, inode=2)})
    visible = Item.library_id.in_([a.id, b.id])
    assert (await folder_copies.check(s, a.id, "x", visible))["copied"] == 1
    assert (await folder_copies.check(s, a.id, "x"))["copied"] == 1


async def test_very_many_copies_have_no_single_place(s):
    await _library(s, "A", {
        **{f"d{i:02d}/{n}": f(n) for i in range(25) for n in ("1", "2")}, "own": f("x")})
    await folder_copies.run()
    rows = [r async for r in stream_report_rows(
        s, get_report("copied_folders"), ReportParams(), None)]
    assert {r["copy_folder"] for r in rows} == {"many places"}
