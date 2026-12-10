"""P6-T5 — OIDC SSO (Authlib RP).

A network-free **mock IdP**: a locally-generated RSA key + its JWKS + hand-signed
ID tokens stand in for a real provider, so the full flow (state/nonce/PKCE, code
exchange, ID-token validation, JIT provisioning, role + group sync, session mint)
is exercised without a container or a socket. Tamper cases (bad signature, wrong
aud, expired, replayed state, nonce mismatch, at_hash mismatch — the
CVE-2026-28498 fail-open class) all assert fail-closed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from alembic.config import Config
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import authx, oidc
from filearr import db as db_mod
from filearr.authx import AuthResult
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import Principal, PrincipalGroup, PrincipalGroupMember, User

BACKEND_DIR = Path(__file__).resolve().parent.parent
ISSUER = "https://idp.test"
CLIENT_ID = "filearr-client"


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


# --------------------------------------------------------------------------- #
# Mock IdP: key, JWKS, token minting                                          #
# --------------------------------------------------------------------------- #
_KEY = RSAKey.generate_key(2048)
_KID = "mock-kid-1"
_PUB = {**_KEY.as_dict(private=False), "kid": _KID}
_JWKS = {"keys": [_PUB]}
_ATTACKER_KEY = RSAKey.generate_key(2048)


def _at_hash(access_token: str, alg: str = "RS256") -> str:
    digest = hashlib.sha256(access_token.encode()).digest()
    return base64.urlsafe_b64encode(digest[: len(digest) // 2]).rstrip(b"=").decode()


def mint_id_token(
    *,
    nonce: str,
    sub: str = "sub-123",
    aud: str | list[str] = CLIENT_ID,
    iss: str = ISSUER,
    access_token: str | None = "access-tok",
    at_hash: str | None = "__auto__",
    exp_delta: int = 300,
    iat_delta: int = 0,
    nbf_delta: int | None = None,
    extra: dict | None = None,
    key=_KEY,
) -> str:
    now = int(time.time())
    payload = {
        "iss": iss,
        "sub": sub,
        "aud": aud,
        "exp": now + exp_delta,
        "iat": now + iat_delta,
        "nonce": nonce,
    }
    if nbf_delta is not None:
        payload["nbf"] = now + nbf_delta
    if access_token is not None and at_hash == "__auto__":
        payload["at_hash"] = _at_hash(access_token)
    elif at_hash not in (None, "__auto__"):
        payload["at_hash"] = at_hash
    if extra:
        payload.update(extra)
    return jose_jwt.encode({"alg": "RS256", "kid": _KID}, payload, key)


def _config(**overrides) -> oidc.OidcConfig:
    base = dict(
        issuer=ISSUER,
        client_id=CLIENT_ID,
        client_secret="shh",
        scopes=("openid", "profile", "email"),
        redirect_uri=None,
        role_claim=None,
        role_map={},
        default_role="viewer",
        auto_provision=True,
        username_claim="preferred_username",
        link_by_email=False,
        group_claim=None,
        state_ttl_minutes=10,
        http_timeout_s=5.0,
        discovery_max_bytes=1_000_000,
        metadata_cache_seconds=3600,
    )
    base.update(overrides)
    return oidc.OidcConfig(**base)


def _credentials(id_token: str, *, nonce: str, access_token: str = "access-tok") -> dict:
    return {
        "id_token": id_token,
        "access_token": access_token,
        "nonce": nonce,
        "jwks": _JWKS,
        "signing_algs": ["RS256"],
    }


# --------------------------------------------------------------------------- #
# Pure: ID-token validation + tamper cases                                    #
# --------------------------------------------------------------------------- #
def test_authenticate_valid_returns_authresult():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", extra={"email": "a@b.com", "preferred_username": "alice"})
    res = p.authenticate(_credentials(tok, nonce="n1"))
    assert isinstance(res, AuthResult)
    assert res.external_subject == "sub-123"
    assert res.session_hint["issuer"] == ISSUER
    assert res.session_hint["email"] == "a@b.com"
    assert res.session_hint["role"] == "viewer"  # default


def test_authenticate_bad_signature_rejected():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", key=_ATTACKER_KEY)  # signed by wrong key
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_wrong_aud_rejected():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", aud="someone-else")
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_wrong_issuer_rejected():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", iss="https://evil.test")
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_expired_rejected():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", exp_delta=-1000)
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_nonce_mismatch_rejected():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="the-real-nonce")
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="a-different-nonce"))


def test_authenticate_at_hash_tamper_rejected():
    # CVE-2026-28498 fail-open regression: an ID token whose at_hash does not bind
    # the presented access token MUST be rejected.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", at_hash=_at_hash("a-totally-different-token"))
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1", access_token="access-tok"))


def test_authenticate_missing_at_hash_with_access_token_rejected():
    # Fail-closed: an access token was issued but the binding claim is absent.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", at_hash=None)
    with pytest.raises(oidc.OIDCError) as ei:
        p.authenticate(_credentials(tok, nonce="n1", access_token="access-tok"))
    assert ei.value.reason == "missing_at_hash"


def test_authenticate_alg_none_rejected():
    # An unsigned ('none') token must never be accepted. Hand-assembled, because
    # joserfc deliberately refuses to MINT one (no key material) — the attacker
    # has no such scruples, so the decode side is what must say no.
    now = int(time.time())

    def seg(d: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    tok = (
        seg({"alg": "none", "typ": "JWT"})
        + "."
        + seg(
            {
                "iss": ISSUER,
                "sub": "x",
                "aud": CLIENT_ID,
                "exp": now + 300,
                "iat": now,
                "nonce": "n1",
            }
        )
        + "."
    )
    p = oidc.OIDCProvider(_config())
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1", access_token=""))


# --------------------------------------------------------------------------- #
# azp (authorized party) — OIDC Core §2 / §3.1.3.7 step 4-5                    #
#                                                                             #
# Added 2026-08-14 as the roadmap §26 (authlib -> joserfc) migration gate.     #
# These pin the multi-audience semantics that the ID-token validator MUST      #
# enforce: an ID token whose ``aud`` lists several parties is only ours if     #
# ``azp`` names us as the authorized party.                                    #
# --------------------------------------------------------------------------- #
def test_authenticate_multi_aud_with_correct_azp_accepted():
    # aud = [us, someone-else] + azp = us  =>  the token IS ours. Accept.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", aud=[CLIENT_ID, "other-rp"], extra={"azp": CLIENT_ID})
    res = p.authenticate(_credentials(tok, nonce="n1"))
    assert res.external_subject == "sub-123"


def test_authenticate_multi_aud_with_wrong_azp_rejected():
    # aud lists us, but the token was AUTHORIZED FOR another RP: not ours.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", aud=[CLIENT_ID, "other-rp"], extra={"azp": "other-rp"})
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_multi_aud_without_azp_rejected():
    # Multiple audiences and no azp at all => the authorized party is unknown.
    # Fail closed (OIDC Core §3.1.3.7 step 4: azp is required in this case).
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", aud=[CLIENT_ID, "other-rp"])
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_single_aud_with_wrong_azp_rejected():
    # OIDC Core §2: "If present, [azp] MUST contain the OAuth 2.0 Client ID of
    # this party" — unconditionally, single audience included.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", extra={"azp": "other-rp"})
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_single_aud_with_matching_azp_accepted():
    # azp MAY be included even when it equals the sole audience.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", extra={"azp": CLIENT_ID})
    assert p.authenticate(_credentials(tok, nonce="n1")).external_subject == "sub-123"


# --------------------------------------------------------------------------- #
# Clock-skew leeway bounds (120 s) — exp / iat / nbf                          #
# --------------------------------------------------------------------------- #
def test_authenticate_iat_in_future_within_leeway_accepted():
    # A fast IdP clock (+60 s) is inside the 120 s skew allowance.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", iat_delta=60)
    assert p.authenticate(_credentials(tok, nonce="n1")).external_subject == "sub-123"


def test_authenticate_iat_beyond_leeway_rejected():
    # Issued 10 minutes in the future: beyond any plausible skew => reject.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", iat_delta=600)
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_exp_within_leeway_accepted():
    # Expired 60 s ago but inside the 120 s allowance => still accepted.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", exp_delta=-60)
    assert p.authenticate(_credentials(tok, nonce="n1")).external_subject == "sub-123"


def test_authenticate_nbf_in_future_rejected():
    # not-before beyond the leeway: the token is not yet valid.
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", nbf_delta=600)
    with pytest.raises(oidc.OIDCError):
        p.authenticate(_credentials(tok, nonce="n1"))


def test_authenticate_nbf_within_leeway_accepted():
    p = oidc.OIDCProvider(_config())
    tok = mint_id_token(nonce="n1", nbf_delta=60)
    assert p.authenticate(_credentials(tok, nonce="n1")).external_subject == "sub-123"


# --------------------------------------------------------------------------- #
# Pure: role mapping, group extraction, PKCE, URL safety, config parsing      #
# --------------------------------------------------------------------------- #
def test_role_map_highest_privilege_wins():
    p = oidc.OIDCProvider(
        _config(role_claim="groups", role_map={"admins": "admin", "staff": "user"})
    )
    assert p.resolve_role({"groups": ["staff", "admins"]}) == "admin"
    assert p.resolve_role({"groups": ["staff"]}) == "user"


def test_role_map_default_when_unmapped():
    p = oidc.OIDCProvider(
        _config(role_claim="groups", role_map={"admins": "admin"}, default_role="viewer")
    )
    assert p.resolve_role({"groups": ["nobody"]}) == "viewer"


def test_role_refuse_when_unmapped_and_empty_default():
    # Fail-closed refuse mode: empty default_role + no match => None (refuse).
    p = oidc.OIDCProvider(
        _config(role_claim="groups", role_map={"admins": "admin"}, default_role="")
    )
    assert p.resolve_role({"groups": ["nobody"]}) is None


def test_authenticate_refuses_when_role_none():
    p = oidc.OIDCProvider(
        _config(role_claim="groups", role_map={"admins": "admin"}, default_role="")
    )
    tok = mint_id_token(nonce="n1", extra={"groups": ["nobody"]})
    with pytest.raises(oidc.OIDCError) as ei:
        p.authenticate(_credentials(tok, nonce="n1"))
    assert ei.value.reason == "no_role"


def test_resolve_groups_extracts_claim():
    p = oidc.OIDCProvider(_config(group_claim="groups"))
    assert p.resolve_groups({"groups": ["a", "b"]}) == ("a", "b")
    assert p.resolve_groups({"groups": "solo"}) == ("solo",)
    assert p.resolve_groups({}) == ()
    assert oidc.OIDCProvider(_config()).resolve_groups({"groups": ["a"]}) == ()


def test_pkce_s256_challenge_matches_verifier():
    verifier, challenge = oidc.generate_pkce()
    expect = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert challenge == expect


def test_require_safe_url():
    oidc._require_safe_url("https://ok.test/x")
    oidc._require_safe_url("http://localhost:8080/x")
    oidc._require_safe_url("http://127.0.0.1/x")
    with pytest.raises(oidc.OIDCError):
        oidc._require_safe_url("http://evil.test/x")


def test_config_parsing_helpers():
    get_settings.cache_clear()
    s = get_settings()
    s.oidc_scopes = "profile email"
    assert "openid" in s.oidc_scope_list
    # Since 2026-08-19 any role NAME parses (custom roles are valid targets;
    # existence is checked at login against the registry) — only malformed
    # pairs and non-slug names are dropped.
    s.oidc_role_map = "admins:admin, editors:user , bad:notarole,noColon,ugly:Not A Role"
    assert s.oidc_role_map_parsed == {"admins": "admin", "editors": "user", "bad": "notarole"}
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# DB fixtures                                                                  #
# --------------------------------------------------------------------------- #
@pytest.fixture
async def db_maker(pg_uri):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM security_events"))
        await conn.execute(text("DELETE FROM auth_rate_limits"))
        await conn.execute(text("DELETE FROM oidc_login_states"))
        await conn.execute(text("DELETE FROM principal_group_members"))
        await conn.execute(text("DELETE FROM principal_groups"))
        await conn.execute(text("DELETE FROM sessions"))
        await conn.execute(text("DELETE FROM users"))
        await conn.execute(text("DELETE FROM principals"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    await engine.dispose()


@pytest.fixture
def oidc_settings():
    """A settings object with OIDC enabled + configured, restored after."""
    get_settings.cache_clear()
    s = get_settings()
    s.auth_enabled = True
    s.oidc_enabled = True
    s.oidc_issuer = ISSUER
    s.oidc_client_id = CLIENT_ID
    s.oidc_client_secret = "shh"
    s.oidc_scopes = "openid profile email"
    s.oidc_role_claim = None
    s.oidc_role_map = ""
    s.oidc_default_role = "viewer"
    s.oidc_auto_provision = True
    s.oidc_link_by_email = False
    s.oidc_group_claim = None
    yield s
    get_settings.cache_clear()


async def _provision(maker, auth_result):
    async with maker() as s:
        res = await oidc.provision_principal(s, auth_result)
        await s.commit()
        return res


def _authresult(
    sub="sub-123", role="viewer", email="", groups=(), verified=False, username="alice"
):
    return AuthResult(
        external_subject=sub,
        external_groups=tuple(groups),
        session_hint={
            "issuer": ISSUER,
            "role": role,
            "email": email,
            "email_verified": "true" if verified else "false",
            "preferred_username": username,
            "name": "",
        },
    )


# --------------------------------------------------------------------------- #
# Provisioning / linking / role + group sync                                  #
# --------------------------------------------------------------------------- #
async def test_jit_provision_creates_sso_only_user(db_maker, oidc_settings):
    await _provision(db_maker, _authresult(role="user", email="a@b.com", username="alice"))
    async with db_maker() as s:
        u = (
            await s.execute(
                text(
                    "SELECT username, password_hash, auth_provider, "
                    "external_issuer, external_subject FROM users"
                )
            )
        ).one()
    assert u[0] == "alice"
    assert u[1] is None  # SSO-only: NO password hash
    assert u[2] == "oidc"
    assert u[3] == ISSUER and u[4] == "sub-123"
    # And the SSO-only account cannot log in locally (password rejected).
    async with db_maker() as s:
        assert await authx.authenticate_local(s, "alice", "anything") is None


async def test_jit_username_collision_suffix(db_maker, oidc_settings):
    # Seed a local "alice"; the OIDC user must get "alice1".
    async with db_maker() as s:
        p = Principal(kind="user", global_role="viewer")
        s.add(p)
        await s.flush()
        s.add(User(principal_id=p.id, username="alice", password_hash="x", auth_provider="local"))
        await s.commit()
    await _provision(db_maker, _authresult(username="alice"))
    async with db_maker() as s:
        names = sorted(r[0] for r in (await s.execute(text("SELECT username FROM users"))).all())
    assert names == ["alice", "alice1"]


async def test_login_role_never_demotes_the_last_admin(db_maker, oidc_settings):
    """I-4: the claim → role map re-applied at login must not demote the sole
    enabled admin (a mapping typo would lock the instance out)."""
    await _provision(db_maker, _authresult(role="admin"))
    r2 = await _provision(db_maker, _authresult(role="viewer"))
    assert r2.role_changed is False
    assert r2.role_demotion_refused == {"from_role": "admin", "to_role": "viewer"}
    async with db_maker() as s:
        role = (await s.execute(text("SELECT global_role FROM principals"))).scalar_one()
    assert role == "admin"


async def test_login_role_demotes_admin_when_another_admin_remains(db_maker, oidc_settings):
    async with db_maker() as s:
        s.add(Principal(kind="user", global_role="admin"))
        await s.commit()
    r1 = await _provision(db_maker, _authresult(role="admin"))
    r2 = await _provision(db_maker, _authresult(role="viewer"))
    assert r2.role_changed is True and r2.role_demotion_refused is None
    async with db_maker() as s:
        role = (
            await s.execute(
                text("SELECT global_role FROM principals WHERE id = :i"),
                {"i": r1.principal_id},
            )
        ).scalar_one()
    assert role == "viewer"


async def test_existing_identity_role_updates_on_next_login(db_maker, oidc_settings):
    r1 = await _provision(db_maker, _authresult(role="viewer"))
    r2 = await _provision(db_maker, _authresult(role="admin"))
    assert r1.principal_id == r2.principal_id  # same identity, no duplicate
    assert r2.role_changed is True
    async with db_maker() as s:
        role = (await s.execute(text("SELECT global_role FROM principals"))).scalar_one()
    assert role == "admin"
    async with db_maker() as s:
        n = (await s.execute(text("SELECT count(*) FROM users"))).scalar_one()
    assert n == 1


async def test_no_auto_provision_refuses(db_maker, oidc_settings):
    oidc_settings.oidc_auto_provision = False
    with pytest.raises(oidc.OIDCError) as ei:
        await _provision(db_maker, _authresult())
    assert ei.value.reason == "no_account"


async def test_link_by_email_default_off_creates_new_account(db_maker, oidc_settings):
    # A local account with the same email must NOT be hijacked when linking is off.
    async with db_maker() as s:
        p = Principal(kind="user", global_role="admin")
        s.add(p)
        await s.flush()
        s.add(User(principal_id=p.id, username="bob", email="bob@b.com",
                   password_hash="x", auth_provider="local"))
        await s.commit()
    await _provision(
        db_maker,
        _authresult(sub="sub-bob", email="bob@b.com", verified=True, username="bob"),
    )
    async with db_maker() as s:
        rows = (
            await s.execute(
                text("SELECT username, auth_provider FROM users ORDER BY username")
            )
        ).all()
    # Two distinct accounts — the local 'bob' untouched, a new 'bob1' SSO account.
    assert ("bob", "local") in rows
    assert any(prov == "oidc" for _, prov in rows)


async def test_link_by_email_on_links_verified_match(db_maker, oidc_settings):
    oidc_settings.oidc_link_by_email = True
    async with db_maker() as s:
        p = Principal(kind="user", global_role="user")
        s.add(p)
        await s.flush()
        s.add(User(principal_id=p.id, username="carol", email="carol@b.com",
                   password_hash="x", auth_provider="local"))
        await s.commit()
    await _provision(
        db_maker,
        _authresult(sub="sub-carol", email="carol@b.com", verified=True, username="carol"),
    )
    async with db_maker() as s:
        rows = (
            await s.execute(
                text("SELECT username, auth_provider, external_subject FROM users")
            )
        ).all()
    assert len(rows) == 1  # linked, not duplicated
    assert rows[0][1] == "oidc" and rows[0][2] == "sub-carol"


async def test_group_sync_adds_and_removes_oidc_groups(db_maker, oidc_settings):
    async with db_maker() as s:
        g_oidc = PrincipalGroup(name="editors", source="oidc")
        g_local = PrincipalGroup(name="localteam", source="local")
        s.add_all([g_oidc, g_local])
        await s.commit()
        gid_oidc, gid_local = g_oidc.id, g_local.id
    # First login: member of both editors (idp) + a manual local group.
    res = await _provision(db_maker, _authresult(groups=("editors",)))
    pid = res.principal_id
    async with db_maker() as s:
        s.add(PrincipalGroupMember(principal_id=pid, group_id=gid_local))
        await s.commit()
    async with db_maker() as s:
        rows = (
            await s.execute(text("SELECT group_id FROM principal_group_members"))
        ).all()
        members = {r[0] for r in rows}
    assert gid_oidc in members and gid_local in members
    # Second login WITHOUT editors: the source='oidc' group is removed, the manual
    # source='local' membership is preserved.
    await _provision(db_maker, _authresult(groups=()))
    async with db_maker() as s:
        rows = (
            await s.execute(text("SELECT group_id FROM principal_group_members"))
        ).all()
        members = {r[0] for r in rows}
    assert gid_oidc not in members and gid_local in members


async def test_disabled_principal_refused(db_maker, oidc_settings):
    await _provision(db_maker, _authresult())
    async with db_maker() as s:
        await s.execute(text("UPDATE principals SET disabled_at = now()"))
        await s.commit()
    with pytest.raises(oidc.OIDCError) as ei:
        await _provision(db_maker, _authresult())
    assert ei.value.reason == "disabled"


# --------------------------------------------------------------------------- #
# Endpoint flow (httpx ASGI, network monkeypatched)                           #
# --------------------------------------------------------------------------- #
DISCOVERY = {
    "issuer": ISSUER,
    "authorization_endpoint": f"{ISSUER}/authorize",
    "token_endpoint": f"{ISSUER}/token",
    "jwks_uri": f"{ISSUER}/jwks",
    "id_token_signing_alg_values_supported": ["RS256"],
}


@pytest.fixture
async def client(db_maker, oidc_settings, monkeypatch):
    monkeypatch.setattr(db_mod, "SessionLocal", maker := db_maker)
    oidc.clear_caches()

    async def _fake_metadata(cfg):
        return DISCOVERY

    async def _fake_jwks(cfg, uri):
        return _JWKS

    monkeypatch.setattr(oidc, "fetch_metadata", _fake_metadata)
    monkeypatch.setattr(oidc, "fetch_jwks", _fake_jwks)

    app = create_app()

    async def _test_session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _test_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c, monkeypatch
    app.dependency_overrides.clear()


async def test_status_reports_oidc_enabled(client):
    c, _ = client
    r = await c.get("/api/v1/auth/status")
    assert r.status_code == 200
    assert r.json()["oidc_enabled"] is True


async def test_login_redirects_to_idp_with_pkce(client, db_maker):
    c, _ = client
    r = await c.get("/api/v1/auth/oidc/login")
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith(f"{ISSUER}/authorize?")
    q = parse_qs(urlsplit(loc).query)
    assert q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["client_id"] == [CLIENT_ID]
    assert "state" in q and "nonce" in q and "code_challenge" in q
    # A single-use login-state row was persisted.
    async with db_maker() as s:
        n = (await s.execute(text("SELECT count(*) FROM oidc_login_states"))).scalar_one()
    assert n == 1


async def _start_login(c):
    r = await c.get("/api/v1/auth/oidc/login")
    q = parse_qs(urlsplit(r.headers["location"]).query)
    return q["state"][0], q["nonce"][0]


async def test_callback_full_flow_mints_session(client, db_maker):
    c, monkeypatch = client
    state, nonce = await _start_login(c)
    id_token = mint_id_token(nonce=nonce, extra={"preferred_username": "eve", "email": "eve@b.com"})

    async def _fake_exchange(meta, cfg, *, code, redirect_uri, code_verifier):
        return {"id_token": id_token, "access_token": "access-tok"}

    monkeypatch.setattr(oidc, "exchange_code", _fake_exchange)
    r = await c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    setc = r.headers.get("set-cookie", "").lower()
    assert "filearr_session" in setc and "httponly" in setc and "samesite=lax" in setc
    # A user + a session were created.
    async with db_maker() as s:
        assert (await s.execute(text("SELECT count(*) FROM users"))).scalar_one() == 1
        assert (await s.execute(text("SELECT count(*) FROM sessions"))).scalar_one() == 1
    # The minted cookie is a real, working session (/auth/me resolves it).
    me = await c.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["username"] == "eve"


async def test_callback_replayed_state_rejected(client):
    c, monkeypatch = client
    state, nonce = await _start_login(c)
    id_token = mint_id_token(nonce=nonce)

    async def _fake_exchange(meta, cfg, *, code, redirect_uri, code_verifier):
        return {"id_token": id_token, "access_token": "access-tok"}

    monkeypatch.setattr(oidc, "exchange_code", _fake_exchange)
    r1 = await c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r1.status_code == 303 and "sso_error" not in r1.headers["location"]
    # Replaying the now-consumed state must fail closed.
    r2 = await c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r2.status_code == 303
    assert "sso_error=bad_state" in r2.headers["location"]


async def test_callback_idp_error_param_redirects(client):
    c, _ = client
    r = await c.get("/api/v1/auth/oidc/callback?error=access_denied")
    assert r.status_code == 303
    assert "sso_error=access_denied" in r.headers["location"]


async def test_endpoints_404_when_disabled(client):
    c, monkeypatch = client
    get_settings.cache_clear()
    s = get_settings()
    s.oidc_enabled = False
    r = await c.get("/api/v1/auth/oidc/login")
    assert r.status_code == 404
    st = await c.get("/api/v1/auth/status")
    assert st.json()["oidc_enabled"] is False
    s.oidc_enabled = True


async def test_status_oidc_false_when_auth_off(client):
    c, _ = client
    get_settings.cache_clear()
    s = get_settings()
    s.auth_enabled = False
    st = await c.get("/api/v1/auth/status")
    assert st.json()["oidc_enabled"] is False  # auth off => fail closed
    s.auth_enabled = True


async def test_callback_refuses_demoting_last_admin_and_audits(client, db_maker, oidc_settings):
    c, monkeypatch = client

    async def _login():
        state, nonce = await _start_login(c)
        id_token = mint_id_token(nonce=nonce, extra={"preferred_username": "eve"})

        async def _fake_exchange(meta, cfg, *, code, redirect_uri, code_verifier):
            return {"id_token": id_token, "access_token": "access-tok"}

        monkeypatch.setattr(oidc, "exchange_code", _fake_exchange)
        r = await c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
        assert r.status_code == 303 and "sso_error" not in r.headers["location"], r.headers

    oidc_settings.oidc_default_role = "admin"
    await _login()
    oidc_settings.oidc_default_role = "viewer"  # the typo
    await _login()
    from filearr import audit

    async with db_maker() as s:
        role = (await s.execute(text("SELECT global_role FROM principals"))).scalar_one()
        rows = (
            await s.execute(
                text("SELECT details FROM security_events WHERE event_type = :t"),
                {"t": audit.ROLE_DEMOTION_REFUSED},
            )
        ).scalars().all()
    assert role == "admin"
    assert len(rows) == 1 and rows[0]["to_role"] == "viewer" and rows[0]["method"] == "oidc"


# --------------------------------------------------------------------------- #
# Fix wave: console-saved OIDC config wins at login (authconfig overlay)       #
# --------------------------------------------------------------------------- #
@pytest.fixture
async def gui_oidc(db_maker):
    """Save OIDC fields as a console (GUI) config; cleaned up afterwards (the
    app_settings table is shared across modules)."""
    from filearr import app_settings, authconfig

    app_settings.reset_for_tests()

    async def _set(**fields):
        async with db_maker() as s:
            await authconfig.set_config(s, "oidc", fields)
            await s.commit()
        app_settings.reset_for_tests()

    yield _set
    async with db_maker() as s:
        await s.execute(text("DELETE FROM app_settings"))
        await s.commit()
    app_settings.reset_for_tests()


async def test_gui_auto_provision_off_wins_over_env(db_maker, oidc_settings, gui_oidc):
    assert oidc_settings.oidc_auto_provision is True  # env says provision
    await gui_oidc(oidc_auto_provision=False)
    with pytest.raises(oidc.OIDCError) as ei:
        await _provision(db_maker, _authresult())
    assert ei.value.reason == "no_account"


async def test_gui_link_by_email_on_wins_over_env(db_maker, oidc_settings, gui_oidc):
    assert oidc_settings.oidc_link_by_email is False  # env says no linking
    await gui_oidc(oidc_link_by_email=True)
    async with db_maker() as s:
        p = Principal(kind="user", global_role="viewer")
        s.add(p)
        await s.flush()
        s.add(User(principal_id=p.id, username="bob", email="bob@b.com",
                   password_hash="x", auth_provider="local"))
        await s.commit()
    res = await _provision(
        db_maker, _authresult(sub="sub-bob", email="bob@b.com", verified=True, username="bob")
    )
    assert res.principal_id == str(p.id)  # linked, not a new bob1


async def test_gui_login_state_ttl_wins_over_env(db_maker, oidc_settings, gui_oidc):
    from datetime import UTC, datetime, timedelta

    oidc_settings.oidc_login_state_ttl_minutes = 60
    await gui_oidc(oidc_login_state_ttl_minutes=1)
    async with db_maker() as s:
        await oidc.create_login_state(
            s, state="st-ttl", nonce="n", code_verifier="v", return_to="/"
        )
        await s.execute(
            text("UPDATE oidc_login_states SET created_at = :t WHERE state = 'st-ttl'"),
            {"t": datetime.now(UTC) - timedelta(minutes=5)},
        )
        await s.commit()
    async with db_maker() as s:
        with pytest.raises(oidc.OIDCError) as ei:
            await oidc.consume_login_state(s, "st-ttl")
    assert ei.value.reason == "expired_state"
