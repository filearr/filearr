"""Checking file contents: the library switch, the nightly reading, Health and alerts."""

from __future__ import annotations

from sqlalchemy import update

from filearr.models import Agent, Library
from tests.test_libraries_contract_p7 import LIBS, wired  # noqa: F401


# ------------------------------------------------------------------ the switch
async def test_library_verify_files_roundtrip(wired):  # noqa: F811
    c = wired["client"]
    lib = (await c.post(LIBS, json={"name": "Photos", "root_path": "/p"})).json()
    assert lib["verify_files"] is False
    r = await c.patch(f"{LIBS}/{lib['id']}", json={"verify_files": True})
    assert r.status_code == 200, r.text
    listed = {x["id"]: x for x in (await c.get(LIBS)).json()}
    assert listed[lib["id"]]["verify_files"] is True
    made = await c.post(LIBS, json={"name": "Docs", "root_path": "/d", "verify_files": True})
    assert made.json()["verify_files"] is True


async def test_agent_library_refuses_verify_files(wired):  # noqa: F811
    c = wired["client"]
    lib = (await c.post(LIBS, json={"name": "Remote", "root_path": "/r"})).json()
    async with wired["maker"]() as s:
        agent = Agent(name="nas-vf", hostname="nas-vf", platform="linux")
        s.add(agent)
        await s.flush()
        await s.execute(
            update(Library).where(Library.id == lib["id"]).values(source_agent_id=agent.id)
        )
        await s.commit()
    r = await c.patch(f"{LIBS}/{lib['id']}", json={"verify_files": True})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "Agent libraries are checked by their agent."
    assert (await c.patch(f"{LIBS}/{lib['id']}", json={"verify_files": False})).status_code == 200


# ------------------------------------------------------------------ the reading
import os  # noqa: E402
import time  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

import psycopg  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: E402

from filearr import file_check as fc  # noqa: E402
from filearr.models import DamagedFile, FileCheck, Item  # noqa: E402
from filearr.tasks.extract import full_hash, full_hashes_migration  # noqa: E402
from tests.test_move_detection import _mk_library, _run_scan, _write, session  # noqa: E402,F401


@pytest.fixture
def central(session, monkeypatch):  # noqa: F811
    """file_check and the search queue open their own sessions: point them here."""
    from filearr import db
    from filearr.tasks import index_sync

    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", maker)
    queued: list[str] = []

    async def _queue(item_ids):
        queued.extend(item_ids)

    monkeypatch.setattr(index_sync, "queue_for_search", _queue)
    session.queued = queued
    return session


async def _lib(s, root, name, files: dict[str, bytes], *, on=True):
    for rel, body in files.items():
        _write(root / rel, body)
    lib = await _mk_library(s, root, name)
    lib.verify_files = on
    await s.commit()
    await _run_scan(s, lib)
    return lib


async def _items(s, lib) -> dict[str, Item]:
    rows = await s.execute(
        select(Item).where(Item.library_id == lib.id).execution_options(populate_existing=True)
    )
    return {i.rel_path: i for i in rows.scalars()}


async def _checked(s, lib) -> dict[str, datetime]:
    rows = await s.execute(
        select(Item.rel_path, FileCheck.checked_at)
        .join(FileCheck, FileCheck.item_id == Item.id)
        .where(Item.library_id == lib.id)
    )
    return dict(rows.all())


async def _open_reports(s, lib) -> list[DamagedFile]:
    rows = await s.execute(
        select(DamagedFile)
        .where(DamagedFile.library_id == lib.id, DamagedFile.checked_at.is_(None))
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars())


def _rewrite_keeping_date(path, body: bytes) -> None:
    st = os.stat(path)
    path.write_bytes(body)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


async def _run(**kw):
    return await fc.run(**{"hours": 1.0, "rate_mbps": 0.0, **kw})


async def test_first_read_stores_baseline(central, tmp_path):
    lib = await _lib(central, tmp_path / "l", "vf-base", {"a.jpg": b"a" * 5000})
    out = await _run()
    assert (out.checked, out.baseline, out.damaged) == (1, 1, 0)
    item = (await _items(central, lib))["a.jpg"]
    assert item.content_hash == full_hash(item.path)
    assert "a.jpg" in await _checked(central, lib)
    assert item.last_verified_at is None  # that one is for agent files
    assert central.queued == [str(item.id)]  # content_hash is in the search document


async def test_same_contents_stamps(central, tmp_path):
    lib = await _lib(central, tmp_path / "l", "vf-same", {"a.jpg": b"a" * 5000})
    await _run()
    first = (await _checked(central, lib))["a.jpg"]
    out = await _run()
    assert (out.matched, out.damaged) == (1, 0)
    assert (await _checked(central, lib))["a.jpg"] > first


async def test_changed_contents_reported_hash_kept(central, tmp_path):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-bad", {"a.jpg": b"a" * 5000})
    await _run()
    stored = (await _items(central, lib))["a.jpg"].content_hash
    _rewrite_keeping_date(root / "a.jpg", b"b" * 5000)
    out = await _run()
    assert out.damaged == 1
    assert (await _items(central, lib))["a.jpg"].content_hash == stored
    [report] = await _open_reports(central, lib)
    assert (report.rel_path, report.stored_hash) == ("a.jpg", stored)
    assert report.found_hash == full_hash(str(root / "a.jpg"))
    assert (await _run()).still_damaged == 1  # still changed: still one report
    assert len(await _open_reports(central, lib)) == 1


async def test_legacy_64bit_checksum_upgraded(central, tmp_path):
    lib = await _lib(central, tmp_path / "l", "vf-old", {"a.jpg": b"a" * 300_000})
    item = (await _items(central, lib))["a.jpg"]
    h128, h64 = full_hashes_migration(item.path)
    item.content_hash = h64
    await central.commit()
    out = await _run()
    assert (out.matched, out.damaged) == (1, 0)
    assert (await _items(central, lib))["a.jpg"].content_hash == h128


async def test_size_or_date_changed_is_skipped(central, tmp_path):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-date", {"a.jpg": b"a" * 5000, "b.jpg": b"b" * 5000})
    (root / "a.jpg").write_bytes(b"a" * 6000)
    os.utime(root / "b.jpg", (time.time() + 100, time.time() + 100))
    out = await _run()
    assert (out.skipped, out.checked) == (2, 0)
    assert await _checked(central, lib) == {}


async def test_unreadable_is_skipped(central, tmp_path):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-gone", {"a.jpg": b"a" * 5000})
    (root / "a.jpg").unlink()
    out = await _run()
    assert (out.skipped, out.damaged) == (1, 0)
    assert await _checked(central, lib) == {}


async def test_deadline_stops_mid_file(central, tmp_path, monkeypatch):
    # The disk turns out slower than planned with: the read stops at the deadline.
    monkeypatch.setattr(fc.Outcome, "speed", lambda self, rate: 1e12)
    lib = await _lib(central, tmp_path / "l", "vf-slow", {"big.bin": os.urandom(5 << 20)})
    started = time.monotonic()
    out = await _run(hours=0.3 / 3600, rate_mbps=1.0)
    assert out.stopped is True and out.checked == 0
    assert time.monotonic() - started < 2
    assert await _checked(central, lib) == {}


async def test_hash_rewritten_meanwhile_is_not_damage(central, tmp_path, monkeypatch, pg_uri):
    lib = await _lib(central, tmp_path / "l", "vf-race", {"a.jpg": b"a" * 5000})
    item = (await _items(central, lib))["a.jpg"]
    item.content_hash = "0" * 32
    await central.commit()
    real = fc.read_checksum

    def rewritten(path, **kw):
        with psycopg.connect(pg_uri, autocommit=True) as conn:
            conn.execute("UPDATE items SET content_hash = %s WHERE id = %s", ("1" * 32, item.id))
        return real(path, **kw)

    monkeypatch.setattr(fc, "read_checksum", rewritten)
    out = await _run()
    assert (out.damaged, out.skipped) == (0, 1)
    assert await _open_reports(central, lib) == []
    assert (await _items(central, lib))["a.jpg"].content_hash == "1" * 32


async def test_only_switched_on_central_libraries(central, tmp_path):
    await _lib(central, tmp_path / "on", "vf-on", {"a.jpg": b"a" * 100})
    off = await _lib(central, tmp_path / "off", "vf-off", {"b.jpg": b"b" * 100}, on=False)
    out = await _run()
    assert out.checked == 1
    assert await _checked(central, off) == {}


async def test_nothing_switched_on_does_nothing(central, tmp_path):
    await _lib(central, tmp_path / "off", "vf-none", {"b.jpg": b"b" * 100}, on=False)
    out = await _run()
    assert (out.checked, out.libraries) == (0, 0)


async def test_never_checked_first(central, tmp_path):
    lib = await _lib(
        central, tmp_path / "l", "vf-order", {f"{n}.jpg": n.encode() * 100 for n in "abc"}
    )
    await _run()
    _write(tmp_path / "l" / "new.jpg", b"n" * 100)
    await _run_scan(central, lib)
    seen: list[str] = []
    real = fc.read_checksum

    def spy(path, **kw):
        seen.append(os.path.basename(path))
        return real(path, **kw)

    fc.read_checksum, saved = spy, fc.read_checksum
    try:
        await _run()
    finally:
        fc.read_checksum = saved
    assert seen[0] == "new.jpg" and sorted(seen) == ["a.jpg", "b.jpg", "c.jpg", "new.jpg"]


async def test_match_closes_open_report(central, tmp_path):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-restore", {"a.jpg": b"a" * 5000})
    await _run()
    _rewrite_keeping_date(root / "a.jpg", b"b" * 5000)
    await _run()
    _rewrite_keeping_date(root / "a.jpg", b"a" * 5000)  # a good copy restored
    out = await _run()
    assert out.matched == 1
    assert await _open_reports(central, lib) == []


async def test_many_batches(central, tmp_path, monkeypatch):
    monkeypatch.setattr(fc, "BATCH", 2)
    files = {f"{i}.jpg": bytes([i]) * 50 for i in range(5)}
    lib = await _lib(central, tmp_path / "l", "vf-batch", files)
    assert (await _run()).baseline == 5
    out = await _run()
    assert (out.matched, out.never_checked, out.total) == (5, 0, 5)
    assert len(await _checked(central, lib)) == 5


# ------------------------------------------------------------------ the job and the alert
from filearr import worker  # noqa: E402
from filearr.alerts import ops  # noqa: E402
from filearr.models import AlertEvent, AlertRule  # noqa: E402


async def test_job_skips_in_maintenance_mode(central, tmp_path, monkeypatch):
    from filearr import maintmode

    async def _on():
        return True

    monkeypatch.setattr(maintmode, "is_active_standalone", _on)
    await _lib(central, tmp_path / "l", "vf-maint", {"a.jpg": b"a" * 10})
    out = await worker.verify_files(0)
    assert out["status"] == "skipped" and out["reason"] == "maintenance_mode"


async def _damage_once(central, root, name):
    lib = await _lib(central, root, name, {"a.jpg": b"a" * 100, "b.jpg": b"b" * 100})
    await worker.verify_files_now()
    _rewrite_keeping_date(root / "a.jpg", b"x" * 100)
    _rewrite_keeping_date(root / "b.jpg", b"y" * 100)
    return lib


async def _events(s, library: str):
    rows = await s.execute(
        select(AlertEvent).where(AlertEvent.event_type == ops.FILE_DAMAGE_EVENT)
    )
    return [e for e in rows.scalars() if library in e.payload["libraries"]]


async def test_damage_emits_one_alert_per_run(central, tmp_path, monkeypatch):
    monkeypatch.setattr(worker.get_settings(), "verify_rate_mbps", 0.0)
    await ops.seed_system_alert_rules(async_sessionmaker(central.bind, expire_on_commit=False))
    await _damage_once(central, tmp_path / "off", "vf-alert-off")
    out = await worker.verify_files_now()
    assert out["damaged"] == 2 and await _events(central, "vf-alert-off") == []  # rule still off

    await central.execute(
        update(AlertRule).where(AlertRule.name == ops.FILE_DAMAGE_RULE_NAME).values(enabled=True)
    )
    await central.commit()
    await _damage_once(central, tmp_path / "on", "vf-alert-on")
    out = await worker.verify_files_now()
    [event] = await _events(central, "vf-alert-on")
    assert event.payload["count"] == 2 and event.payload["libraries"] == ["vf-alert-on"]
    assert "2 files in vf-alert-on changed without a new date" in event.payload["message"]


# ------------------------------------------------------------------ Health
import httpx  # noqa: E402

from filearr import health  # noqa: E402
from filearr.config import get_settings  # noqa: E402
from filearr.db import get_session  # noqa: E402
from filearr.main import create_app  # noqa: E402


@pytest.fixture
async def api(central, monkeypatch):
    maker = async_sessionmaker(central.bind, expire_on_commit=False)
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    app = create_app()

    async def _session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        yield c


async def test_health_lists_damage_per_library(central, tmp_path):
    lib = await _damage_once(central, tmp_path / "l", "vf-health")
    await worker.verify_files_now()
    check = await health.check_damage(central, datetime.now(UTC))
    [finding] = check.findings
    assert finding.status == "problem"
    assert finding.text == "2 files in vf-health changed without a new date"
    assert "a.jpg" in finding.detail and "b.jpg" in finding.detail
    assert finding.checked_url == f"/system/damaged-files/{lib.id}/checked?first=false"
    assert check.as_dict()["findings"][0]["checked_url"] == finding.checked_url


async def test_mark_checked_accepts_new_contents(central, tmp_path, api, monkeypatch):
    root = tmp_path / "l"
    lib = await _damage_once(central, root, "vf-accept")
    await worker.verify_files_now()
    queued: list[str] = []

    async def _defer(ids):
        queued.extend(ids)

    monkeypatch.setattr(worker, "defer_index_sync", _defer)
    r = await api.post(f"/api/v1/system/damaged-files/{lib.id}/checked")
    assert r.status_code == 204, r.text
    # content_hash is in the search document
    assert sorted(queued) == sorted(str(i.id) for i in (await _items(central, lib)).values())
    assert await _open_reports(central, lib) == []
    assert (await _items(central, lib))["a.jpg"].content_hash == full_hash(str(root / "a.jpg"))
    out = await worker.verify_files_now()
    assert (out["matched"], out["damaged"], out["still_damaged"]) == (2, 0, 0)
    assert (await health.check_damage(central, datetime.now(UTC))).findings == []


async def test_switched_off_library_hidden(central, tmp_path):
    lib = await _damage_once(central, tmp_path / "l", "vf-hidden")
    await worker.verify_files_now()
    lib.verify_files = False
    await central.commit()
    check = await health.check_damage(central, datetime.now(UTC))
    assert check.findings == [] and check.summary == "No library is checked."


async def test_mark_checked_requires_admin(central, tmp_path, api, monkeypatch):
    lib = await _lib(central, tmp_path / "l", "vf-auth", {"a.jpg": b"a"})
    monkeypatch.setattr(get_settings(), "auth_enabled", True)
    r = await api.post(f"/api/v1/system/damaged-files/{lib.id}/checked")
    assert r.status_code in (401, 403)


# ------------------------------------------------------------------ review fixes
async def test_rewritten_checksum_keeps_report(central, tmp_path):
    """Another job (extract, light re-hash) stores the damaged bytes' checksum: the
    report stays, and the next check does not take it for a restore."""
    root = tmp_path / "l"
    lib = await _damage_once(central, root, "vf-rehash")
    await worker.verify_files_now()
    for item in (await _items(central, lib)).values():
        item.content_hash = full_hash(item.path)  # what extract would write
    await central.commit()
    assert len((await health.check_damage(central, datetime.now(UTC))).findings) == 1
    out = await worker.verify_files_now()
    assert out["still_damaged"] == 2 and out["matched"] == 0
    assert len(await _open_reports(central, lib)) == 2


async def test_edit_then_damage_reports_again(central, tmp_path):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-edit", {"a.jpg": b"a" * 100})
    await _run()
    _rewrite_keeping_date(root / "a.jpg", b"b" * 100)
    await _run()  # reported
    (root / "a.jpg").write_bytes(b"c" * 120)  # a real edit: new size and date
    await _run_scan(central, lib)
    item = (await _items(central, lib))["a.jpg"]
    item.content_hash = full_hash(item.path)  # re-read after the scan
    await central.commit()
    assert (await health.check_damage(central, datetime.now(UTC))).findings == []
    _rewrite_keeping_date(root / "a.jpg", b"d" * 120)
    out = await _run()
    assert out.damaged == 1
    [report] = await _open_reports(central, lib)
    assert report.stored_hash == item.content_hash


async def test_alert_after_an_interrupted_run(central, tmp_path, monkeypatch):
    await ops.seed_system_alert_rules(async_sessionmaker(central.bind, expire_on_commit=False))
    await central.execute(
        update(AlertRule).where(AlertRule.name == ops.FILE_DAMAGE_RULE_NAME).values(enabled=True)
    )
    await central.commit()
    await _damage_once(central, tmp_path / "l", "vf-cut")
    await fc.run(hours=1.0, rate_mbps=0.0)  # finds them, then "the worker restarts"
    assert await _events(central, "vf-cut") == []
    await worker.verify_files_now()
    [event] = await _events(central, "vf-cut")
    assert event.payload["count"] == 2
    await worker.verify_files_now()
    assert len(await _events(central, "vf-cut")) == 1


async def test_no_lock_held_while_reading(central, tmp_path, monkeypatch, pg_uri):
    lib = await _lib(central, tmp_path / "l", "vf-locks", {"a.jpg": b"a" * 10, "b.jpg": b"b" * 10})
    ids = {r: i.id for r, i in (await _items(central, lib)).items()}
    real = fc.read_checksum
    blocked: list[str] = []

    def probe(path, **kw):
        with psycopg.connect(pg_uri, autocommit=True) as conn:
            conn.execute("SET lock_timeout = '200ms'")
            for rel, item_id in ids.items():
                try:
                    conn.execute("UPDATE items SET tags = tags WHERE id = %s", (item_id,))
                except psycopg.errors.LockNotAvailable:
                    blocked.append(rel)
        return real(path, **kw)

    monkeypatch.setattr(fc, "read_checksum", probe)
    assert (await _run()).baseline == 2
    assert blocked == []


async def test_too_big_for_the_window_is_passed_over(central, tmp_path, caplog):
    lib = await _lib(
        central, tmp_path / "l", "vf-huge",
        {"0-huge.bin": os.urandom(8 << 20), "1.jpg": b"a" * 100, "2.jpg": b"b" * 100},
    )
    out = await _run(hours=2.0 / 3600, rate_mbps=1.0)
    assert (out.too_big, out.baseline, out.stopped) == (1, 2, False)
    assert out.too_big_examples == ["vf-huge/0-huge.bin"]
    assert "1 file too large to read in one night: vf-huge/0-huge.bin" in caplog.text
    assert "0-huge.bin" not in await _checked(central, lib)


async def test_run_ends_with_its_window(central, tmp_path, monkeypatch, caplog):
    """Live 2026-12-21: the read that ended past the window was followed by a look at
    every other file, a million of them, each logged as too large."""
    await _lib(central, tmp_path / "l", "vf-end", {f"{i}.jpg": b"x" * 100 for i in range(5)})
    real_read, real_stat, looked = fc.read_checksum, fc.os.stat, []

    def slow(path, *, deadline, **kw):
        got = real_read(path, deadline=deadline, **kw)
        time.sleep(max(0.0, deadline - time.monotonic()) + 0.01)
        return got

    def stat(path, *a, **kw):
        looked.append(str(path))
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(fc, "read_checksum", slow)
    monkeypatch.setattr(fc.os, "stat", stat)
    out = await _run(hours=1.0 / 3600)

    assert (out.checked, out.stopped, out.too_big, out.postponed) == (1, True, 0, 0)
    assert {p.rsplit("/", 1)[-1] for p in looked if p.endswith(".jpg")} == {"0.jpg"}
    assert "too large" not in caplog.text


async def test_file_that_fits_another_night_is_not_called_too_large(
    central, tmp_path, monkeypatch, caplog
):
    """Late in the window a file may not fit any more; tomorrow it does."""
    await _lib(central, tmp_path / "l", "vf-late", {"a.jpg": b"x" * 10, "b.jpg": b"x" * 1_600_000})
    real = fc.read_checksum

    def slow(path, **kw):
        time.sleep(1.0)  # of a window of 2 s, at 1 MB/s
        return real(path, **kw)

    monkeypatch.setattr(fc, "read_checksum", slow)
    out = await _run(hours=2.0 / 3600, rate_mbps=1.0)

    assert (out.checked, out.postponed, out.too_big) == (1, 1, 0)
    assert "too large" not in caplog.text


async def test_changed_during_read_is_skipped(central, tmp_path, monkeypatch):
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-saving", {"a.txt": b"draft" * 20})
    await _run()
    real = fc.read_checksum

    def saved_meanwhile(path, **kw):
        real(path, **kw)
        with open(path, "wb") as f:
            f.write(b"final" * 20)  # same size, new date
        return ("f" * 32, None)

    monkeypatch.setattr(fc, "read_checksum", saved_meanwhile)
    out = await _run()
    assert (out.skipped, out.damaged) == (1, 0)
    assert await _open_reports(central, lib) == []


def test_one_run_at_a_time():
    from filearr import maintenance

    assert worker.verify_files.lock == "verify-files"
    assert maintenance._deferrer(maintenance.MAINT_TASKS["verify_files"]).job.lock == "verify-files"


async def test_a_matching_file_leaves_its_item_row_alone(central, tmp_path):
    """Writing items for every file read would touch each of its indexes, every round."""
    lib = await _lib(central, tmp_path / "l", "vf-quiet", {"a.jpg": b"a" * 100})
    await _run()
    version = select(text("xmin::text")).select_from(Item).where(Item.library_id == lib.id)
    before = (await central.execute(version)).scalar_one()
    assert (await _run()).matched == 1
    assert (await central.execute(version)).scalar_one() == before


async def test_libraries_take_turns(central, tmp_path, monkeypatch):
    monkeypatch.setattr(fc, "BATCH", 1)
    for name in ("vf-turn-a", "vf-turn-b"):
        await _lib(central, tmp_path / name, name, {f"{i}.jpg": bytes([i]) * 9 for i in range(3)})
    seen: list[str] = []
    real = fc.read_checksum

    def spy(path, **kw):
        seen.append(os.path.basename(os.path.dirname(path)))
        return real(path, **kw)

    monkeypatch.setattr(fc, "read_checksum", spy)
    await _run()
    assert len(seen) == 6 and seen[0] != seen[1] and seen[2] != seen[3]
    seen.clear()
    assert (await _run()).matched == 6


# ------------------------------------------------------------------ first check, coverage
async def _stale_checksum(s, root, name) -> object:
    """A file never read by a check, whose stored checksum is of other contents."""
    lib = await _lib(s, root, name, {"old.jpg": b"o" * 100})
    (await _items(s, lib))["old.jpg"].content_hash = "0" * 32
    await s.commit()
    return lib


async def test_mismatch_at_the_first_check_is_only_a_warning(central, tmp_path):
    lib = await _stale_checksum(central, tmp_path / "l", "vf-first")
    assert (await _run()).damaged == 1
    [report] = await _open_reports(central, lib)
    assert report.first_check is True
    [finding] = (await health.check_damage(central, datetime.now(UTC))).findings
    assert finding.status == "warn"
    assert finding.text == "1 file in vf-first did not match at its first check"
    assert "old.jpg" in finding.detail
    # Read again and still different: nothing new is known about it.
    assert (await _run()).still_damaged == 1
    assert [r.first_check for r in await _open_reports(central, lib)] == [True]


async def test_mismatch_after_a_good_check_is_a_problem(central, tmp_path):
    lib = await _damage_once(central, tmp_path / "l", "vf-later")
    await worker.verify_files_now()
    assert {r.first_check for r in await _open_reports(central, lib)} == {False}


async def test_mark_checked_accepts_only_the_kind_it_was_shown_for(
    central, tmp_path, api, monkeypatch
):
    async def _defer(ids):
        pass

    monkeypatch.setattr(worker, "defer_index_sync", _defer)
    root = tmp_path / "l"
    lib = await _lib(central, root, "vf-kinds", {"a.jpg": b"a" * 100})
    await _run()
    _rewrite_keeping_date(root / "a.jpg", b"x" * 100)
    _write(root / "old.jpg", b"o" * 100)
    await _run_scan(central, lib)
    (await _items(central, lib))["old.jpg"].content_hash = "0" * 32
    await central.commit()
    assert (await _run()).damaged == 2

    findings = (await health.check_damage(central, datetime.now(UTC))).findings
    by_status = {f.status: f for f in findings}
    assert "a.jpg" in by_status["problem"].detail and "old.jpg" not in by_status["problem"].detail
    r = await api.post(f"/api/v1{by_status['warn'].checked_url}")
    assert r.status_code == 204, r.text
    assert [r.rel_path for r in await _open_reports(central, lib)] == ["a.jpg"]
    assert (await _items(central, lib))["old.jpg"].content_hash == full_hash(str(root / "old.jpg"))


def test_alert_names_both_kinds():
    message = ops.file_damage_alert({"photos": 2}, {"documents": 1})
    assert message == (
        "2 files in photos changed without a new date. "
        "1 file in documents did not match at its first check. The Health page lists them."
    )
    assert ops.file_damage_alert({}, {"documents": 3}) == (
        "3 files in documents did not match at their first check. The Health page lists them."
    )


async def test_coverage_of_the_last_run_is_shown(central, tmp_path, monkeypatch, caplog):
    from filearr import app_settings

    app_settings.reset_for_tests()
    await _lib(central, tmp_path / "l", "vf-cover", {"a.jpg": b"a" * 2000, "b.jpg": b"b" * 3000})
    out = fc.Outcome(
        libraries=1, checked=1200, bytes=5 * 1024**3, total=5000, never_checked=3800, stopped=True
    )

    async def _fake(**kw):
        return out

    monkeypatch.setattr(fc, "run", _fake)
    with caplog.at_level("INFO", logger="filearr.file_check"):
        await worker.verify_files_now()
    expected = (
        "The last run read 1,200 files (5 GiB). "
        "3,800 of 5,000 files still wait for their first check."
    )
    assert expected in caplog.text
    summary = (await health.check_damage(central, datetime.now(UTC))).summary
    assert summary.endswith(expected)

    out.never_checked = 0
    await worker.verify_files_now()
    summary = (await health.check_damage(central, datetime.now(UTC))).summary
    assert summary.endswith("All 5,000 files were checked at least once.")


async def test_mark_checked_after_a_repeat_check_accepts_what_that_one_read(
    central, tmp_path, api, monkeypatch
):
    async def _defer(ids):
        pass

    monkeypatch.setattr(worker, "defer_index_sync", _defer)
    root = tmp_path / "l"
    lib = await _stale_checksum(central, root, "vf-restored")
    await _run()
    _rewrite_keeping_date(root / "old.jpg", b"g" * 100)  # a good copy put back
    assert (await _run()).still_damaged == 1
    await api.post(f"/api/v1/system/damaged-files/{lib.id}/checked?first=true")
    assert (await _items(central, lib))["old.jpg"].content_hash == full_hash(str(root / "old.jpg"))
