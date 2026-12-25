"""The Health page's checks: what counts as a finding, and that one broken check
never hides or falsifies the others."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text, update

from filearr import backup, diskguard, health
from filearr.alerts import ops
from filearr.api import system as sysapi
from filearr.config import get_settings
from filearr.models import Agent, AlertChannel, AlertRule, AlertRuleChannel, Library, ScanRun

from .test_stats_bounded import client  # noqa: F401 - fixture

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
TABLES = (
    "alert_events", "alert_rule_channels", "alert_rules", "alert_channels",
    "scan_runs", "items", "libraries", "agent_replication_log", "agents",
)


@pytest.fixture
async def db(client, monkeypatch, tmp_path):  # noqa: F811
    from filearr import db as db_mod

    monkeypatch.setattr(get_settings(), "agents_enabled", True)
    monkeypatch.setattr(get_settings(), "config_dir", str(tmp_path))
    sysapi.reset_stats_caches()
    async with db_mod.SessionLocal() as s:
        for t in TABLES:
            await s.execute(text(f"DELETE FROM {t}"))
        await s.commit()
        yield s
    sysapi.reset_stats_caches()


def _agent(name: str, **kw) -> Agent:
    base = {
        "hostname": name, "platform": "linux", "cert_fingerprint": name,
        "created_at": NOW - timedelta(days=60), "last_seen_at": NOW,
        "last_reconcile_at": NOW - timedelta(hours=1),
    }
    return Agent(name=name, **{**base, **kw})


async def test_agents(db):
    db.add_all([
        _agent("good"),
        _agent("laptop", last_seen_at=NOW - timedelta(hours=20)),
        _agent("away", last_seen_at=NOW - timedelta(days=3)),
        _agent("gone", last_seen_at=NOW - timedelta(days=27)),
        _agent("retired", last_seen_at=NOW - timedelta(days=90), revoked_at=NOW),
        _agent("fresh", last_seen_at=None, created_at=NOW - timedelta(hours=1)),
        _agent("quiet", last_reconcile_at=NOW - timedelta(days=2)),
        _agent("cert", health={
            "cert_renew_failing_since": (NOW - timedelta(hours=5)).isoformat(),
            "cert_not_after": (NOW + timedelta(hours=3)).isoformat(),
            "update_rejected": {"version": "2.0", "reason": "refused"},
        }),
        _agent("junk", health={"cert_renew_failing_since": 7, "update_rejected": "x"}),
    ])
    await db.flush()
    c = await health.check_agents(db, NOW)
    got = {f.text: f.status for f in c.findings}
    assert got == {
        "away is offline": "warn",
        "gone is offline": "problem",
        "quiet is online but sends no changes": "warn",
        "cert cannot renew its certificate": "problem",
        "cert undid its update to 2.0": "warn",
    }
    assert c.status == "problem"
    assert c.as_dict()["findings"][0]["status"] == "problem"  # worst first


async def test_agents_off_has_no_line(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "agents_enabled", False)
    assert await health.check_agents(db, NOW) is None


async def test_scans(db):
    def lib(name, **kw):
        row = Library(name=name, root_path=f"/{name}", **kw)
        db.add(row)
        return row

    fired = {"scan_cron": "0 2 * * *"}
    broken, fixed, late = lib("broken"), lib("fixed"), lib(
        "late", **fired, last_cron_fired_at=NOW - timedelta(days=1, hours=10))
    lib("on time", **fired, last_cron_fired_at=NOW.replace(hour=2))
    lib("never fired", **fired)
    off = lib("off", enabled=False)
    await db.flush()

    def run(library, status, days, **kw):
        db.add(ScanRun(library_id=library.id, status=status,
                       started_at=NOW - timedelta(days=days), **kw))

    run(broken, "finished", 5)
    run(broken, "failed", 2, stats={"error": "old"})
    run(broken, "failed", 1, stats={"error": "share gone"})
    run(broken, "finished", 0, rel_path="sub")  # a folder scan is no full scan
    run(fixed, "failed", 2)
    run(fixed, "finished", 1)
    run(off, "failed", 1)
    await db.flush()
    c = await health.check_scans(db, NOW)
    assert [(f.text, f.detail) for f in c.findings] == [
        ("The scan of broken failed 2 times in a row", "share gone"),
        ("The scheduled scan of late did not start", "Check that the worker is running."),
    ]
    # A scan under way explains a missed start.
    run(late, "running", 0)
    await db.flush()
    assert len((await health.check_scans(db, NOW)).findings) == 1


async def test_backups(db, monkeypatch):
    assert (await health.check_backups(db, NOW)).status == "warn"

    made = NOW - timedelta(hours=10)
    monkeypatch.setattr(backup, "list_bundles", lambda s: [{"created_at": made.isoformat()}])
    cron = {"key": "backup_now", "enabled": True, "cron": None, "timezone": "UTC",
            "changed_at": None, "settling": False}

    async def status(session):
        return [cron]

    monkeypatch.setattr("filearr.maintenance.maintenance_status", status)
    assert (await health.check_backups(db, NOW)).status == "ok"
    cron["cron"] = "0 2 * * *"
    assert (await health.check_backups(db, NOW)).status == "ok"
    made = NOW - timedelta(days=2)
    assert "was not made" in (await health.check_backups(db, NOW)).findings[0].text
    # The time was changed an hour ago: nothing was missed since.
    cron["changed_at"] = NOW - timedelta(hours=1)
    assert (await health.check_backups(db, NOW)).status == "ok"
    # Right after an upgrade that moved the built-in time.
    cron.update(changed_at=None, settling=True)
    assert (await health.check_backups(db, NOW)).status == "ok"
    cron["cron"] = None
    made = NOW - timedelta(days=8)
    assert "is old" in (await health.check_backups(db, NOW)).findings[0].text


async def test_alerts_need_a_rule_that_is_on_and_a_channel(db):
    await ops.seed_system_alert_rules()
    text_ = (await health.check_alerts(db, NOW)).findings[0].text
    assert text_ == (
        "Nobody is told about failed scans, low disk space, unusual changes, offline agents"
    )
    ch = AlertChannel(name="mail", type_="webhook", config={}, enabled=True)
    db.add(ch)
    await db.flush()
    names = [
        ops.SCAN_FAILED_RULE_NAME, ops.LOW_SPACE_RULE_NAME, ops.MASS_CHANGE_RULE_NAME,
        ops.AGENT_OFFLINE_RULE_NAME,
    ]
    for name in names:
        rid = (await db.execute(
            text("SELECT id FROM alert_rules WHERE name = :n"), {"n": name})).scalar_one()
        db.add(AlertRuleChannel(rule_id=rid, channel_id=ch.id))
    await db.execute(update(AlertRule).where(AlertRule.name.in_(names[:3])).values(enabled=True))
    await db.flush()
    assert (await health.check_alerts(db, NOW)).findings[0].text.endswith("about offline agents")
    await db.execute(update(AlertRule).where(AlertRule.name == names[3]).values(enabled=True))
    assert (await health.check_alerts(db, NOW)).status == "ok"
    ch.enabled = False
    await db.flush()
    assert (await health.check_alerts(db, NOW)).status == "warn"


async def test_search(db, monkeypatch):
    snap = {"healthy": True, "document_count": 5000, "postgres_active": 5000, "drift": 0,
            "failed_tasks": 0, "last_failed_task": None}

    async def fake(session):
        return snap

    monkeypatch.setattr("filearr.meili_stats.meili_snapshot", fake)
    assert (await health.check_search(db, NOW)).status == "ok"
    snap.update(drift=1500, failed_tasks=2, last_failed_task={"message": "bad vector"})
    c = await health.check_search(db, NOW)
    assert c.status == "warn" and len(c.findings) == 2
    assert c.findings[1].detail == "bad vector"
    snap["healthy"] = False
    assert (await health.check_search(db, NOW)).status == "problem"


async def test_files_are_judged_by_share_not_by_count(db):
    db.add(Library(name="L", root_path="/L"))
    await db.flush()
    await db.execute(text(
        "INSERT INTO items (library_id, path, rel_path, filename, extension, size, mtime, "
        " metadata, file_category) "
        "SELECT l.id, '/L/'||i, i::text, i::text, 'bin', 1, now(), "
        " CASE WHEN i <= 120 THEN '{\"_extract_error\": \"x\"}'::jsonb ELSE '{}'::jsonb END, "
        " 'other' FROM libraries l, generate_series(1, 20000) i"))
    c = await health.check_files(db, NOW)
    assert c.status == "ok" and c.summary == "120 files could not be read in full."
    await db.execute(text("DELETE FROM items WHERE rel_path::int > 1000"))
    c = await health.check_files(db, NOW)
    assert c.findings[0].text == "120 files in L could not be read"


async def test_endpoint_survives_a_broken_check(client, db, monkeypatch):  # noqa: F811
    async def broken(session, now):
        await session.execute(text("SELECT no_such_function_at_all()"))

    monkeypatch.setattr(health, "CHECKS", [
        ("scans", "Scans", broken), ("storage", "Storage", health.check_storage)])
    r = await client.get("/api/v1/system/health-checks")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(c["key"], c["status"]) for c in body["checks"]] == [
        ("scans", "unknown"), ("storage", "ok")]
    assert body["status"] == "unknown" and body["attention"] == 0


async def test_every_check_runs_on_a_fresh_install(client, db):  # noqa: F811
    r = await client.get("/api/v1/system/health-checks")
    body = r.json()
    assert {c["key"] for c in body["checks"]} == {k for k, _, _ in health.CHECKS}
    assert body["attention"] == sum(len(c["findings"]) for c in body["checks"])
    json.dumps(body)


async def test_refresh_runs_the_checks_again(client, db, monkeypatch):  # noqa: F811
    runs = 0

    async def count(session, now):
        nonlocal runs
        runs += 1
        return health.Check("x", "X", str(runs))

    monkeypatch.setattr(health, "CHECKS", [("x", "X", count)])
    url = "/api/v1/system/health-checks"

    async def summary(u):
        return (await client.get(u)).json()["checks"][0]["summary"]

    assert [await summary(url), await summary(url)] == ["1", "1"]
    assert await summary(url + "?refresh=true") == "1"  # seconds old: not again
    monkeypatch.setattr(sysapi, "HEALTH_MIN_AGE_S", 0.0)
    assert await summary(url + "?refresh=true") == "2"


async def test_a_finished_scan_clears_its_failure_at_once(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(health, "CHECKS", [("scans", "Scans", health.check_scans)])
    monkeypatch.setattr(sysapi, "HEALTH_MIN_AGE_S", 0.0)
    now = datetime.now(UTC)
    lib = Library(name="Movies", root_path="/m", enabled_categories=[])
    db.add(lib)
    await db.flush()
    db.add(ScanRun(library_id=lib.id, status="failed", started_at=now - timedelta(hours=17),
                   finished_at=now - timedelta(hours=17)))
    await db.commit()

    async def attention():
        return (await client.get("/api/v1/system/health-checks")).json()["attention"]

    assert await attention() == 1
    db.add(ScanRun(library_id=lib.id, status="finished", started_at=now, finished_at=now))
    await db.commit()
    assert await attention() == 0  # not the answer from before the scan


async def test_health_answers_when_the_scan_lookup_fails(client, db, monkeypatch):  # noqa: F811
    async def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(sysapi, "_last_scan_end", broken)
    r = await client.get("/api/v1/system/health-checks")
    assert r.status_code == 200, r.text


async def test_a_full_disk_is_a_problem(db, monkeypatch):
    async def disk():
        return {"paths": [{"label": "database", "path": "/db", "status": diskguard.CRITICAL,
                           "free": diskguard.GB, "pct_free": 1.0}]}

    monkeypatch.setattr(sysapi, "disk_snapshot", disk)
    c = await health.check_storage(db, NOW)
    assert c.status == "problem" and "1.0 GB free (1%)" in c.findings[0].detail
