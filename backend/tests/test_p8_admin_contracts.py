"""P8 (admin and agents correctness) — backend contract fixes, auth/admin half.

* I7  last-enabled-admin guard on user PATCH/DELETE (and role PATCH), counted by
      the admin SCOPE, not the literal role name; structured 409 ``last_admin``;
* I8  role create: ``clone_from`` fills only the fields the body omits;
* I9  API-key scopes expanded at mint and in the verifier (write ⇒ read);
* I13 ``GET /audit/event-types`` serves the audit.py vocabulary;
* I15 ``/system/logs`` is admin; ``/system/about`` drops host/agent-grade
      fields for non-admins;
* M5  Origin check on cookie-authenticated mutations (``origin_mismatch``);
* M11 role delete refused server-side while users hold it (``role_in_use``);
* I28 startup error when more than one API worker process is configured.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import app_settings, audit
from filearr import db as db_mod
from filearr import roles as roles_registry
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import ApiKey
from filearr.security import generate_key

BACKEND_DIR = Path(__file__).resolve().parent.parent
NO_ORIGIN = {"x-test-omit-origin": "1"}  # conftest: suppress the default Origin


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def db_maker(pg_uri):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        for t in (
            "security_events",
            "auth_rate_limits",
            "sessions",
            "app_settings",
            "path_grants",
            "users",
            "api_keys",
            "service_accounts",
            "principals",
        ):
            await conn.execute(text(f"DELETE FROM {t}"))
        await conn.execute(text("DELETE FROM roles WHERE NOT builtin"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    roles_registry.reset_for_tests()
    app_settings.reset_for_tests()
    yield maker
    await engine.dispose()
    roles_registry.reset_for_tests()
    app_settings.reset_for_tests()


@pytest.fixture
async def client(db_maker, monkeypatch):
    monkeypatch.setattr(db_mod, "SessionLocal", maker := db_maker)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", True)
    app = create_app()

    async def _s():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _s
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        c.app_transport = transport
        yield c, maker, settings
    app.dependency_overrides.clear()


async def _login(c, u, p, **headers):
    r = await c.post("/api/v1/auth/login", json={"username": u, "password": p}, headers=headers)
    assert r.status_code == 200, r.text
    return r


async def _bootstrap_admin(c):
    r = await c.post(
        "/api/v1/auth/bootstrap", json={"username": "admin", "password": "admin-pw-123"}
    )
    assert r.status_code in (200, 201), r.text
    await _login(c, "admin", "admin-pw-123")
    return (await c.get("/api/v1/auth/me")).json()["id"]


async def _create_user(c, username, role):
    r = await c.post(
        "/api/v1/auth/users",
        json={"username": username, "password": f"{username}-pw-1234", "global_role": role},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _code(r) -> str | None:
    d = r.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


# --------------------------------------------------------------------------- #
# I7 — last enabled admin                                                      #
# --------------------------------------------------------------------------- #
async def test_last_admin_cannot_demote_disable_or_delete_self(client):
    c, _, _ = client
    me = await _bootstrap_admin(c)
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"global_role": "viewer"})
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    assert r.json()["detail"]["message"]
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"disabled": True})
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    r = await c.delete(f"/api/v1/auth/users/{me}")
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    # Nothing changed: still an enabled admin with a live session.
    me_out = (await c.get("/api/v1/auth/me")).json()
    assert me_out["global_role"] == "admin"
    # A non-privilege edit on the last admin still works.
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"display_name": "Boss"})
    assert r.status_code == 200, r.text


async def test_disabled_admin_does_not_count_as_remaining(client):
    c, _, _ = client
    me = await _bootstrap_admin(c)
    other = await _create_user(c, "second", "admin")
    # Two enabled admins: disabling the other is fine.
    r = await c.patch(f"/api/v1/auth/users/{other}", json={"disabled": True})
    assert r.status_code == 200, r.text
    # ...but now `me` is the last ENABLED admin.
    r = await c.delete(f"/api/v1/auth/users/{me}")
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    # Deleting the disabled admin is fine (it was never counted).
    r = await c.delete(f"/api/v1/auth/users/{other}")
    assert r.status_code == 204, r.text


async def test_admin_scope_counts_through_custom_roles(client):
    c, _, _ = client
    me = await _bootstrap_admin(c)
    r = await c.post(
        "/api/v1/rbac/roles",
        json={"name": "superops", "display_name": "Super ops", "scopes": ["admin"]},
    )
    assert r.status_code == 201, r.text
    ops = await _create_user(c, "ops", "superops")
    # `ops` holds the admin scope via a custom role, so `me` may step down.
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"global_role": "viewer"})
    assert r.status_code == 200, r.text
    await _login(c, "ops", "ops-pw-1234")
    r = await c.patch(f"/api/v1/auth/users/{ops}", json={"global_role": "user"})
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    # Dropping the admin scope from the ONLY admin-bearing role in use is the
    # same lock-out by another door.
    r = await c.patch("/api/v1/rbac/roles/superops", json={"scopes": ["read", "write"]})
    assert r.status_code == 409 and _code(r) == "last_admin", r.text
    # A role change between two admin-scope roles keeps the count.
    r = await c.patch(f"/api/v1/auth/users/{ops}", json={"global_role": "admin"})
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------- #
# I8 — clone_from fills only omitted fields                                    #
# --------------------------------------------------------------------------- #
async def test_clone_from_fills_only_omitted_fields(client):
    c, _, _ = client
    await _bootstrap_admin(c)
    # Body carries edited scopes + ceiling: those win over the source role.
    r = await c.post(
        "/api/v1/rbac/roles",
        json={
            "name": "viewer-plus",
            "display_name": "Viewer plus",
            "clone_from": "viewer",
            "scopes": ["write"],
            "ceiling_actions": ["search_metadata", "download"],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["scopes"] == ["read", "write"]
    assert r.json()["ceiling_actions"] == ["download", "search_metadata"]
    # Body omits both: the source role's permissions are copied.
    viewer = {x["name"]: x for x in (await c.get("/api/v1/rbac/roles")).json()}["viewer"]
    r = await c.post(
        "/api/v1/rbac/roles",
        json={"name": "viewer-copy", "display_name": "Copy", "clone_from": "viewer"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["scopes"] == viewer["scopes"]
    assert r.json()["ceiling_actions"] == viewer["ceiling_actions"]
    # Body sets only scopes: the ceiling still comes from the source.
    r = await c.post(
        "/api/v1/rbac/roles",
        json={
            "name": "viewer-w",
            "display_name": "W",
            "clone_from": "viewer",
            "scopes": ["read", "write"],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["scopes"] == ["read", "write"]
    assert r.json()["ceiling_actions"] == viewer["ceiling_actions"]


# --------------------------------------------------------------------------- #
# M11 — role in use                                                            #
# --------------------------------------------------------------------------- #
async def test_role_delete_in_use_is_structured_409(client):
    c, _, _ = client
    await _bootstrap_admin(c)
    r = await c.post("/api/v1/rbac/roles", json={"name": "curator", "display_name": "Curator"})
    assert r.status_code == 201, r.text
    await _create_user(c, "cara", "curator")
    r = await c.delete("/api/v1/rbac/roles/curator")
    assert r.status_code == 409 and _code(r) == "role_in_use", r.text
    assert r.json()["detail"]["users"] == 1 and r.json()["detail"]["message"]


# --------------------------------------------------------------------------- #
# I9 — API-key scope implication                                               #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "given,stored",
    [
        (["write"], ["read", "write"]),
        (["admin"], ["read", "write", "admin"]),
        (["read"], ["read"]),
        (["write", "read"], ["read", "write"]),
    ],
)
def test_mint_request_expands_scopes(given, stored):
    import uuid

    from filearr.api.api_keys import MintRequest

    m = MintRequest(name="k", scopes=given, service_account_id=uuid.uuid4())
    assert m.scopes == stored


async def test_legacy_write_only_key_can_read(client):
    c, maker, _ = client
    full, prefix, key_hash = generate_key()
    async with maker() as s:
        s.add(ApiKey(name="legacy", prefix=prefix, key_hash=key_hash, scopes=["write"]))
        await s.commit()
    hdr = {"Authorization": f"Bearer {full}"}
    assert (await c.get("/api/v1/libraries", headers=hdr)).status_code == 200
    assert (await c.get("/api/v1/auth/users", headers=hdr)).status_code == 403


async def test_llm_key_still_refused_on_main_api(client):
    c, maker, _ = client
    full, prefix, key_hash = generate_key()
    async with maker() as s:
        s.add(
            ApiKey(
                name="llm", prefix=prefix, key_hash=key_hash, scopes=["admin"], llm_role="reader"
            )
        )
        await s.commit()
    r = await c.get("/api/v1/libraries", headers={"Authorization": f"Bearer {full}"})
    assert r.status_code == 403


# --------------------------------------------------------------------------- #
# I13 — audit event-type vocabulary                                            #
# --------------------------------------------------------------------------- #
async def test_audit_event_types_served_sorted(client):
    c, _, _ = client
    await _bootstrap_admin(c)
    r = await c.get("/api/v1/audit/event-types")
    assert r.status_code == 200, r.text
    types = r.json()["event_types"]
    assert types == sorted(types)
    expected = {
        v
        for k, v in vars(audit).items()
        if k.isupper() and not k.startswith("_") and isinstance(v, str)
    }
    assert set(types) == expected
    for t in (
        "auth_config_changed",
        "profile_updated",
        "role_created",
        "LLM_TOOL_CALL",
        "agent_config_version_published",
        "service_account_created",
    ):
        assert t in types
    assert set(types) == set(audit.EVENT_TYPES)


async def test_audit_event_types_requires_admin(client):
    c, _, _ = client
    await _bootstrap_admin(c)
    await _create_user(c, "vic", "viewer")
    await _login(c, "vic", "vic-pw-1234")
    assert (await c.get("/api/v1/audit/event-types")).status_code == 403


# --------------------------------------------------------------------------- #
# I15 — /system/logs admin; /system/about filtered for non-admins              #
# --------------------------------------------------------------------------- #
async def test_system_logs_requires_admin(client):
    c, _, _ = client
    await _bootstrap_admin(c)
    assert (await c.get("/api/v1/system/logs")).status_code == 200
    await _create_user(c, "ed", "user")
    await _login(c, "ed", "ed-pw-1234")
    assert (await c.get("/api/v1/system/logs")).status_code == 403


def _fake_about_payload() -> dict:
    return {
        "application": {
            "app_version": "1.2.3",
            "build": {
                "id": "b",
                "commit": "abc",
                "ref": "main",
                "built_at": None,
                "source": "stamp",
            },
            "source_url": "https://example.invalid/src",
            "license": "AGPL-3.0-or-later",
            "license_url": "https://www.gnu.org/licenses/agpl-3.0.html",
            "python_version": "3.14.0",
            "python_implementation": "CPython",
            "platform": "Linux-6.1-x86_64-with-glibc2.40",
            "system": "Linux",
            "machine": "x86_64",
        },
        "python_packages": [
            {"name": "fastapi", "version": "0.139", "url": "https://x", "optional": False}
        ],
        "host_tools": [
            {
                "name": "ffprobe",
                "purpose": "p",
                "present": True,
                "version": "7.1",
                "path": "/usr/bin/ffprobe",
                "url": "https://x",
                "minimum_version": "6",
                "verdict": "ok",
                "impact": None,
            }
        ],
        "embedding": {
            "enabled": True,
            "name": "m",
            "repo": "org/m",
            "file": "f.onnx",
            "dimensions": 384,
            "cache_dir": "/data/hf",
            "downloaded": True,
            "revision": "r",
            "size": 1,
            "downloaded_at": None,
            "path": "/data/hf/models--org--m/snapshots/r/f.onnx",
            "model_url": "https://huggingface.co/org/m",
        },
    }


@pytest.fixture
def fake_about(monkeypatch):
    from filearr import about, keyguard

    monkeypatch.setattr(about, "sync_sections", lambda build: _fake_about_payload())

    async def _services(_s):
        return [
            {
                "name": "Meilisearch",
                "version": None,
                "detail": None,
                "url": "https://m",
                "error": "unreachable — ConnectError: meili.internal:7700 refused",
            },
            {
                "name": "PostgreSQL",
                "version": "18.4",
                "detail": "PostgreSQL 18.4",
                "url": "https://p",
                "error": None,
            },
        ]

    async def _fleet(_s):
        return {"total": 2, "versions": [{"version": "0.4.1", "count": 2}], "error": None}

    async def _keys(_s):
        return {"secret_key": {"state": "match", "recorded": "deadbeef"}}

    monkeypatch.setattr(about, "services_section", _services)
    monkeypatch.setattr(about, "agent_fleet", _fleet)
    monkeypatch.setattr(keyguard, "check_all", _keys)


async def test_about_full_for_admin(client, fake_about):
    c, _, _ = client
    await _bootstrap_admin(c)
    body = (await c.get("/api/v1/system/about")).json()
    app = body["application"]
    assert app["platform"] and app["machine"] and app["key_fingerprints"]
    assert body["agents"]["total"] == 2
    assert body["host_tools"][0]["path"] == "/usr/bin/ffprobe"
    assert body["embedding"]["path"] and body["embedding"]["cache_dir"]
    assert "meili.internal" in body["services"][0]["error"]


async def test_about_drops_host_and_agent_fields_for_non_admin(client, fake_about):
    c, _, _ = client
    await _bootstrap_admin(c)
    await _create_user(c, "vic", "viewer")
    await _login(c, "vic", "vic-pw-1234")
    r = await c.get("/api/v1/system/about")
    assert r.status_code == 200, r.text
    body = r.json()
    app = body["application"]
    for dropped in ("platform", "system", "machine", "key_fingerprints"):
        assert dropped not in app, dropped
    # Version / licence / source survive.
    assert app["app_version"] == "1.2.3" and app["license"] == "AGPL-3.0-or-later"
    assert app["source_url"] and app["build"]["commit"] == "abc"
    assert body["agents"] is None
    assert "path" not in body["host_tools"][0]
    assert body["host_tools"][0]["version"] == "7.1"
    assert "path" not in body["embedding"] and "cache_dir" not in body["embedding"]
    meili, pg = body["services"]
    assert meili["error"] == "unreachable" and pg["version"] == "18.4"
    assert body["python_packages"][0]["version"] == "0.139"


async def test_mutual_demotion_serialises_without_deadlock(client):
    """Two admins demoting each other concurrently: the guard locks the whole
    candidate set (target included) in id order, so the second transaction
    queues behind the first and gets 409 ``last_admin`` — never a deadlock 500
    (1a review follow-up)."""
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy.exc import DBAPIError

    from filearr import admin_guard
    from filearr.models import Principal

    c, maker, _ = client
    a_id = await _bootstrap_admin(c)
    b_id = await _create_user(c, "second", "admin")
    a_guarded = asyncio.Event()
    b_guarded = asyncio.Event()

    async def demote(pid, mine: asyncio.Event, other: asyncio.Event, first: bool):
        async with maker() as s:
            p = await s.get(Principal, pid)
            if not first:
                await mine.wait()  # start B's guard only once A holds its locks
            try:
                await asyncio.wait_for(
                    admin_guard.ensure_admin_remains_for_principal(s, p, new_role="viewer"),
                    timeout=10,
                )
            finally:
                other.set()
            if first:
                await asyncio.sleep(0.3)  # give B time to reach its lock wait
            p.global_role = "viewer"
            await s.commit()
            return "ok"

    results = await asyncio.gather(
        demote(a_id, b_guarded, a_guarded, True),
        demote(b_id, a_guarded, b_guarded, False),
        return_exceptions=True,
    )
    assert not any(isinstance(r, DBAPIError) for r in results), results
    assert results[0] == "ok", results
    assert isinstance(results[1], HTTPException) and results[1].status_code == 409, results
    assert results[1].detail["code"] == "last_admin"


# --------------------------------------------------------------------------- #
# M5 — Origin check on cookie-authenticated mutations                          #
# --------------------------------------------------------------------------- #
async def test_cookie_mutation_with_foreign_origin_is_refused(client):
    c, _, _ = client
    me = await _bootstrap_admin(c)
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 403 and _code(r) == "origin_mismatch", r.text
    # Missing BOTH Origin and Referer on a cookie mutation is refused too.
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"display_name": "x"}, headers=NO_ORIGIN)
    assert r.status_code == 403 and _code(r) == "origin_mismatch", r.text
    # A matching Referer stands in for a missing Origin.
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={**NO_ORIGIN, "Referer": "http://t/admin#users"},
    )
    assert r.status_code == 200, r.text
    # Same-origin (the conftest default) passes.
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"display_name": "y"})
    assert r.status_code == 200, r.text
    # Safe methods are never checked.
    r = await c.get("/api/v1/auth/me", headers={"Origin": "http://evil.example"})
    assert r.status_code == 200


async def test_origin_check_honours_forwarded_host_and_allow_list(client, monkeypatch):
    c, _, settings = client
    me = await _bootstrap_admin(c)
    # Behind the TLS front: the browser's origin is the PUBLIC https host.
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={
            "Origin": "https://filearr.example",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "filearr.example",
        },
    )
    assert r.status_code == 200, r.text
    # Explicit default port normalises away.
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={"Origin": "http://t:80"},
    )
    assert r.status_code == 200, r.text
    # An operator-listed embedding origin is accepted.
    monkeypatch.setattr(settings, "allowed_origins", "https://portal.example, http://other:8080")
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={"Origin": "https://portal.example"},
    )
    assert r.status_code == 200, r.text
    r = await c.patch(
        f"/api/v1/auth/users/{me}",
        json={"display_name": "x"},
        headers={"Origin": "http://other:8081"},
    )
    assert r.status_code == 403 and _code(r) == "origin_mismatch"


async def test_bearer_requests_are_exempt(client):
    c, maker, _ = client
    await _bootstrap_admin(c)
    full, prefix, key_hash = generate_key()
    async with maker() as s:
        s.add(ApiKey(name="ci", prefix=prefix, key_hash=key_hash, scopes=["admin"]))
        await s.commit()
    # Even with the session cookie in the jar, a Bearer request is exempt.
    r = await c.post(
        "/api/v1/rbac/roles",
        json={"name": "fromkey", "display_name": "K"},
        headers={"Authorization": f"Bearer {full}", "Origin": "http://evil.example"},
    )
    assert r.status_code == 201, r.text


async def test_empty_bearer_is_not_exempt(client):
    """``Authorization: Bearer `` with no token is not a Bearer credential
    (mirrors fastapi's get_authorization_scheme_param): the session cookie then
    authenticates, so the Origin check must still apply (1a review follow-up)."""
    c, _, _ = client
    me = await _bootstrap_admin(c)
    for authz in ("Bearer ", "Bearer", "bearer   "):
        r = await c.patch(
            f"/api/v1/auth/users/{me}",
            json={"display_name": "x"},
            headers={"Authorization": authz, "Origin": "http://evil.example"},
        )
        assert r.status_code == 403 and _code(r) == "origin_mismatch", (authz, r.text)


async def test_origin_check_honours_public_base_url(client, monkeypatch):
    """I-2: a proxy that rewrites Host and sends no X-Forwarded-* is fixed by
    FILEARR_PUBLIC_BASE_URL, and the refusal message says so."""
    from filearr import origin_check

    c, _, settings = client
    me = await _bootstrap_admin(c)
    hdrs = {"Origin": "https://files.example"}  # Host stays "t" (rewritten)
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"display_name": "x"}, headers=hdrs)
    assert r.status_code == 403 and _code(r) == "origin_mismatch"
    assert "FILEARR_PUBLIC_BASE_URL" in r.json()["detail"]["message"]
    assert "FILEARR_PUBLIC_BASE_URL" in origin_check.MESSAGE
    monkeypatch.setattr(settings, "public_base_url", "https://files.example/")
    r = await c.patch(f"/api/v1/auth/users/{me}", json={"display_name": "x"}, headers=hdrs)
    assert r.status_code == 200, r.text


async def test_login_csrf_checked_only_when_origin_present(client):
    c, _, _ = client
    r = await c.post(
        "/api/v1/auth/bootstrap",
        json={"username": "admin", "password": "admin-pw-123"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 403 and _code(r) == "origin_mismatch", r.text
    r = await c.post(
        "/api/v1/auth/bootstrap",
        json={"username": "admin", "password": "admin-pw-123"},
        headers=NO_ORIGIN,
    )
    assert r.status_code == 201, r.text
    r = await c.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin-pw-123"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 403 and _code(r) == "origin_mismatch", r.text
    # A script/CLI login without Origin is fine (no cookie to ride yet).
    await _login(c, "admin", "admin-pw-123", **NO_ORIGIN)


async def test_auth_disabled_skips_origin_check(client):
    c, _, settings = client
    settings.auth_enabled = False
    c.cookies.set(settings.session_cookie_name, "stale")
    r = await c.post(
        "/api/v1/rbac/roles",
        json={"name": "open", "display_name": "O"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 201, r.text


@pytest.mark.parametrize(
    "origin,expected",
    [
        ("http://t", "http://t"),
        ("http://T:80", "http://t"),
        ("https://x.example:443", "https://x.example"),
        ("https://x.example:8443", "https://x.example:8443"),
        ("http://t/path?q=1", "http://t"),
        ("null", None),
        ("", None),
        ("javascript:alert(1)", None),
    ],
)
def test_normalise_origin(origin, expected):
    from filearr.origin_check import normalise_origin

    assert normalise_origin(origin) == expected


# --------------------------------------------------------------------------- #
# I28 — single API process                                                     #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "env,argv,expected",
    [
        ({}, ["uvicorn", "filearr.main:app"], 1),
        ({"WEB_CONCURRENCY": "4"}, ["uvicorn"], 4),
        ({}, ["uvicorn", "filearr.main:app", "--workers", "3"], 3),
        ({}, ["uvicorn", "filearr.main:app", "--workers=2"], 2),
        ({"WEB_CONCURRENCY": "junk"}, ["uvicorn"], 1),
    ],
)
def test_configured_worker_count(env, argv, expected):
    from filearr.main import configured_worker_count

    assert configured_worker_count(env, argv) == expected


def test_multi_worker_logs_error(caplog):
    from filearr.main import check_single_process

    with caplog.at_level(logging.ERROR, logger="filearr.main"):
        check_single_process({"WEB_CONCURRENCY": "2"}, ["uvicorn"])
    assert any(r.levelno == logging.ERROR and "single" in r.getMessage() for r in caplog.records)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="filearr.main"):
        check_single_process({}, ["uvicorn"])
    assert not caplog.records
