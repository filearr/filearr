"""Removing missing files by hand, stored reports, kept rows, and what came in lately."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from filearr import report_store
from filearr import worker as worker_mod
from filearr.config import get_settings
from filearr.models import ChangeWarning, Item, ItemStatus, KeptRow, Library, Removal, ReportRun

from .test_reports_p11 import api  # noqa: F401 - fixture

NOW = datetime.now(UTC)


@pytest.fixture
async def ctx(api, monkeypatch):  # noqa: F811
    client, maker = api
    async with maker() as s:
        for table in ("report_runs", "kept_rows", "removals"):
            await s.execute(text(f"DELETE FROM {table}"))
        lib = Library(name="Films", root_path="/films")
        s.add(lib)
        await s.commit()
        lib_id = str(lib.id)
    yield client, maker, lib_id


async def _add(maker, lib, path, **kw):
    kw = {"size": 10, "file_category": "video", "mtime": NOW, "status": "active", **kw}
    if kw["status"] == "missing":
        kw.setdefault("missing_since", NOW - timedelta(days=90))
    async with maker() as s:
        it = Item(library_id=uuid.UUID(lib), path=f"/films/{path}", rel_path=path,
                  filename=path.rsplit("/", 1)[-1], extension=path.rsplit(".", 1)[-1], **kw)
        s.add(it)
        await s.commit()
        return it.id


async def _state(maker):
    async with maker() as s:
        rows = await s.execute(select(Item.rel_path, Item.status, Item.deleted_at))
        return {r.rel_path: (r.status.value, r.deleted_at) for r in rows}


# --- removing missing files -------------------------------------------------- #
SEEN = NOW.isoformat()


async def _some_missing(maker, lib):
    await _add(maker, lib, "Old/a.mkv", status="missing", tags=["mine"])
    await _add(maker, lib, "Old/deep/b.mkv", status="missing", user_metadata={"note": "x"})
    parent = await _add(maker, lib, "Old/c.mkv", status="missing")
    await _add(maker, lib, "Old/c.nfo", status="missing", sidecar_of=parent)
    await _add(maker, lib, "Old/still.mkv")
    await _add(maker, lib, "Old2/d.mkv", status="missing")
    await _add(maker, lib, "Olc/e.mkv", status="missing")


async def test_remove_and_undo(ctx):
    client, maker, lib = ctx
    await _some_missing(maker, lib)
    url = f"/api/v1/libraries/{lib}"
    seen = (await client.get(f"{url}/missing?path=Old")).json()
    assert (seen["files"], seen["bytes"], seen["edited"], seen["copied"]) == (3, 30, 2, 0)
    assert seen["warning_open"] is False and seen["removals"] == []
    assert (await client.get(f"{url}/missing")).json()["files"] == 5

    r = await client.post(f"{url}/missing/remove", json={"path": "Old", "seen_at": SEEN})
    assert r.status_code == 200, r.text
    state = await _state(maker)
    gone = {p for p, (s, _) in state.items() if s == "trashed"}
    assert gone == {"Old/a.mkv", "Old/deep/b.mkv", "Old/c.mkv", "Old/c.nfo"}
    assert state["Old/still.mkv"][0] == "active" and state["Old2/d.mkv"][0] == "missing"
    # Browse no longer lists them.
    tree = (await client.get(f"{url}/tree?path=Old")).json()
    assert [i["filename"] for i in tree["items"]] == ["still.mkv"]

    # A second removal is its own: undoing the first does not touch it.
    await client.post(f"{url}/missing/remove", json={"path": "Old2", "seen_at": SEEN})
    listed = (await client.get(f"{url}/missing")).json()["removals"]
    assert [(x["folder"], x["files"]) for x in listed] == [("Old2", 1), ("Old", 3)]
    r = await client.post(f"{url}/removals/{listed[1]['id']}/undo")
    assert r.json() == {"files": 3}
    state = await _state(maker)
    assert state["Old/a.mkv"] == ("missing", None) and state["Old2/d.mkv"][0] == "trashed"
    async with maker() as s:
        a = await s.scalar(select(Item).where(Item.rel_path == "Old/a.mkv"))
        assert a.tags == ["mine"] and a.missing_since is not None
    assert (await client.post(f"{url}/removals/{listed[1]['id']}/undo")).status_code == 404


async def test_nothing_is_removed_that_was_not_agreed_to(ctx):
    client, maker, lib = ctx
    await _some_missing(maker, lib)
    url = f"/api/v1/libraries/{lib}/missing/remove"
    before = await _state(maker)
    assert (await client.post(url, json={"path": "Nope", "seen_at": SEEN})).status_code == 409
    assert (await client.post(url, json={"path": "../x", "seen_at": SEEN})).status_code == 422
    assert (await client.post(url, json={"path": "Old"})).status_code == 422
    async with maker() as s:
        s.add(ChangeWarning(library_id=uuid.UUID(lib), severity="problem", facts={}))
        await s.commit()
    r = await client.post(url, json={"path": "Old", "seen_at": SEEN})
    assert r.status_code == 409 and "unusual changes" in r.json()["detail"]
    assert await _state(maker) == before
    async with maker() as s:
        assert (await s.scalars(select(Removal))).all() == []


async def test_only_files_missing_for_a_day_when_somebody_looked(ctx):
    """A disk that is not there, a folder scanned alone, an agent: not every case gets a
    warning. And a tab can stay open over a night's scan."""
    client, maker, lib = ctx
    url = f"/api/v1/libraries/{lib}/missing"
    for name, hours in (("old.mkv", 30), ("fresh.mkv", 20), ("later.mkv", -1)):
        await _add(maker, lib, name, status="missing", missing_since=NOW - timedelta(hours=hours))
    await _add(maker, lib, "undated.mkv", status="missing", missing_since=None)
    seen = (await client.get(url)).json()
    assert (seen["files"], seen["recent"], seen["bytes"]) == (1, 3, 10)
    # Agreed to two days ago: then nothing had been missing for a day.
    old = (NOW - timedelta(days=2)).isoformat()
    assert (await client.post(f"{url}/remove", json={"seen_at": old})).status_code == 409
    # A time in the future does not make them older.
    far = (NOW + timedelta(days=9)).isoformat()
    assert (await client.post(f"{url}/remove", json={"seen_at": far})).json()["files"] == 1
    assert {p for p, (st, _) in (await _state(maker)).items() if st == "trashed"} == {"old.mkv"}


@pytest.mark.parametrize("name", ["Old ", " ", "a\\b"])
async def test_removal_takes_the_folder_by_its_exact_name(ctx, name):
    client, maker, lib = ctx
    await _some_missing(maker, lib)
    await _add(maker, lib, "a/b/other.mkv", status="missing")
    await _add(maker, lib, f"{name}/this.mkv", status="missing")
    url = f"/api/v1/libraries/{lib}/missing"
    assert (await client.get(url, params={"path": name})).json()["files"] == 1
    await client.post(f"{url}/remove", json={"path": name, "seen_at": SEEN})
    gone = {p for p, (st, _) in (await _state(maker)).items() if st == "trashed"}
    assert gone == {f"{name}/this.mkv"}


async def test_the_purge_leaves_what_came_back_meanwhile(ctx, monkeypatch):
    client, maker, lib = ctx
    from filearr import search
    from filearr.tasks.scan import _mark_found

    old = NOW - timedelta(days=90)
    ids = [await _add(maker, lib, f"{n}.mkv", status="trashed", deleted_at=old) for n in range(4)]
    monkeypatch.setattr(worker_mod, "PURGE_CHUNK", 1)
    sent: list = []

    async def _during(part):
        if not sent:
            async with maker() as s:
                await _mark_found(s, [i for i in ids if str(i) not in part])
                await s.commit()
        sent.extend(part)

    monkeypatch.setattr(search, "delete_docs", _during)
    assert await worker_mod.purge_recycle_bin(0) == 1
    assert len(sent) == 1
    assert sorted(st for st, _ in (await _state(maker)).values()) == ["active"] * 3


async def test_folder_names_are_not_patterns(ctx):
    client, maker, lib = ctx
    for p in ("100%/a.mkv", "100x/b.mkv", "a_b/c.mkv", "axb/d.mkv", "Ünï/e.mkv"):
        await _add(maker, lib, p, status="missing")
    for folder in ("100%", "a_b", "Ünï"):
        got = (await client.get(f"/api/v1/libraries/{lib}/missing", params={"path": folder})).json()
        assert got["files"] == 1, folder


async def test_the_purge_deletes_removed_entries_after_their_time(ctx, monkeypatch):
    client, maker, lib = ctx
    from filearr import search

    async def _none(ids):
        return None

    monkeypatch.setattr(search, "delete_docs", _none)
    await _some_missing(maker, lib)
    await client.post(
        f"/api/v1/libraries/{lib}/missing/remove", json={"path": "Old", "seen_at": SEEN}
    )
    assert await worker_mod.purge_recycle_bin(0) == 0
    async with maker() as s:
        old = NOW - timedelta(days=get_settings().recycle_retention_days + 1)
        await s.execute(update(Item).where(Item.status == ItemStatus.trashed)
                        .values(deleted_at=old))
        await s.execute(update(Removal).values(removed_at=old))
        await s.commit()
    assert await worker_mod.purge_recycle_bin(0) == 4
    assert set(await _state(maker)) == {"Old/still.mkv", "Old2/d.mkv", "Olc/e.mkv"}
    assert (await client.get(f"/api/v1/libraries/{lib}/missing")).json()["removals"] == []


# --- stored reports ----------------------------------------------------------- #
async def _report(client, rid, **q):
    r = await client.get(f"/api/v1/reports/{rid}", params=q)
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_quick_report_is_never_stored(ctx):
    client, maker, lib = ctx
    await _add(maker, lib, "A/x.mkv", status="missing")
    assert (await _report(client, "vanished_files"))["computed_at"] is None
    await _add(maker, lib, "B/y.mkv", status="missing")
    assert [r["folder"] for r in (await _report(client, "vanished_files"))["rows"]] == ["A", "B"]


async def test_a_slow_report_is_stored_until_asked_for_again(ctx, monkeypatch):
    client, maker, lib = ctx
    monkeypatch.setattr(report_store, "SLOW_S", 0.0)
    for n in range(5):
        await _add(maker, lib, f"F{n}/x.mkv", status="missing", size=100 - n)
    first = await _report(client, "vanished_files", limit=2)
    assert first["computed_at"] and first["has_more"]
    await _add(maker, lib, "New/y.mkv", status="missing", size=1000)
    pages = [await _report(client, "vanished_files", limit=2, offset=o) for o in (0, 2, 4)]
    assert [r["folder"] for p in pages for r in p["rows"]] == ["F0", "F1", "F2", "F3", "F4"]
    assert [p["has_more"] for p in pages] == [True, True, False]
    assert pages[0]["computed_at"] == first["computed_at"]
    again = await _report(client, "vanished_files", limit=2, fresh=True)
    assert [r["folder"] for r in again["rows"]] == ["New", "F0"]
    # The nightly task does the same.
    await _add(maker, lib, "Newer/z.mkv", status="missing", size=2000)
    await report_store.refresh_stored()
    assert (await _report(client, "vanished_files"))["rows"][0]["folder"] == "Newer"
    # Removing files changes the answer.
    await client.post(
        f"/api/v1/libraries/{lib}/missing/remove", json={"path": "Newer", "seen_at": SEEN}
    )
    assert (await _report(client, "vanished_files"))["rows"][0]["folder"] == "New"


async def test_stored_rows_per_library_equal_live_ones(ctx, monkeypatch):
    client, maker, lib = ctx
    async with maker() as s:
        other = Library(name="Other", root_path="/other")
        s.add(other)
        await s.commit()
        other_id = str(other.id)
    for n in range(4):
        await _add(maker, lib if n % 2 else other_id, f"G{n}/Show S01E0{n + 1}.mkv")
        await _add(maker, lib if n % 2 else other_id, f"G{n}/Show S01E09.mkv")
        await _add(maker, lib if n % 2 else other_id, f"V{n}/x.mkv", status="missing")
    ids = ("vanished_files", "missing_episodes", "library_health", "largest_folders",
           "leftover_folders", "missing_tracks", "foreign_audio", "film_copies")
    live = {(r, i): (await _report(client, r, library_id=i))["rows"]
            for r in ids for i in (lib, other_id)}
    monkeypatch.setattr(report_store, "SLOW_S", 0.0)
    for r in ids:
        await _report(client, r)
    for (r, i), rows in live.items():
        assert (await _report(client, r, library_id=i))["rows"] == rows, r
    # A deleted library takes its rows along.
    async with maker() as s:
        await s.execute(text("DELETE FROM libraries WHERE id = :i"), {"i": other_id})
        await s.commit()
    assert {r["library_id"] for r in (await _report(client, "vanished_files"))["rows"]} == {lib}


async def test_limited_callers_never_get_stored_rows(ctx, monkeypatch):
    client, maker, lib = ctx
    monkeypatch.setattr(report_store, "SLOW_S", 0.0)
    await _add(maker, lib, "A/x.mkv", status="missing")
    await _report(client, "vanished_files")

    from filearr.security import PermissionContext

    monkeypatch.setattr(PermissionContext, "sql_clause",
                        lambda self, **kw: Item.rel_path == "nothing")
    got = await _report(client, "vanished_files")
    assert got["rows"] == [] and got["can_keep"] is False and got["computed_at"] is None
    r = await client.put("/api/v1/reports/vanished_files/kept", json={"key": "k", "mark": "m"})
    assert r.status_code == 403


# --- rows to keep ------------------------------------------------------------- #
@pytest.mark.parametrize("slow", [1.0, 0.0])
async def test_keep_a_row_until_it_changes(ctx, monkeypatch, slow):
    client, maker, lib = ctx
    monkeypatch.setattr(report_store, "SLOW_S", slow)
    for f in ("A", "B", "C"):
        await _add(maker, lib, f"{f}/x.mkv", status="missing")
    url = "/api/v1/reports/vanished_files"
    b = (await _report(client, "vanished_files"))["rows"][1]
    assert b["folder"] == "B" and b["keep"]["kept"] is False
    mine = {"key": b["keep"]["key"], "mark": b["keep"]["mark"]}
    assert (await client.put(f"{url}/kept", json=mine)).status_code == 204
    got = await _report(client, "vanished_files")
    assert [r["folder"] for r in got["rows"]] == ["A", "C"] and got["kept"] == 1
    got = await _report(client, "vanished_files", show_kept=True)
    assert [r["keep"]["kept"] for r in got["rows"]] == [False, True, False]
    for fmt in ("csv", "ndjson"):
        body = (await client.get(f"{url}?format={fmt}")).text
        assert "keep" not in body and body.count("x.mkv") == 2
    # One more file is gone from it: that was not decided about.
    await _add(maker, lib, "B/y.mkv", status="missing")
    got = await _report(client, "vanished_files", fresh=True)
    assert {r["folder"] for r in got["rows"]} == {"A", "B", "C"} and got["kept"] == 0
    # The same number, another file, and no copy of this one.
    async with maker() as s:
        await s.execute(text("DELETE FROM items WHERE rel_path = 'B/x.mkv'"))
        await s.execute(update(Item).where(Item.rel_path == "B/y.mkv").values(size=999))
        await s.commit()
    got = await _report(client, "vanished_files", fresh=True)
    assert {r["folder"] for r in got["rows"]} == {"A", "B", "C"}
    # Undo.
    assert (await client.put(f"{url}/kept", json={**mine, "kept": False})).status_code == 204
    async with maker() as s:
        assert (await s.scalars(select(KeptRow))).all() == []


async def test_every_row_that_can_be_kept_has_its_own_key(ctx):
    from filearr.reports import CANNED_REPORTS

    client, maker, lib = ctx
    r = await client.put("/api/v1/reports/library_health/kept", json={"key": "k", "mark": "m"})
    assert r.status_code == 422
    for n in (1, 2):
        for e in (1, 4):
            await _add(maker, lib, f"Show/Season {n}/Show S0{n}E0{e}.mkv")
    rows = (await _report(client, "missing_episodes"))["rows"]
    keep = CANNED_REPORTS["missing_episodes"].keep
    assert len({keep(r)[0] for r in rows}) == len(rows) == 2


async def test_all_copies_of_a_film_are_kept_together(ctx):
    client, maker, lib = ctx
    for n, (h, title) in enumerate(((1080, "Alien"), (2160, "The Alien"))):
        await _add(maker, lib, f"Alien (1979)/Alien {h}.mkv", size=1000 + n, title=title,
                   year=1979, quick_hash=str(n),
                   metadata_={"duration_seconds": 7000, "height": h, "width": h * 2})
    rows = (await _report(client, "film_copies"))["rows"]
    assert len(rows) == 2 and rows[0]["keep"] == rows[1]["keep"]
    keep = rows[0]["keep"]
    await client.put("/api/v1/reports/film_copies/kept",
                     json={"key": keep["key"], "mark": keep["mark"]})
    assert (await _report(client, "film_copies"))["rows"] == []
    # Within one library the numbers can differ; the decision holds, and is not made there.
    one = await _report(client, "film_copies", library_id=lib)
    assert one["rows"] == [] and one["kept"] == 2 and one["can_keep"] is False


async def test_a_failing_report_does_not_stop_the_nightly_task(ctx, monkeypatch):
    client, maker, lib = ctx
    monkeypatch.setattr(report_store, "SLOW_S", 0.0)
    await _add(maker, lib, "A/x.mkv", status="missing")
    for r in ("leftover_folders", "vanished_files"):
        await _report(client, r)
    real = report_store._compute

    async def _compute(session, report, params):
        if report.id == "leftover_folders":
            raise ValueError("no")
        return await real(session, report, params)

    monkeypatch.setattr(report_store, "_compute", _compute)
    async with maker() as s:
        before = await s.scalar(
            select(ReportRun.computed_at).where(ReportRun.report_id == "vanished_files"))
    with pytest.raises(RuntimeError, match="leftover_folders"):
        await report_store.refresh_stored()
    async with maker() as s:
        rows = dict((await s.execute(
            select(ReportRun.report_id, ReportRun.computed_at))).tuples().all())
    assert rows["vanished_files"] > before and "leftover_folders" in rows


# --- what came in lately -------------------------------------------------------- #
async def test_arrivals_by_day_and_folder(ctx, monkeypatch):
    client, maker, lib = ctx
    monkeypatch.setattr(get_settings(), "timezone", "America/Chicago")
    late = datetime(2026, 12, 25, 5, 30, tzinfo=UTC)  # still the 24th in Chicago
    for n in range(3):
        await _add(maker, lib, f"New/{n}.mkv", first_seen=late)
    parent = await _add(maker, lib, "New/3.mkv", first_seen=late + timedelta(hours=2))
    await _add(maker, lib, "New/3.nfo", first_seen=late, sidecar_of=parent)
    await _add(maker, lib, "gone.mkv", first_seen=late, status="missing")
    await _add(maker, lib, "top.mkv", first_seen=late + timedelta(hours=3))
    got = (await client.get("/api/v1/stats/arrivals")).json()
    assert [(g["day"], g["folder"], g["files"], g["bytes"]) for g in got["groups"]] == [
        ("2026-12-25", "", 1, 10), ("2026-12-25", "New", 1, 10), ("2026-12-24", "New", 3, 30),
    ]
    assert got["groups"][0]["filename"] == "top.mkv" and got["next_before"] is None


async def test_arrivals_pages_do_not_lose_a_file(ctx, monkeypatch):
    from filearr import arrivals

    _, maker, lib = ctx
    for n in range(7):
        await _add(maker, lib, f"{n % 2}/{n}.mkv")
    async with maker() as s:
        seen, before = 0, None
        while True:
            p = await arrivals.page(s, library_id=uuid.UUID(lib), before=before, files=3)
            seen += sum(g["files"] for g in p["groups"])
            if p["next_before"] is None:
                break
            before = uuid.UUID(p["next_before"])
    assert seen == 7


async def test_health_mentions_files_that_are_missing_for_long(ctx):
    from filearr import health

    _, maker, lib = ctx
    await _add(maker, lib, "new.mkv", status="missing", missing_since=NOW - timedelta(days=2))
    async with maker() as s:
        assert "missing" not in (await health.check_changes(s, NOW)).summary
        await _add(maker, lib, "old.mkv", status="missing")
        c = await health.check_changes(s, NOW)
    assert c.status == "ok" and "1 file has been missing for over 30 days" in c.summary


async def test_a_new_or_renamed_library_is_not_missing_from_stored_reports(ctx, monkeypatch):
    client, maker, lib = ctx
    monkeypatch.setattr(report_store, "SLOW_S", 0.0)
    await _report(client, "library_health")
    r = await client.patch(f"/api/v1/libraries/{lib}", json={"name": "Movies"})
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/libraries", json={"name": "Second", "root_path": "/tmp"})
    assert r.status_code == 201, r.text
    rows = (await _report(client, "library_health"))["rows"]
    assert {r["library"] for r in rows} == {"Movies", "Second"}


async def test_limited_callers_see_all_their_rows_in_both_places(ctx, monkeypatch):
    client, maker, lib = ctx
    await _add(maker, lib, "A/x.mkv", status="missing")
    keep = (await _report(client, "vanished_files"))["rows"][0]["keep"]
    await client.put("/api/v1/reports/vanished_files/kept",
                     json={"key": keep["key"], "mark": keep["mark"]})
    from filearr.security import PermissionContext

    monkeypatch.setattr(PermissionContext, "sql_clause",
                        lambda self, **kw: Item.rel_path.like("A/%"))
    assert len((await _report(client, "vanished_files"))["rows"]) == 1
    assert "x.mkv" in (await client.get("/api/v1/reports/vanished_files?format=csv")).text
