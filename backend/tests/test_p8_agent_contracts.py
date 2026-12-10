"""P8 (admin and agents correctness) — backend contract fixes, agents half.

* I15/I16 (ruling 2) fleet commands and ``/agent-commands*`` need ``admin``;
* I17 (ruling 10) ``AgentOut.online`` computed server-side;
* I19 config-group PATCH: description clearable, ``if_version`` precondition
      (409 ``version_conflict``), atomic ``POST /agents/config-groups/reorder``;
* I24 preset fork takes patterns/caveat/label (one atomic fork);
* M12 preset PATCH ``if_version`` precondition;
* I26 (ruling 6) publish while a rollout is live → 409 ``rollout_active``
      unless ``supersede_rollout``;
* M21 commands to ``pending`` agents → 409 ``agent_pending``;
* M22 agent purge refusal → 409 ``agent_owns_data``;
* M24 ``list_agents`` resolves per distinct version / group set, not per row.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import db as db_mod
from filearr import preset_registry
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import Agent, ApiKey, Item, Library
from filearr.security import generate_key
from tests.agentcfg_helpers import join, make_group, reset_config_groups

BACKEND_DIR = Path(__file__).resolve().parent.parent
GROUPS = "/api/v1/agents/config-groups"


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def db_maker(pg_uri):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        for stmt in (
            "DELETE FROM security_events",
            "DELETE FROM agent_commands",
            "DELETE FROM items",
            "DELETE FROM libraries",
        ):
            await conn.execute(text(stmt))
        await reset_config_groups(conn)
        await conn.execute(text("DELETE FROM agents"))
        await conn.execute(text("DELETE FROM api_keys"))
        await conn.execute(text("DELETE FROM preset_bundles WHERE NOT is_builtin"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    preset_registry.bump_generation()
    yield maker
    await engine.dispose()
    preset_registry.bump_generation()


@pytest.fixture
async def client(db_maker, monkeypatch):
    monkeypatch.setattr(db_mod, "SessionLocal", maker := db_maker)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "agents_enabled", True)
    app = create_app()

    async def _s():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _s
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c, maker, settings
    app.dependency_overrides.clear()


async def _agent(maker, *, active=True, last_seen=None, version=None, name="nas") -> uuid.UUID:
    async with maker() as s:
        a = Agent(
            name=name,
            hostname=name,
            platform="linux",
            cert_fingerprint=("FP:" + uuid.uuid4().hex) if active else None,
            last_seen_at=last_seen,
            agent_version=version,
        )
        s.add(a)
        await s.commit()
        return a.id


async def _key(maker, scopes: list[str]) -> dict:
    full, prefix, key_hash = generate_key()
    async with maker() as s:
        s.add(
            ApiKey(
                name=f"k-{uuid.uuid4().hex[:6]}", prefix=prefix, key_hash=key_hash, scopes=scopes
            )
        )
        await s.commit()
    return {"Authorization": f"Bearer {full}"}


def _detail(r) -> dict:
    d = r.json().get("detail")
    assert isinstance(d, dict), r.text
    return d


# --------------------------------------------------------------------------- #
# I15 / I16 — fleet commands and /agent-commands* are admin                    #
# --------------------------------------------------------------------------- #
_ADMIN_ROUTES = [
    ("POST", "/api/v1/agents/{a}/suspend", {"suspended": True}),
    ("POST", "/api/v1/agents/{a}/maintenance", None),
    ("POST", "/api/v1/agents/{a}/reextract", {}),
    ("POST", "/api/v1/agents/{a}/inventory", {}),
    ("POST", "/api/v1/agents/{a}/reconcile", {}),
    ("POST", "/api/v1/agents/{a}/rehash-sweep", {}),
    ("POST", "/api/v1/agents/{a}/self-update", None),
    ("GET", "/api/v1/agent-commands", None),
    ("GET", "/api/v1/agent-commands/{a}", None),
    ("POST", "/api/v1/agent-commands/{a}/cancel", None),
    ("POST", "/api/v1/agent-releases/9.9.9/rollouts", {"tiers": []}),
    ("POST", "/api/v1/agent-release-rollouts/{a}/cancel", None),
    ("POST", "/api/v1/agent-release-rollouts/{a}/promote", None),
]


@pytest.mark.parametrize(("method", "path", "body"), _ADMIN_ROUTES)
async def test_fleet_routes_need_admin(client, method, path, body):
    c, maker, settings = client
    settings.auth_enabled = True
    missing = uuid.uuid4()
    url = path.format(a=missing)
    write = await _key(maker, ["write"])
    r = await c.request(method, url, json=body, headers=write)
    assert r.status_code == 403, (url, r.status_code, r.text)
    admin = await _key(maker, ["admin"])
    r = await c.request(method, url, json=body, headers=admin)
    assert r.status_code != 403, (url, r.text)


# --------------------------------------------------------------------------- #
# I17 — AgentOut.online                                                        #
# --------------------------------------------------------------------------- #
async def test_agent_online_flag_uses_server_threshold(client):
    c, maker, settings = client
    settings.agent_online_threshold_seconds = 300
    now = datetime.now(UTC)
    fresh = await _agent(maker, last_seen=now - timedelta(seconds=30), name="fresh")
    stale = await _agent(maker, last_seen=now - timedelta(seconds=900), name="stale")
    never = await _agent(maker, last_seen=None, name="never")
    pending = await _agent(maker, active=False, last_seen=now, name="pend")
    r = await c.get("/api/v1/agents")
    assert r.status_code == 200, r.text
    online = {a["id"]: a["online"] for a in r.json()["items"]}
    assert online == {str(fresh): True, str(stale): False, str(never): False, str(pending): False}
    # The threshold is the configured one, not a hard-coded 5 min.
    settings.agent_online_threshold_seconds = 3600
    online = {a["id"]: a["online"] for a in (await c.get("/api/v1/agents")).json()["items"]}
    assert online[str(stale)] is True


# --------------------------------------------------------------------------- #
# M21 — commands to pending agents                                             #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("suspend", {"suspended": True}),
        ("maintenance", None),
        ("reextract", {}),
        ("inventory", {}),
        ("reconcile", {}),
        ("rehash-sweep", {}),
        ("self-update", None),
    ],
)
async def test_commands_to_pending_agent_refused(client, path, body):
    c, maker, _ = client
    aid = await _agent(maker, active=False)
    r = await c.post(f"/api/v1/agents/{aid}/{path}", json=body)
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "agent_pending" and d["message"]
    async with maker() as s:
        n = (await s.execute(text("SELECT count(*) FROM agent_commands"))).scalar_one()
    assert n == 0


async def test_item_command_to_pending_agent_refused(client):
    c, maker, _ = client
    aid = await _agent(maker, active=False)
    async with maker() as s:
        lib = Library(name="lib-" + uuid.uuid4().hex[:8], root_path="/data")
        s.add(lib)
        await s.flush()
        item = Item(
            library_id=lib.id,
            file_category="video",
            file_group="video",
            path="/data/x.mkv",
            rel_path="x.mkv",
            filename="x.mkv",
            size=1,
            mtime=datetime.now(UTC),
        )
        s.add(item)
        await s.commit()
        item_id = item.id
    r = await c.post(
        f"/api/v1/agents/{aid}/commands",
        json={"kind": "stat_check", "item_id": str(item_id), "payload": {}},
    )
    assert r.status_code == 409 and _detail(r)["code"] == "agent_pending", r.text


# --------------------------------------------------------------------------- #
# M22 — structured purge refusal                                               #
# --------------------------------------------------------------------------- #
async def test_purge_data_owning_agent_is_structured(client):
    c, maker, _ = client
    aid = await _agent(maker)
    async with maker() as s:
        s.add(Library(name="agentlib", root_path="/x", source_agent_id=aid))
        await s.commit()
    r = await c.delete(f"/api/v1/agents/{aid}", params={"purge": "true"})
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "agent_owns_data"
    assert d["library_count"] == 1 and d["item_count"] == 0
    # The sentence the console already shows (and matched on) is kept.
    assert "replicated data" in d["message"]
    # The cascade path still works.
    r = await c.delete(
        f"/api/v1/agents/{aid}", params={"purge": "true", "delete_libraries": "true"}
    )
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------- #
# I19 — config-group PATCH + reorder                                           #
# --------------------------------------------------------------------------- #
async def test_group_description_can_be_cleared(client):
    c, _, _ = client
    g = await make_group(c, "desc")
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"description": "hello"})
    assert r.status_code == 200 and r.json()["description"] == "hello"
    # Absent = keep.
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"priority": 101})
    assert r.json()["description"] == "hello"
    # Explicit null = clear.
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"description": None})
    assert r.status_code == 200 and r.json()["description"] is None


async def test_group_if_version_precondition(client):
    c, _, _ = client
    g = await make_group(c, "ver")
    assert g["current_version"] == 1
    r = await c.patch(
        f"{GROUPS}/{g['id']}", json={"settings": {"log_level": "debug"}, "if_version": 1}
    )
    assert r.status_code == 200 and r.json()["current_version"] == 2, r.text
    # A stale editor (still on v1) loses cleanly instead of overwriting.
    r = await c.patch(
        f"{GROUPS}/{g['id']}", json={"settings": {"log_level": "info"}, "if_version": 1}
    )
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "version_conflict" and d["current_version"] == 2 and d["message"]
    cur = (await c.get(f"{GROUPS}/{g['id']}")).json()
    assert cur["settings"] == {"log_level": "debug"}
    # No precondition = last write wins (existing clients unchanged).
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"settings": {"log_level": "info"}})
    assert r.status_code == 200


async def test_reorder_groups_atomically(client):
    c, maker, _ = client
    a = await make_group(c, "a", priority=10)
    b = await make_group(c, "b", priority=20)
    d = await make_group(c, "d", priority=20)  # a tie with b
    r = await c.post(f"{GROUPS}/reorder", json={"group_ids": [d["id"], a["id"], b["id"]]})
    assert r.status_code == 200, r.text
    rows = [g for g in r.json() if not g["is_system"]]
    assert [g["id"] for g in rows] == [d["id"], a["id"], b["id"]]
    prios = [g["priority"] for g in rows]
    assert prios == sorted(set(prios)), prios  # strictly ascending, no ties
    assert prios[0] > 0  # stays above Global
    listed = [g["id"] for g in (await c.get(GROUPS)).json() if not g["is_system"]]
    assert listed == [d["id"], a["id"], b["id"]]
    # ONE audit entry for the whole reorder.
    async with maker() as s:
        n = (
            await s.execute(
                text(
                    "SELECT count(*) FROM security_events "
                    "WHERE event_type = 'agent_config_groups_reordered'"
                )
            )
        ).scalar_one()
        upd = (
            await s.execute(
                text(
                    "SELECT count(*) FROM security_events "
                    "WHERE event_type = 'agent_config_group_updated'"
                )
            )
        ).scalar_one()
    assert n == 1 and upd == 0


async def test_reorder_validates_the_set(client):
    c, _, _ = client
    a = await make_group(c, "a", priority=10)
    b = await make_group(c, "b", priority=20)
    gl = next(g for g in (await c.get(GROUPS)).json() if g["is_system"])
    for ids in (
        [a["id"]],  # missing b
        [a["id"], b["id"], b["id"]],  # duplicate
        [a["id"], b["id"], str(uuid.uuid4())],  # unknown
        [gl["id"], a["id"], b["id"]],  # Global is not reorderable
    ):
        r = await c.post(f"{GROUPS}/reorder", json={"group_ids": ids})
        assert r.status_code == 422, (ids, r.text)
    # Nothing moved.
    rows = {g["id"]: g["priority"] for g in (await c.get(GROUPS)).json()}
    assert rows[a["id"]] == 10 and rows[b["id"]] == 20


# --------------------------------------------------------------------------- #
# I26 — publish while a rollout is live                                        #
# --------------------------------------------------------------------------- #
async def test_publish_while_rollout_live(client):
    c, maker, _ = client
    g = await make_group(c, "ro")
    tiers = [{"percent": 10, "delay_minutes": 0}, {"percent": 100, "delay_minutes": 60}]
    r = await c.patch(
        f"{GROUPS}/{g['id']}",
        json={"settings": {"log_level": "debug"}, "rollout": {"tiers": tiers}},
    )
    assert r.status_code == 200, r.text
    live = r.json()["active_rollout"]
    assert live is not None
    # A plain publish is refused, naming the live rollout.
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"settings": {"log_level": "info"}})
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "rollout_active" and d["message"]
    assert d["rollout_id"] == live["id"] and d["target_version"] == live["target_version"]
    # A second rollout is refused the same way.
    r = await c.patch(
        f"{GROUPS}/{g['id']}",
        json={"settings": {"log_level": "info"}, "rollout": {"tiers": tiers}},
    )
    assert r.status_code == 409 and _detail(r)["code"] == "rollout_active"
    # Metadata-only edits are not publishes: allowed.
    r = await c.patch(f"{GROUPS}/{g['id']}", json={"description": "x"})
    assert r.status_code == 200, r.text
    # supersede_rollout cancels the live rollout and publishes in one go.
    r = await c.patch(
        f"{GROUPS}/{g['id']}",
        json={"settings": {"log_level": "info"}, "supersede_rollout": True},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["active_rollout"] is None
    assert body["current_version"] == live["target_version"] + 1
    async with maker() as s:
        st = (
            await s.execute(
                text("SELECT status FROM agent_config_rollouts WHERE id = :i"),
                {"i": live["id"]},
            )
        ).scalar_one()
    assert st == "cancelled"


# --------------------------------------------------------------------------- #
# I24 / M12 — presets                                                          #
# --------------------------------------------------------------------------- #
async def test_fork_takes_patterns_caveat_label_atomically(client):
    c, _, _ = client
    src = (await c.get("/api/v1/presets")).json()["presets"][0]
    r = await c.post(
        f"/api/v1/presets/{src['name']}/fork",
        json={"name": "myfork", "label": "Mine", "patterns": ["*.tmp", "cache/"], "caveat": "c"},
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["label"] == "Mine" and out["patterns"] == ["*.tmp", "cache/"]
    assert out["caveat"] == "c" and out["builtin"] is False and out["version"] == 1
    # Explicit null caveat clears; absent patterns copy the source.
    r = await c.post(f"/api/v1/presets/{src['name']}/fork", json={"name": "fork2", "caveat": None})
    assert r.status_code == 201, r.text
    assert r.json()["caveat"] is None and r.json()["patterns"] == src["patterns"]
    # An invalid pattern is a 422 and creates NOTHING (no half-fork to collide with).
    r = await c.post(
        f"/api/v1/presets/{src['name']}/fork", json={"name": "fork3", "patterns": ["x" * 600]}
    )
    assert r.status_code == 422, r.text
    assert (await c.get("/api/v1/presets/fork3")).status_code == 404


async def test_preset_patch_if_version(client):
    c, _, _ = client
    r = await c.post("/api/v1/presets", json={"name": "mine", "label": "M", "patterns": ["*.a"]})
    assert r.status_code == 201 and r.json()["version"] == 1, r.text
    listed = {p["name"]: p for p in (await c.get("/api/v1/presets")).json()["presets"]}
    assert listed["mine"]["version"] == 1
    r = await c.patch("/api/v1/presets/mine", json={"label": "M2", "if_version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2, r.text
    r = await c.patch("/api/v1/presets/mine", json={"label": "M3", "if_version": 1})
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "version_conflict" and d["current_version"] == 2 and d["message"]
    assert (await c.get("/api/v1/presets/mine")).json()["label"] == "M2"
    r = await c.patch("/api/v1/presets/mine", json={"label": "M4"})
    assert r.status_code == 200


# --------------------------------------------------------------------------- #
# M24 — list_agents resolves per distinct key, not per row                    #
# --------------------------------------------------------------------------- #
async def test_list_agents_resolves_per_distinct_key(client, monkeypatch):
    from filearr import agent_config
    from filearr.api import agent_updates

    c, maker, settings = client
    g1 = await make_group(c, "hold", policy={"auto_update": False})
    ids_g1 = [await _agent(maker, name=f"h{i}", version="0.0.1") for i in range(4)]
    ids_none = [await _agent(maker, name=f"n{i}", version="0.0.1") for i in range(3)]
    other = await _agent(maker, name="o", version="0.0.2")
    for aid in ids_g1:
        assert (await join(c, aid, [g1["id"]])).status_code == 200
    monkeypatch.setattr(
        agent_updates, "resolve_update_target", _counting(agent_updates.resolve_update_target, "t")
    )
    monkeypatch.setattr(
        agent_config,
        "resolve_effective_config",
        _counting(agent_config.resolve_effective_config, "e"),
    )

    async def fake_target(session, settings_, agent, releases=None):
        return "9.0.0"

    monkeypatch.setattr(agent_updates, "resolve_update_target", _counting(fake_target, "t"))
    _CALLS.clear()
    r = await c.get("/api/v1/agents?limit=200")
    assert r.status_code == 200, r.text
    rows = {a["id"]: a for a in r.json()["items"]}
    # One target resolution per distinct agent_version (2), one effective-config
    # resolution per distinct group set (2), not one per row (8).
    assert _CALLS["t"] == 2, _CALLS
    assert _CALLS["e"] == 2, _CALLS
    for aid in ids_g1:
        assert rows[str(aid)]["update_hold"] == "auto_update is off for this agent's group"
    for aid in [*ids_none, other]:
        assert rows[str(aid)]["update_hold"] is None
        assert rows[str(aid)]["update_target"] == "9.0.0"


_CALLS: dict[str, int] = {}


def _counting(fn, key):
    async def wrapper(*a, **kw):
        _CALLS[key] = _CALLS.get(key, 0) + 1
        return await fn(*a, **kw)

    return wrapper


async def test_group_if_version_sees_phased_and_cancelled_publishes(client):
    """Review fix: ``if_version`` is checked against the NEWEST published
    snapshot, not ``current_version`` — which stays put behind a phased rollout
    (and after that rollout is cancelled), so a stale editor could otherwise
    supersede and silently drop another admin's publish."""
    c, _, _ = client
    g = await make_group(c, "phased")
    gid = g["id"]
    assert g["latest_version"] == 1
    tiers = [{"percent": 10, "delay_minutes": 0}, {"percent": 100, "delay_minutes": 60}]
    # B publishes v2 behind a rollout; current_version stays 1.
    r = await c.patch(
        f"{GROUPS}/{gid}",
        json={"settings": {"log_level": "debug"}, "rollout": {"tiers": tiers}, "if_version": 1},
    )
    assert r.status_code == 200, r.text
    assert r.json()["current_version"] == 1 and r.json()["latest_version"] == 2
    # A (opened at v1) tries to supersede: refused, newest version reported.
    r = await c.patch(
        f"{GROUPS}/{gid}",
        json={"settings": {"log_level": "info"}, "supersede_rollout": True, "if_version": 1},
    )
    assert r.status_code == 409, r.text
    d = _detail(r)
    assert d["code"] == "version_conflict"
    assert d["current_version"] == 2 and d["latest_version"] == 2
    # After cancelling the rollout the v2 snapshot is still the newest document
    # (the group's authoring columns hold its content): v1 is still stale.
    rid = (await c.get(f"{GROUPS}/{gid}")).json()["active_rollout"]["id"]
    assert (await c.post(f"/api/v1/agents/config-rollouts/{rid}/cancel")).status_code == 200
    cur = (await c.get(f"{GROUPS}/{gid}")).json()
    assert cur["current_version"] == 1 and cur["latest_version"] == 2
    assert cur["settings"] == {"log_level": "debug"}
    r = await c.patch(f"{GROUPS}/{gid}", json={"settings": {"x": 1}, "if_version": 1})
    assert r.status_code == 409 and _detail(r)["code"] == "version_conflict"
    # Sending latest_version (what the FE loads) succeeds.
    r = await c.patch(f"{GROUPS}/{gid}", json={"settings": {"log_level": "info"}, "if_version": 2})
    assert r.status_code == 200, r.text
    assert r.json()["current_version"] == 3 and r.json()["latest_version"] == 3
    listed = next(x for x in (await c.get(GROUPS)).json() if x["id"] == gid)
    assert listed["latest_version"] == 3
