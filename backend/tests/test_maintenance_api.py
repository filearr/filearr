"""Jobs-page maintenance registry: status API, schedule overrides, run-now,
and the override-aware worker tick (JOBS-M1).

Real-Postgres module DB (create_all — migration coverage rides
test_migration's round trip). Procrastinate schema is absent here, so the
status projection's last_run gracefully reads null and run-now is exercised
through a stubbed deferrer; the tick's due-evaluation runs for real against
``maintenance_schedules`` rows with a recording fake defer.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from filearr import maintenance
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import Base, MaintenanceSchedule


@pytest.fixture
async def db(module_db, monkeypatch):
    uri = module_db.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_async_engine(uri)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        from sqlalchemy import text as sqltext

        await conn.execute(sqltext("DELETE FROM maintenance_schedules"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    import filearr.db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    yield maker
    await engine.dispose()


@pytest.fixture
async def client(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    app = create_app()

    async def _test_session():
        async with db() as s:
            yield s

    app.dependency_overrides[get_session] = _test_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


#: BK-T3 widened "editable implies scheduled": an editable task may have NO
#: default cron (opt-in), and the tick skips any task whose EFFECTIVE cron is
#: still None. `backup_now` left this set in review-3 (nightly by default).
#: Anything added here must justify itself.
_EDITABLE_WITHOUT_DEFAULT_CRON = {"backfill_content_hashes"}


async def test_registry_is_coherent():
    """Every task documents itself; tick-scheduled tasks are exactly the
    editable subset; keys/task names never collide."""
    specs = list(maintenance.MAINT_TASKS.values())
    assert len(specs) >= 20
    assert len({s.task_name for s in specs}) == len(specs)
    for s in specs:
        assert s.title and len(s.description) > 30, s.key
        if s.editable and s.key not in _EDITABLE_WITHOUT_DEFAULT_CRON:
            assert s.default_cron, s.key  # editable implies scheduled
    # The tick considers every editable task; the ones with no effective cron
    # are skipped inside it rather than filtered out here, so an operator's
    # override on an opt-in task actually fires.
    assert set(maintenance.TICK_SCHEDULED) == {s for s in specs if s.editable}
    # the tick itself is registered, fixed, and not runnable
    tick = maintenance.MAINT_TASKS["maintenance_tick"]
    assert not tick.editable and not tick.runnable


async def test_status_overrides_and_validation(client):
    r = await client.get("/api/v1/system/maintenance")
    assert r.status_code == 200
    tasks = {t["key"]: t for t in r.json()["tasks"]}
    assert set(tasks) == set(maintenance.MAINT_TASKS)

    prb = tasks["purge_recycle_bin"]
    assert prb["cron"] == "0 4 * * *" and not prb["overridden"] and prb["editable"]
    assert prb["next_run_at"] is not None and prb["last_run"] is None
    assert len(prb["description"]) > 30
    # on-demand: no schedule, no next run
    ri = tasks["rebuild_index"]
    assert ri["cron"] is None and ri["next_run_at"] is None and ri["runnable"]
    # fixed infrastructure tick: visible, not editable, not runnable
    ss = tasks["schedule_scans"]
    assert not ss["editable"] and not ss["runnable"] and ss["cron"] == "* * * * *"

    # override an editable schedule
    r = await client.patch(
        "/api/v1/system/maintenance/purge_recycle_bin", json={"cron": "30 2 * * *"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["cron"] == "30 2 * * *" and body["overridden"]
    assert body["next_run_at"].endswith("02:30:00+00:00") or "02:30" in body["next_run_at"]

    # disable / re-enable
    r = await client.patch(
        "/api/v1/system/maintenance/purge_recycle_bin", json={"enabled": False}
    )
    assert r.status_code == 200
    assert r.json()["enabled"] is False and r.json()["next_run_at"] is None
    r = await client.patch(
        "/api/v1/system/maintenance/purge_recycle_bin", json={"enabled": True}
    )
    assert r.json()["enabled"] is True

    # reset to default (cron explicitly null)
    r = await client.patch(
        "/api/v1/system/maintenance/purge_recycle_bin", json={"cron": None}
    )
    assert r.status_code == 200
    assert r.json()["cron"] == "0 4 * * *" and not r.json()["overridden"]

    # guardrails
    r = await client.patch(
        "/api/v1/system/maintenance/purge_recycle_bin", json={"cron": "not a cron"}
    )
    assert r.status_code == 422
    r = await client.patch("/api/v1/system/maintenance/nope", json={"cron": "0 4 * * *"})
    assert r.status_code == 404
    r = await client.patch(
        "/api/v1/system/maintenance/schedule_scans", json={"cron": "0 4 * * *"}
    )
    assert r.status_code == 409


async def test_run_now_endpoint(client, monkeypatch):
    calls: list[str] = []

    async def fake_run_now(key: str):
        calls.append(key)
        return 4242

    monkeypatch.setattr(maintenance, "run_now", fake_run_now)
    r = await client.post("/api/v1/system/maintenance/gc_thumbnails/run")
    assert r.status_code == 202 and r.json() == {"job_id": 4242}
    assert calls == ["gc_thumbnails"]

    r = await client.post("/api/v1/system/maintenance/nope/run")
    assert r.status_code == 404
    # minutely infrastructure ticks are not triggerable
    r = await client.post("/api/v1/system/maintenance/pump_alerts/run")
    assert r.status_code == 409

    async def already(key: str):
        raise maintenance.AlreadyQueued("lock held")

    monkeypatch.setattr(maintenance, "run_now", already)
    r = await client.post("/api/v1/system/maintenance/gc_thumbnails/run")
    assert r.status_code == 409


async def test_tick_fires_due_tasks_once(db):
    deferred: list[tuple[str, datetime]] = []

    async def fake_defer(spec, occ):
        deferred.append((spec.key, occ))

    # Override one task ONTO the 04:00 slot and disable another that would
    # natively fire there, then tick at exactly 04:00 UTC.
    async with db() as s:
        s.add(MaintenanceSchedule(task_key="purge_item_versions", cron="0 4 * * *"))
        s.add(MaintenanceSchedule(task_key="purge_recycle_bin", enabled=False))
        await s.commit()

    tick = datetime(2026, 7, 29, 4, 0, tzinfo=UTC)
    fired = await maintenance.run_maintenance_tick(tick, defer=fake_defer)

    keys = {k for k, _ in deferred}
    assert fired == [k for k, _ in deferred]
    assert "purge_item_versions" in keys        # override moved it here
    assert "purge_recycle_bin" not in keys      # disabled
    assert "nightly_reconcile" not in keys      # default 04:30 — not due
    # every occurrence stamped = consumed: the same tick never re-fires
    deferred.clear()
    assert await maintenance.run_maintenance_tick(tick, defer=fake_defer) == []

    # a later minute fires the hourly tasks again but not the dailies
    tick2 = datetime(2026, 7, 29, 4, 7, tzinfo=UTC)
    fired2 = await maintenance.run_maintenance_tick(tick2, defer=fake_defer)
    assert fired2 == ["reconcile_meili"]

    async with db() as s:
        rows = {
            r.task_key: r
            for r in (await s.execute(select(MaintenanceSchedule))).scalars()
        }
    assert rows["purge_item_versions"].last_cron_fired_at == tick
    assert rows["reconcile_meili"].last_cron_fired_at == tick2


async def test_pre_migration_window_is_graceful(db):
    """Deploy-window race (live 2026-07-29): the new worker's minutely tick ran
    before alembic created ``maintenance_schedules`` and hard-failed into the
    failed-jobs surface. Both the tick and the status projection must degrade
    to a no-op / defaults-only view while the table is absent."""
    from sqlalchemy import text as sqltext

    async with db() as s:
        await s.execute(sqltext("DROP TABLE maintenance_schedules"))
        await s.commit()

    async def boom(spec, occ):  # must never be reached
        raise AssertionError("deferred despite missing table")

    tick = datetime(2026, 7, 29, 4, 0, tzinfo=UTC)
    assert await maintenance.run_maintenance_tick(tick, defer=boom) == []

    async with db() as s:
        rows = await maintenance.maintenance_status(s)
    assert {r["key"] for r in rows} == set(maintenance.MAINT_TASKS)
    assert all(not r["overridden"] for r in rows)


async def test_last_run_duration_from_events(db):
    """Last-run rows carry the wall time of the latest attempt, derived from
    procrastinate's event log (started -> succeeded/failed/aborted). A retry
    whose newest 'started' postdates every finish event is still running, so
    it reports no duration. Minimal stand-in tables — the real schema is
    procrastinate-owned and absent from test DBs."""
    from sqlalchemy import text as sqltext

    t0 = datetime(2026, 8, 7, 12, 0, 0, tzinfo=UTC)
    async with db() as s:
        await s.execute(
            sqltext(
                "CREATE TABLE procrastinate_jobs "
                "(id bigint PRIMARY KEY, task_name text, status text)"
            )
        )
        await s.execute(
            sqltext(
                "CREATE TABLE procrastinate_events "
                "(id bigserial PRIMARY KEY, job_id bigint, type text, "
                "at timestamptz)"
            )
        )
        await s.execute(
            sqltext(
                "INSERT INTO procrastinate_jobs VALUES "
                "(1, 'taskA', 'succeeded'), (2, 'taskA', 'succeeded'), "
                "(3, 'taskB', 'doing')"
            )
        )
        await s.execute(
            sqltext(
                "INSERT INTO procrastinate_events (job_id, type, at) VALUES "
                # taskA older run: must be ignored (only the latest job counts)
                "(1, 'started', :t0), (1, 'succeeded', :t0_1h), "
                # taskA latest run: 95 s wall time
                "(2, 'started', :t1), (2, 'succeeded', :t1_95s), "
                # taskB: failed attempt then a retry that is still running
                "(3, 'started', :t2), (3, 'failed', :t2_10s), "
                "(3, 'started', :t2_60s)"
            ),
            {
                "t0": t0,
                "t0_1h": t0.replace(hour=13),
                "t1": t0.replace(hour=14),
                "t1_95s": t0.replace(hour=14, minute=1, second=35),
                "t2": t0.replace(hour=15),
                "t2_10s": t0.replace(hour=15, second=10),
                "t2_60s": t0.replace(hour=15, minute=1),
            },
        )
        await s.commit()

        out = await maintenance._last_runs(s, ["taskA", "taskB", "taskC"])

        await s.execute(sqltext("DROP TABLE procrastinate_events"))
        await s.execute(sqltext("DROP TABLE procrastinate_jobs"))
        await s.commit()

    assert out["taskA"]["duration_seconds"] == 95.0
    assert out["taskA"]["started_at"] == t0.replace(hour=14).isoformat()
    assert out["taskB"]["duration_seconds"] is None  # retry still running
    assert out["taskB"]["status"] == "doing"
    assert "taskC" not in out  # never ran


# --------------------------------------------------------------------------- #
# Time zone: "01:00" of a nightly task means 01:00 where the server lives      #
# --------------------------------------------------------------------------- #
@pytest.fixture
def chicago(monkeypatch):
    monkeypatch.setattr(get_settings(), "timezone", "America/Chicago")


async def _ticks(db, *ticks):
    fired = []

    async def _defer(spec, occ):
        fired.append(spec.key)

    out = []
    for t in ticks:
        fired.clear()
        await maintenance.run_maintenance_tick(t, defer=_defer)
        out.append(list(fired))
    return out


async def test_built_in_times_follow_the_time_zone(db, chicago):
    winter_utc = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    winter_local = datetime(2026, 12, 25, 7, 0, tzinfo=UTC)  # 01:00 in Chicago
    a, b = await _ticks(db, winter_utc, winter_local)
    assert "verify_files" not in a
    assert "verify_files" in b


async def test_a_deploy_that_changes_the_zone_does_not_start_every_nightly_task(db, chicago):
    """They ran at 04:00 UTC; seen from Chicago the 04:00 after that is already over."""
    async with db() as s:
        for key in ("verify_files", "backup_now", "purge_recycle_bin", "nightly_reconcile"):
            s.add(MaintenanceSchedule(
                task_key=key, last_cron_fired_at=datetime(2026, 12, 25, 4, 0, tzinfo=UTC)
            ))
        await s.commit()
    noon = datetime(2026, 12, 25, 18, 3, tzinfo=UTC)
    night = datetime(2026, 12, 26, 7, 0, tzinfo=UTC)
    a, b = await _ticks(db, noon, night)
    assert a == []
    assert "verify_files" in b
    # After an outage the last one is still made up for, as before.
    (c,) = await _ticks(db, datetime(2026, 12, 27, 9, 30, tzinfo=UTC))
    assert "verify_files" in c


async def test_times_changed_earlier_stay_utc(db, chicago):
    async with db() as s:
        s.add(MaintenanceSchedule(task_key="backup_now", cron="30 2 * * *"))
        await s.commit()
    utc, local = await _ticks(
        db, datetime(2026, 12, 25, 2, 30, tzinfo=UTC), datetime(2026, 12, 25, 8, 30, tzinfo=UTC)
    )
    assert "backup_now" in utc and "backup_now" not in local
    async with db() as s:
        row = next(t for t in await maintenance.maintenance_status(s) if t["key"] == "backup_now")
    assert row["timezone"] == "UTC"
    assert "T02:30:00+00:00" in row["next_run_at"]


async def test_a_time_saved_now_is_in_the_zone_of_the_server(client, chicago):
    url = "/api/v1/system/maintenance/backup_now"
    body = (await client.patch(url, json={"cron": "30 2 * * *"})).json()
    assert body["timezone"] == "America/Chicago"
    at = datetime.fromisoformat(body["next_run_at"]).astimezone(ZoneInfo("America/Chicago"))
    assert (at.hour, at.minute) == (2, 30)
    body = (await client.patch(url, json={"cron": None})).json()
    assert body["timezone"] == "America/Chicago" and not body["overridden"]


def test_zone_comes_from_the_setting_then_tz_then_utc(monkeypatch):
    from filearr.schedule import server_zone

    monkeypatch.setenv("TZ", "Europe/Berlin")
    monkeypatch.setattr(get_settings(), "timezone", None)
    assert server_zone().key == "Europe/Berlin"
    monkeypatch.setattr(get_settings(), "timezone", "Asia/Tokyo")
    assert server_zone().key == "Asia/Tokyo"
    monkeypatch.setattr(get_settings(), "timezone", "Mars/Base")
    assert server_zone().key == "UTC"
    monkeypatch.setattr(get_settings(), "timezone", None)
    monkeypatch.delenv("TZ")
    assert server_zone().key == "UTC"


async def test_frequent_tasks_go_on_in_the_hour_that_comes_twice(db, chicago):
    """Clocks in Chicago go back from 02:00 to 01:00 at 07:00 UTC."""
    start = datetime(2027, 11, 7, 6, 0, tzinfo=UTC)
    ticks = await _ticks(db, *(start + timedelta(minutes=10 * n) for n in range(19)))
    assert all("search_alerts" in t for t in ticks), ticks
    # A nightly time in that hour still comes once.
    assert sum("verify_files" in t for t in ticks) == 1


async def test_saving_a_time_does_not_start_the_task(client, db, chicago):
    async with db() as s:
        s.add(MaintenanceSchedule(
            task_key="backup_now", cron="30 2 * * *",
            last_cron_fired_at=datetime.now(UTC) - timedelta(hours=30),
        ))
        await s.commit()
    r = await client.patch("/api/v1/system/maintenance/backup_now", json={"cron": "30 2 * * *"})
    assert r.status_code == 200
    (fired,) = await _ticks(db, datetime.now(UTC) + timedelta(minutes=1))
    now = datetime.now(UTC).astimezone(ZoneInfo("America/Chicago"))
    assert "backup_now" not in fired or (now.hour, now.minute // 5) == (2, 6)
