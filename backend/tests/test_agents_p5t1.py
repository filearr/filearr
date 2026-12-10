"""P5-T1 — distributed-agent enrollment: migration round-trip, token lifecycle
(mint / hash-at-rest / single-use / TTL-expiry / replay), the register-first
handshake (happy + tamper), cert-binding pending→active, admin-gating, the
FILEARR_AGENTS_ENABLED gate, revoke kill switch, and audit-event emission.

Runs against the migrated pgserver Postgres (mirrors test_rbac_p6t2's harness).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from joserfc.jwk import ECKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import agentsync, toolversions
from filearr import db as db_mod
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import Agent, EnrollmentToken

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


# Register refuses (503, token kept) unless central can mint a step-ca OTT, so
# every client fixture supplies a throwaway provisioner key + CA URL.
_TEST_PROVISIONER_JWK = json.dumps(ECKey.generate_key("P-256").as_dict(private=True))


@pytest.fixture
async def db_maker(pg_uri):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM security_events"))
        await conn.execute(text("DELETE FROM enrollment_tokens"))
        await conn.execute(text("DELETE FROM agents"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    await engine.dispose()


@pytest.fixture
async def client(db_maker, monkeypatch):
    monkeypatch.setattr(db_mod, "SessionLocal", maker := db_maker)
    get_settings.cache_clear()
    settings = get_settings()
    # Auth disabled: exercises endpoint logic (admin-gating covered separately
    # below by re-enabling auth). Feature flag ON for the functional tests.
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "agents_enabled", True)
    monkeypatch.setattr(settings, "ca_provisioner_jwk", _TEST_PROVISIONER_JWK)
    monkeypatch.setattr(settings, "ca_url", "https://ca.filearr.lan:9000")
    monkeypatch.setattr(settings, "ca_fingerprint", "deadbeef")
    app = create_app()

    async def _test_session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _test_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c, maker, settings
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Migration round-trip                                                         #
# --------------------------------------------------------------------------- #
async def test_migration_round_trip(db_maker):
    async with db_maker() as s:
        tok_raw, tok_hash = agentsync.generate_enrollment_token()
        tok = EnrollmentToken(
            token_hash=tok_hash,
            config_group_names=["filers"],
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        s.add(tok)
        agent = Agent(name="nas", hostname="nas", platform="linux")
        s.add(agent)
        await s.commit()

        # tables + columns exist; the raw token is NOT stored anywhere.
        got = (
            await s.execute(text("SELECT config_group_names FROM enrollment_tokens LIMIT 1"))
        ).scalar_one()
        assert got == ["filers"]
        cnt = (
            await s.execute(
                text("SELECT count(*) FROM enrollment_tokens WHERE token_hash = :h"),
                {"h": tok_raw},
            )
        ).scalar_one()
        assert cnt == 0  # PK is the HASH, never the raw token

    # partial-unique fingerprint index: multiple pending (NULL) agents coexist,
    # but a bound fingerprint is unique.
    async with db_maker() as s:
        s.add(Agent(name="a", hostname="a", platform="linux"))
        s.add(Agent(name="b", hostname="b", platform="macos"))
        await s.commit()  # two NULL-fingerprint agents: OK
    async with db_maker() as s:
        s.add(Agent(name="c", hostname="c", platform="linux", cert_fingerprint="fp1"))
        await s.commit()
    with pytest.raises(Exception):  # noqa: B017 — unique violation on bound fp
        async with db_maker() as s:
            s.add(Agent(name="d", hostname="d", platform="linux", cert_fingerprint="fp1"))
            await s.commit()


# --------------------------------------------------------------------------- #
# Token lifecycle                                                              #
# --------------------------------------------------------------------------- #
async def test_mint_token_shows_once_and_hashes_at_rest(client):
    c, maker, _ = client
    r = await c.post("/api/v1/agents/enrollment-tokens", json={"config_group_names": ["filers"]})
    assert r.status_code == 201, r.text
    body = r.json()
    raw = body["token"]
    assert raw.startswith("fae_")
    assert body["token_hash"] == agentsync.hash_enrollment_token(raw)

    # at rest: only the hash, never the raw token.
    async with maker() as s:
        row = await s.get(EnrollmentToken, body["token_hash"])
        assert row is not None
        assert row.config_group_names == ["filers"]
        assert row.consumed_at is None

    # list never re-exposes the raw token.
    lst = (await c.get("/api/v1/agents/enrollment-tokens")).json()
    assert lst[0]["status"] == "active"
    assert "token" not in lst[0]


async def test_register_consumes_token_single_use_and_assigns_id(client):
    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]

    reg = await c.post(
        "/api/v1/agents/register",
        json={"token": raw, "hostname": "media-nas", "platform": "linux"},
    )
    assert reg.status_code == 201, reg.text
    out = reg.json()
    agent_id = out["agent_id"]
    assert out["status"] == "pending"
    assert out["enroll_secret"]
    assert out["ca"]["url"] == "https://ca.filearr.lan:9000"
    assert uuid.UUID(agent_id)  # server-assigned

    # token now consumed + linked to the agent.
    async with maker() as s:
        th = agentsync.hash_enrollment_token(raw)
        trow = await s.get(EnrollmentToken, th)
        assert trow.consumed_at is not None
        assert str(trow.consumed_by) == agent_id

    # replay of the SAME token is rejected (single-use).
    replay = await c.post(
        "/api/v1/agents/register",
        json={"token": raw, "hostname": "evil", "platform": "linux"},
    )
    assert replay.status_code == 401
    assert replay.json()["detail"].endswith("consumed") or "consumed" in replay.json()["detail"]


async def test_expired_token_rejected(client):
    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    # force-expire it in the DB.
    async with maker() as s:
        th = agentsync.hash_enrollment_token(raw)
        row = await s.get(EnrollmentToken, th)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()
    reg = await c.post(
        "/api/v1/agents/register",
        json={"token": raw, "hostname": "h", "platform": "linux"},
    )
    assert reg.status_code == 401
    assert "expired" in reg.json()["detail"]


async def test_unknown_token_and_bad_platform_rejected(client):
    c, _, _ = client
    r = await c.post(
        "/api/v1/agents/register",
        json={"token": "fae_nope", "hostname": "h", "platform": "linux"},
    )
    assert r.status_code == 401  # unknown token
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    r2 = await c.post(
        "/api/v1/agents/register",
        json={"token": raw, "hostname": "h", "platform": "toaster"},
    )
    # platform is a plain string in the schema; agentsync raises bad_platform -> 400.
    assert r2.status_code == 400
    # the (still-valid) token must NOT have been consumed by the rejected attempt.


async def test_revoke_unconsumed_token(client):
    c, _, _ = client
    th = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token_hash"]
    d = await c.delete(f"/api/v1/agents/enrollment-tokens/{th}")
    assert d.status_code == 204
    lst = (await c.get("/api/v1/agents/enrollment-tokens")).json()
    assert lst == []


# --------------------------------------------------------------------------- #
# Cert binding pending -> active + tamper                                      #
# --------------------------------------------------------------------------- #
async def test_cert_binding_pending_to_active_and_secret_tamper(client):
    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    out = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "windows"},
        )
    ).json()
    agent_id, secret = out["agent_id"], out["enroll_secret"]

    # wrong secret is refused (no hijack of a guessed pending UUID).
    bad = await c.post(
        f"/api/v1/agents/{agent_id}/certificate",
        json={"enroll_secret": "wrong", "cert_fingerprint": "AA:BB"},
    )
    assert bad.status_code == 401

    ok = await c.post(
        f"/api/v1/agents/{agent_id}/certificate",
        json={"enroll_secret": secret, "cert_fingerprint": "AA:BB"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "active"
    assert ok.json()["cert_fingerprint"] == "AA:BB"

    # secret is spent: a second (different) binding attempt fails already_bound.
    again = await c.post(
        f"/api/v1/agents/{agent_id}/certificate",
        json={"enroll_secret": secret, "cert_fingerprint": "CC:DD"},
    )
    assert again.status_code == 409


# --------------------------------------------------------------------------- #
# Fleet console + revoke kill switch                                           #
# --------------------------------------------------------------------------- #
async def test_list_and_revoke_agent(client):
    c, _, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    aid = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "macos"},
        )
    ).json()["agent_id"]

    page = (await c.get("/api/v1/agents")).json()
    assert page["total"] == 1 and page["items"][0]["status"] == "pending"

    d = await c.delete(f"/api/v1/agents/{aid}")
    assert d.status_code == 200
    assert d.json()["status"] == "revoked"
    assert d.json()["revoked_at"] is not None
    # idempotent
    d2 = await c.delete(f"/api/v1/agents/{aid}")
    assert d2.status_code == 200 and d2.json()["status"] == "revoked"


# --------------------------------------------------------------------------- #
# Host-tool minimum-version awareness (2026-08-11)                             #
# --------------------------------------------------------------------------- #
async def test_agent_row_carries_host_tool_verdicts(client):
    """The console must be able to colour a chip without knowing the minimums:
    the judgement is central's, recomputed per response so revising a minimum is
    a central release rather than a fleet rollout."""
    c, maker, _ = client
    async with maker() as s:
        s.add(
            Agent(
                name="nas",
                hostname="nas",
                platform="linux",
                capabilities={
                    "tools": {"tesseract": True, "ffmpeg": True, "exiftool": False},
                    "tool_versions": {
                        "tesseract": "4.1.1",  # below the 5.0.0 minimum
                        "ffmpeg": "N-113579-g1c2d3e4",  # a git build: unjudgeable
                    },
                },
            )
        )
        await s.commit()

    row = (await c.get("/api/v1/agents")).json()["items"][0]
    assert row["tool_verdicts"]["tesseract"] == "outdated"
    assert row["tool_verdicts"]["ffmpeg"] == "unknown"
    assert row["tool_verdicts"]["exiftool"] == "absent"


async def test_agent_that_never_advertised_gets_no_verdicts(client):
    """Empty, not seven 'absent' — the console says "not reported yet" and must
    not be handed a verdict for an observation nobody made."""
    c, maker, _ = client
    await _seed_agent(maker, name="fresh")
    assert (await c.get("/api/v1/agents")).json()["items"][0]["tool_verdicts"] == {}


async def test_host_tool_minimums_endpoint(client):
    """The prose behind a verdict. Also pins the route order: declared before
    ``/agents/{agent_id}``, which would 422 trying to read the literal path as a
    UUID if the two were the other way round."""
    c, _, _ = client
    rows = {r["name"]: r for r in (await c.get("/api/v1/agents/host-tool-minimums")).json()}
    assert set(rows) == set(toolversions.HOST_TOOLS)
    assert rows["tesseract"]["minimum_version"] == "5.0.0"
    # Every published number ships its justification and its consequence — a
    # threshold an operator cannot interrogate is one they will route around.
    for row in rows.values():
        if row["minimum_version"] is not None:
            assert row["reason"] and row["impact"]


# --------------------------------------------------------------------------- #
# Fleet summary (W6-D4 status header)                                          #
# --------------------------------------------------------------------------- #
async def _seed_agent(maker, *, name, cert_fingerprint=None, last_seen_at=None, revoked_at=None):
    async with maker() as s:
        s.add(
            Agent(
                name=name,
                hostname=name,
                platform="linux",
                cert_fingerprint=cert_fingerprint,
                last_seen_at=last_seen_at,
                revoked_at=revoked_at,
            )
        )
        await s.commit()


async def test_fleet_summary_empty_all_zero(client):
    c, _, _ = client
    s = (await c.get("/api/v1/agents/summary")).json()
    assert s == {
        "total": 0,
        "connected": 0,
        "disconnected": 0,
        "pending": 0,
        "revoked": 0,
    }


async def test_fleet_summary_counts_lifecycle_and_liveness(client):
    """A mix of every lifecycle × liveness state tallies into the right bucket."""
    c, maker, _ = client
    now = datetime.now(UTC)
    # connected: active (cert bound) + fresh last_seen.
    await _seed_agent(maker, name="conn", cert_fingerprint="fpc", last_seen_at=now)
    # disconnected: active but stale last_seen.
    await _seed_agent(
        maker,
        name="stale",
        cert_fingerprint="fps",
        last_seen_at=now - timedelta(hours=1),
    )
    # disconnected: active, never seen.
    await _seed_agent(maker, name="never", cert_fingerprint="fpn", last_seen_at=None)
    # pending: no cert yet — a fresh last_seen must NOT count as connected.
    await _seed_agent(maker, name="pend", last_seen_at=now)
    # revoked: wins over an active cert + fresh last_seen.
    await _seed_agent(
        maker,
        name="rev",
        cert_fingerprint="fpr",
        last_seen_at=now,
        revoked_at=now,
    )

    s = (await c.get("/api/v1/agents/summary")).json()
    assert s == {
        "total": 5,
        "connected": 1,
        "disconnected": 2,
        "pending": 1,
        "revoked": 1,
    }


async def test_fleet_summary_respects_online_threshold(client):
    """An agent just inside vs just past the online window flips buckets."""
    c, maker, settings = client
    now = datetime.now(UTC)
    thresh = settings.agent_online_threshold_seconds
    await _seed_agent(
        maker,
        name="justin",
        cert_fingerprint="fp1",
        last_seen_at=now - timedelta(seconds=thresh - 30),
    )
    await _seed_agent(
        maker,
        name="justout",
        cert_fingerprint="fp2",
        last_seen_at=now - timedelta(seconds=thresh + 30),
    )
    s = (await c.get("/api/v1/agents/summary")).json()
    assert s["total"] == 2
    assert s["connected"] == 1
    assert s["disconnected"] == 1


# --------------------------------------------------------------------------- #
# Hard delete (?purge=true) + consumed-token force delete                       #
# --------------------------------------------------------------------------- #
async def test_purge_pending_agent_hard_deletes(client):
    """A failed-enrollment pending row (no data footprint) purges completely."""
    c, _, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    aid = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "linux"},
        )
    ).json()["agent_id"]

    d = await c.delete(f"/api/v1/agents/{aid}?purge=true")
    assert d.status_code == 200
    page = (await c.get("/api/v1/agents")).json()
    assert page["items"] == [] and page["total"] == 0
    # gone means gone: a second purge is a 404, not idempotent-200 like revoke.
    assert (await c.delete(f"/api/v1/agents/{aid}?purge=true")).status_code == 404


async def test_purge_refused_while_agent_owns_data(client):
    """An agent referenced by a library (or items) can only be revoked (409)."""
    from filearr.models import Library

    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    aid = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "linux"},
        )
    ).json()["agent_id"]
    async with maker() as s:
        s.add(
            Library(
                name="purge-guard-lib",
                root_path="/agent/root",
                source_agent_id=uuid.UUID(aid),
                agent_library_ref="/agent/root",
            )
        )
        await s.commit()

    d = await c.delete(f"/api/v1/agents/{aid}?purge=true")
    assert d.status_code == 409
    assert d.json()["detail"]["code"] == "agent_owns_data"
    assert "revoke" in d.json()["detail"]["message"]
    # plain revoke still works on the same agent
    assert (await c.delete(f"/api/v1/agents/{aid}")).status_code == 200


async def test_consumed_token_delete_requires_force(client):
    c, _, _ = client
    minted = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()
    raw, th = minted["token"], minted["token_hash"]
    await c.post(
        "/api/v1/agents/register",
        json={"token": raw, "hostname": "h", "platform": "linux"},
    )
    # consumed: plain delete refuses, force deletes
    assert (await c.delete(f"/api/v1/agents/enrollment-tokens/{th}")).status_code == 409
    assert (await c.delete(f"/api/v1/agents/enrollment-tokens/{th}?force=true")).status_code == 204
    assert (await c.get("/api/v1/agents/enrollment-tokens")).json() == []


# --------------------------------------------------------------------------- #
# Audit events                                                                 #
# --------------------------------------------------------------------------- #
async def test_audit_events_emitted(client):
    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    aid = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "linux"},
        )
    ).json()["agent_id"]
    await c.delete(f"/api/v1/agents/{aid}")

    async with maker() as s:
        rows = (await s.execute(text("SELECT event_type FROM security_events"))).scalars().all()
    assert "agent_token_minted" in rows
    assert "agent_registered" in rows
    assert "agent_revoked" in rows


# --------------------------------------------------------------------------- #
# Feature gate + admin gating                                                  #
# --------------------------------------------------------------------------- #
async def test_feature_gate_404_when_disabled(client, monkeypatch):
    c, _, settings = client
    monkeypatch.setattr(settings, "agents_enabled", False)
    assert (await c.get("/api/v1/agents")).status_code == 404
    assert (await c.post("/api/v1/agents/enrollment-tokens", json={})).status_code == 404
    assert (
        await c.post(
            "/api/v1/agents/register",
            json={"token": "x", "hostname": "h", "platform": "linux"},
        )
    ).status_code == 404


async def test_admin_scope_required(db_maker, monkeypatch):
    # Re-enable auth: the admin surfaces must 401 without a bearer key, while the
    # agent-plane /register stays reachable (token is its credential).
    monkeypatch.setattr(db_mod, "SessionLocal", maker := db_maker)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "agents_enabled", True)
    monkeypatch.setattr(settings, "ca_provisioner_jwk", _TEST_PROVISIONER_JWK)
    monkeypatch.setattr(settings, "ca_url", "https://ca.filearr.lan:9000")
    app = create_app()

    async def _s():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _s
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.get("/api/v1/agents")).status_code == 401
        assert (await c.post("/api/v1/agents/enrollment-tokens", json={})).status_code == 401
        # agent plane: not API-key gated (token is the credential) -> 401 for a
        # bad token, NOT 401 for missing bearer. A garbage token => 401 unknown.
        reg = await c.post(
            "/api/v1/agents/register",
            json={"token": "fae_none", "hostname": "h", "platform": "linux"},
        )
        assert reg.status_code == 401  # unknown token, reached the handler
    app.dependency_overrides.clear()


async def test_list_agents_paginates(client):
    """GET /agents pages server-side (a fleet can reach thousands): total is
    the full count, items is the requested window (newest first), limit is
    capped at 200, offset never goes negative."""
    c, _, _ = client
    for i in range(5):
        raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
        r = await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": f"h{i}", "platform": "linux", "name": f"agent-{i}"},
        )
        assert r.status_code == 201, r.text

    page = (await c.get("/api/v1/agents?limit=2&offset=0")).json()
    assert page["total"] == 5
    assert page["limit"] == 2 and page["offset"] == 0
    assert [a["name"] for a in page["items"]] == ["agent-4", "agent-3"]

    page2 = (await c.get("/api/v1/agents?limit=2&offset=2")).json()
    assert [a["name"] for a in page2["items"]] == ["agent-2", "agent-1"]

    tail = (await c.get("/api/v1/agents?limit=2&offset=4")).json()
    assert [a["name"] for a in tail["items"]] == ["agent-0"]
    assert tail["total"] == 5

    # bounds: limit capped, negatives clamped
    capped = (await c.get("/api/v1/agents?limit=99999&offset=-3")).json()
    assert capped["limit"] == 200 and capped["offset"] == 0
    assert len(capped["items"]) == 5


async def test_purge_with_delete_libraries_cascades(client, monkeypatch):
    """?purge=true&delete_libraries=true removes the agent's libraries (items
    cascade; Meili pruned by explicit id) and then the agent — one action
    instead of per-library typed-name deletes first (user request)."""
    from datetime import UTC, datetime

    from filearr.api import agents as agents_api
    from filearr.models import Item, Library

    pruned: list[str] = []

    async def _capture_docs(ids):
        pruned.extend(ids)

    monkeypatch.setattr(agents_api, "delete_docs", _capture_docs)

    c, maker, _ = client
    raw = (await c.post("/api/v1/agents/enrollment-tokens", json={})).json()["token"]
    aid = (
        await c.post(
            "/api/v1/agents/register",
            json={"token": raw, "hostname": "h", "platform": "linux"},
        )
    ).json()["agent_id"]
    async with maker() as s:
        lib = Library(
            name="cascade-lib",
            root_path="/agent/root",
            source_agent_id=uuid.UUID(aid),
            agent_library_ref="/agent/root",
        )
        s.add(lib)
        await s.flush()
        item = Item(
            library_id=lib.id,
            path="/agent/root/a.mkv",
            rel_path="a.mkv",
            filename="a.mkv",
            size=1,
            mtime=datetime.now(UTC),
            source_agent_id=uuid.UUID(aid),
        )
        s.add(item)
        await s.commit()
        item_id = str(item.id)

    # Without the flag: still the 409 guard.
    assert (await c.delete(f"/api/v1/agents/{aid}?purge=true")).status_code == 409

    d = await c.delete(f"/api/v1/agents/{aid}?purge=true&delete_libraries=true")
    assert d.status_code == 200, d.text

    async with maker() as s:
        from sqlalchemy import select

        assert (
            await s.execute(select(Library).where(Library.name == "cascade-lib"))
        ).scalar_one_or_none() is None
        # Scope to THIS test's item: the pg_uri database is shared across test
        # modules on CI, so a bare select(Item) can see other files' rows.
        assert (
            await s.execute(select(Item).where(Item.id == uuid.UUID(item_id)))
        ).scalar_one_or_none() is None
    assert pruned == [item_id]  # projection pruned by explicit id
    # gone means gone
    assert (await c.get("/api/v1/agents")).json()["total"] == 0
