"""GUI auth-provider configuration (2026-08-20).

Covers the config store + secret encryption + the DB-over-env overlay that every
auth reader now uses, plus the admin API (redaction, source map, secret keep/
clear) — network-free (no LDAP/OIDC server; the test actions are exercised in
the ldap/oidc suites).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import app_settings, authconfig
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def maker(pg_uri, monkeypatch):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM app_settings"))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    app_settings.reset_for_tests()
    get_settings.cache_clear()
    # A secret key must be set for secret encryption.
    monkeypatch.setattr(get_settings(), "secret_key", "test-secret-key-000000000000000000000000")
    yield Session
    # Leave no GUI auth config behind: the DB is shared across modules and a
    # stored blob (e.g. ldap_enabled=false from a verbatim round-trip) would
    # override another module's env-driven settings.
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM app_settings"))
    app_settings.reset_for_tests()
    await engine.dispose()


# --------------------------------------------------------------------------- #
# Store + overlay                                                              #
# --------------------------------------------------------------------------- #
async def test_set_and_effective_overlay(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(s, "ldap", {
            "ldap_enabled": True,
            "ldap_server": "ldaps://dc.corp:636",
            "ldap_bind_dn": "cn=svc,dc=corp",
            "ldap_bind_password": "s3cr3t",
        }, updated_by=None)
        await s.commit()

    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    # GUI values override env; the secret is decrypted back to plaintext.
    assert eff.ldap_enabled is True
    assert eff.ldap_server == "ldaps://dc.corp:636"
    assert eff.ldap_bind_password == "s3cr3t"


async def test_secret_is_encrypted_at_rest_and_redacted(maker, monkeypatch):
    from filearr import db as db_mod
    from filearr.models import AppSetting

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(
            s, "oidc",
            {"oidc_enabled": True, "oidc_issuer": "https://idp/", "oidc_client_id": "cid",
             "oidc_client_secret": "topsecret"},
            updated_by=None,
        )
        await s.commit()
        row = await s.get(AppSetting, app_settings.KEY_OIDC_CONFIG)
        stored = (row.value or {})["v"]
    # The ciphertext is NOT the plaintext.
    assert stored["oidc_client_secret"] != "topsecret"
    # The read API redacts it to a has_* flag and never returns the value.
    async with maker() as s:
        cfg = await authconfig.get_config(s, "oidc")
    assert cfg["has_oidc_client_secret"] is True
    assert "oidc_client_secret" not in cfg
    assert cfg["oidc_issuer"] == "https://idp/"
    assert cfg["_source"]["oidc_issuer"] == "gui"
    assert cfg["_source"]["oidc_enabled"] == "gui"


async def test_secret_unchanged_sentinel_keeps_stored(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(s, "ldap", {"ldap_bind_password": "orig"}, updated_by=None)
        await s.commit()
        # A later save that edits another (non-binding) field but keeps the
        # secret sentinel. (Moving ldap_server would need re-entry — I-3.)
        await authconfig.set_config(
            s, "ldap",
            {"ldap_user_base": "dc=x", "ldap_bind_password": authconfig.SECRET_UNCHANGED},
            updated_by=None,
        )
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_bind_password == "orig" and eff.ldap_user_base == "dc=x"
    # An empty string CLEARS it.
    async with maker() as s:
        await authconfig.set_config(s, "ldap", {"ldap_bind_password": ""}, updated_by=None)
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert not eff.ldap_bind_password


async def test_unknown_field_rejected(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        with pytest.raises(authconfig.AuthConfigError):
            await authconfig.set_config(s, "ldap", {"ldap_server": "x", "evil": 1}, updated_by=None)


async def test_directory_endpoint_secrets_encrypted_and_kept(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(s, "directory", {
            "ldap_directory_sync_enabled": True,
            "ldap_directories": [
                {"server": "ldaps://a:636", "bind_dn": "cn=a", "bind_password": "pa"},
            ],
        }, updated_by=None)
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    # Decrypted for the sync path.
    assert eff.ldap_directories[0]["bind_password"] == "pa"
    # Redacted in the API read.
    async with maker() as s:
        cfg = await authconfig.get_config(s, "directory")
    ep = cfg["ldap_directories"][0]
    assert "bind_password" not in ep and ep["has_bind_password"] is True
    # A resave with the per-endpoint sentinel keeps the stored password.
    async with maker() as s:
        await authconfig.set_config(s, "directory", {
            "ldap_directories": [
                {"server": "ldaps://a:636", "bind_dn": "cn=a",
                 "bind_password": authconfig.SECRET_UNCHANGED},
            ],
        }, updated_by=None)
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_directories[0]["bind_password"] == "pa"


# --------------------------------------------------------------------------- #
# API                                                                          #
# --------------------------------------------------------------------------- #
@pytest.fixture
async def api(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    app = create_app()

    async def _sess():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _sess
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c
    app.dependency_overrides.clear()


async def test_api_put_get_roundtrip_redacts_secret(api):
    r = await api.put("/api/v1/auth-config/ldap", json={
        "ldap_enabled": True, "ldap_server": "ldaps://dc:636",
        "ldap_bind_dn": "cn=svc", "ldap_bind_password": "pw",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_ldap_bind_password"] is True and "ldap_bind_password" not in body
    assert body["ldap_server"] == "ldaps://dc:636" and body["_source"]["ldap_server"] == "gui"

    r = await api.get("/api/v1/auth-config/ldap")
    assert r.json()["ldap_enabled"] is True

    # Unknown provider 404, unknown field 422.
    assert (await api.get("/api/v1/auth-config/nope")).status_code == 404
    assert (await api.put("/api/v1/auth-config/ldap", json={"bad": 1})).status_code == 422


async def test_api_oidc_test_requires_issuer(api):
    r = await api.post("/api/v1/auth-config/oidc/test", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is False and "issuer" in r.json()["error"]


# --------------------------------------------------------------------------- #
# CA certificate paste + fetch                                                 #
# --------------------------------------------------------------------------- #
def _self_signed_pem() -> str:
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "corp-root-ca")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


async def test_pem_ca_paste_validates_and_flows_to_ldapconfig(maker, monkeypatch):
    from filearr import db as db_mod
    from filearr.ldap_auth import LdapConfig

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    pem = _self_signed_pem()
    async with maker() as s:
        await authconfig.set_config(s, "ldap", {
            "ldap_enabled": True, "ldap_server": "ldaps://dc:636",
            "ldap_user_base": "dc=corp", "ldap_tls_ca_cert_pem": pem,
        }, updated_by=None)
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_tls_ca_cert_pem == pem
    # It reaches the ldap3 TLS layer via LdapConfig.tls_ca_cert_data.
    cfg = LdapConfig.from_settings(eff)
    assert cfg.tls_ca_cert_data == pem


async def test_pem_ca_paste_rejects_garbage(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        with pytest.raises(authconfig.AuthConfigError):
            await authconfig.set_config(
                s, "ldap", {"ldap_tls_ca_cert_pem": "not a certificate"}, updated_by=None
            )


def test_validate_pem_counts_certs():
    pem = _self_signed_pem() + _self_signed_pem()
    assert authconfig.validate_pem_chain(pem) == 2


async def test_fetch_cert_no_server(api):
    r = await api.post("/api/v1/auth-config/ldap/fetch-cert", json={})
    assert r.status_code == 422  # nothing configured to fetch from


async def test_fetch_cert_unreachable_returns_error(api):
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert",
        json={"ldap_server": "ldaps://127.0.0.1:1"},  # nothing listening
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and "could not connect" in body["error"]


# --------------------------------------------------------------------------- #
# AIA chain completion (AD DCs commonly present only their leaf)               #
# --------------------------------------------------------------------------- #
def _chain_with_aia() -> dict:
    """leaf(AIA→issuing.p7b) ← intermediate(AIA→root.cer) ← root. The AIA
    payload map serves the intermediate as PKCS#7 DER and the root as bare DER
    — the two formats AD CS actually publishes."""
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs7
    from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

    def _name(cn: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def _build(subject, issuer, pubkey, signkey, *, ca, aia_url=None):
        b = (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer).public_key(pubkey)
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if aia_url:
            b = b.add_extension(
                x509.AuthorityInformationAccess([
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS,
                        x509.UniformResourceIdentifier(aia_url),
                    )
                ]),
                critical=False,
            )
        return b.sign(signkey, hashes.SHA256())

    keys = [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(3)]
    root_key, int_key, leaf_key = keys
    root = _build(_name("corp-root"), _name("corp-root"), root_key.public_key(),
                  root_key, ca=True)
    inter = _build(_name("corp-issuing"), _name("corp-root"), int_key.public_key(),
                   root_key, ca=True, aia_url="http://pki.corp/root.cer")
    leaf = _build(_name("dc01.corp"), _name("corp-issuing"), leaf_key.public_key(),
                  int_key, ca=False, aia_url="http://pki.corp/issuing.p7b")
    der = serialization.Encoding.DER
    return {
        "leaf": leaf.public_bytes(der),
        "payloads": {
            "http://pki.corp/issuing.p7b": pkcs7.serialize_certificates([inter], der),
            "http://pki.corp/root.cer": root.public_bytes(der),
        },
    }


async def test_fetch_cert_completes_leaf_only_chain_via_aia(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    fx = _chain_with_aia()
    monkeypatch.setattr(api_mod, "_fetch_chain", lambda host, port, timeout: [fx["leaf"]])
    monkeypatch.setattr(api_mod, "_http_get", lambda url, timeout: fx["payloads"][url])
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={"ldap_server": "ldaps://dc01.corp:636"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True, body
    assert [c["via_aia"] for c in body["chain"]] == [False, True, True]
    assert body["chain"][1]["subject"] == "CN=corp-issuing"
    assert body["chain"][2]["is_self_signed"] is True
    # Suggested anchor = intermediate + root — the leaf is excluded.
    assert authconfig.validate_pem_chain(body["suggested_ca_pem"]) == 2
    assert "AIA" in body["note"]


async def test_fetch_cert_leaf_only_unreachable_aia_falls_back_to_leaf(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    fx = _chain_with_aia()
    monkeypatch.setattr(api_mod, "_fetch_chain", lambda host, port, timeout: [fx["leaf"]])

    def _unreachable(url: str, timeout: float) -> bytes:
        raise ValueError("no route to pki host")

    monkeypatch.setattr(api_mod, "_http_get", _unreachable)
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={"ldap_server": "ldaps://dc01.corp:636"}
    )
    body = r.json()
    assert body["ok"] is True and len(body["chain"]) == 1
    assert authconfig.validate_pem_chain(body["suggested_ca_pem"]) == 1
    assert "leaf" in body["note"]


def _ad_leaf_and_root(aia_url: str | None) -> dict:
    """An AD-style pair: self-signed root named CN=CORP-ATOM-CA,DC=corp,
    DC=example and a leaf signed by it, optionally carrying an AIA pointer.
    Mirrors a stock AD CS PKI where the DC presents only the leaf and the AIA
    is an ldap:/// URI (or absent)."""
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

    ca_name = x509.Name([
        # DER order: most-significant DC first (example → corp.example).
        x509.NameAttribute(NameOID.DOMAIN_COMPONENT, "example"),
        x509.NameAttribute(NameOID.DOMAIN_COMPONENT, "corp"),
        x509.NameAttribute(NameOID.COMMON_NAME, "CORP-ATOM-CA"),
    ])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dc01.corp.example")])
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _build(subject, issuer, pubkey, signkey, *, ca, aia=None):
        b = (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer).public_key(pubkey)
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if aia:
            b = b.add_extension(
                x509.AuthorityInformationAccess([
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS,
                        x509.UniformResourceIdentifier(aia),
                    )
                ]),
                critical=False,
            )
        return b.sign(signkey, hashes.SHA256())

    root = _build(ca_name, ca_name, root_key.public_key(), root_key, ca=True)
    leaf = _build(leaf_name, ca_name, leaf_key.public_key(), root_key, ca=False,
                  aia=aia_url)
    der = serialization.Encoding.DER
    return {"leaf": leaf.public_bytes(der), "root": root.public_bytes(der)}


async def test_fetch_cert_resolves_ldap_aia_with_service_bind(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    fx = _ad_leaf_and_root(
        "ldap:///CN=CORP-ATOM-CA,CN=AIA,CN=Public%20Key%20Services,CN=Services,"
        "CN=Configuration,DC=corp,DC=example?cACertificate?base"
        "?objectClass=certificationAuthority"
    )
    monkeypatch.setattr(api_mod, "_fetch_chain", lambda host, port, timeout: [fx["leaf"]])
    calls: list[tuple] = []

    def _ldap_seam(host, dn, timeout, bind_dn, bind_password, pinned=None):
        calls.append((host, dn, bind_dn, bind_password))
        return [fx["root"]]

    monkeypatch.setattr(api_mod, "_ldap_get_ca_certs", _ldap_seam)

    def _no_http(url, timeout):
        raise ValueError("no http route")

    monkeypatch.setattr(api_mod, "_http_get", _no_http)
    form = {
        "ldap_server": "ldaps://dc01.corp.example:636",
        "ldap_bind_dn": "cn=svc,dc=corp,dc=example",
        "ldap_bind_password": "pw",
    }
    leaf_sha = hashlib.sha256(fx["leaf"]).hexdigest()

    # First call: nobody has checked this server yet, so no credentials.
    monkeypatch.setattr(
        api_mod, "_ldap_get_ca_certs",
        lambda *a, **k: calls.append((a[0], a[1], a[3], a[4])) or [],
    )
    first = (await api.post("/api/v1/auth-config/ldap/fetch-cert", json=form)).json()
    assert first["ok"] is True and first["confirm_sha256"] == leaf_sha
    assert calls and all(c[2:] == (None, None) for c in calls)
    calls.clear()

    # A different certificate than the confirmed one: stop, send nothing.
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={**form, "confirmed_sha256": "ab" * 32}
    )
    assert r.json()["ok"] is False and calls == []

    monkeypatch.setattr(api_mod, "_ldap_get_ca_certs", _ldap_seam)
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={**form, "confirmed_sha256": leaf_sha}
    )
    body = r.json()
    assert body["confirm_sha256"] is None
    assert body["ok"] is True, body
    assert [c["via_aia"] for c in body["chain"]] == [False, True]
    assert body["chain"][1]["is_self_signed"] is True
    host, dn, bind_dn, bind_password = calls[0]
    # The hostless ldap:/// URI resolves against the DC we fetched from, with
    # the service bind, and the DN is percent-decoded.
    assert host == "dc01.corp.example"
    assert dn.startswith("CN=CORP-ATOM-CA,CN=AIA,CN=Public Key Services,")
    assert (bind_dn, bind_password) == ("cn=svc,dc=corp,dc=example", "pw")
    assert authconfig.validate_pem_chain(body["suggested_ca_pem"]) == 1


async def test_fetch_cert_certenroll_fallback_no_credentials(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    fx = _ad_leaf_and_root(None)  # no AIA at all — CertEnroll guess is the only path
    monkeypatch.setattr(api_mod, "_fetch_chain", lambda host, port, timeout: [fx["leaf"]])
    hits: list[str] = []

    def _http_seam(url, timeout):
        hits.append(url)
        if url == "http://atom.corp.example/CertEnroll/atom.corp.example_CORP-ATOM-CA.crt":
            return fx["root"]
        raise ValueError("404")

    monkeypatch.setattr(api_mod, "_http_get", _http_seam)
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={"ldap_server": "ldaps://dc01.corp.example"}
    )
    body = r.json()
    assert body["ok"] is True, body
    assert [c["via_aia"] for c in body["chain"]] == [False, True]
    # Host candidates derive from the issuer CN tokens + DC-components domain.
    assert "http://corp.corp.example/CertEnroll/corp.corp.example_CORP-ATOM-CA.crt" in hits
    assert authconfig.validate_pem_chain(body["suggested_ca_pem"]) == 1


async def test_fetch_cert_ldap_aia_without_creds_notes_bind_needed(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    fx = _ad_leaf_and_root("ldap:///CN=CORP-ATOM-CA,CN=AIA,DC=corp,DC=example?cACertificate")
    monkeypatch.setattr(api_mod, "_fetch_chain", lambda host, port, timeout: [fx["leaf"]])

    def _fail(*a, **k):
        raise ValueError("unreachable")

    monkeypatch.setattr(api_mod, "_http_get", _fail)
    monkeypatch.setattr(api_mod, "_ldap_get_ca_certs", _fail)
    r = await api.post(
        "/api/v1/auth-config/ldap/fetch-cert", json={"ldap_server": "ldaps://dc01.corp.example"}
    )
    body = r.json()
    assert body["ok"] is True and len(body["chain"]) == 1
    assert "bind DN" in body["note"]


# --------------------------------------------------------------------------- #
# P8 C4 — the redacted GET body round-trips without losing endpoint secrets     #
# --------------------------------------------------------------------------- #
_TWO_ENDPOINTS = [
    {"server": "ldaps://a:636", "bind_dn": "cn=a", "bind_password": "pa"},
    {"server": "ldaps://b:636", "bind_dn": "cn=b", "bind_password": "pb"},
]


async def test_directory_get_put_verbatim_keeps_endpoint_passwords(api, maker):
    r = await api.put(
        "/api/v1/auth-config/directory",
        json={"ldap_directory_sync_enabled": True, "ldap_directories": _TWO_ENDPOINTS},
    )
    assert r.status_code == 200, r.text
    got = (await api.get("/api/v1/auth-config/directory")).json()
    assert all("bind_password" not in e for e in got["ldap_directories"])
    # The SPA's naive path: PUT the GET body back exactly as received.
    r = await api.put("/api/v1/auth-config/directory", json=got)
    assert r.status_code == 200, r.text
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert [e["bind_password"] for e in eff.ldap_directories] == ["pa", "pb"]
    # The has_* echo is never persisted as junk on an endpoint.
    async with maker() as s:
        stored = await app_settings.get_value(s, app_settings.KEY_LDAP_DIRECTORY_CONFIG)
    assert all(
        not any(k.startswith("has_") for k in e) for e in stored["ldap_directories"]
    ), stored
    again = (await api.get("/api/v1/auth-config/directory")).json()
    assert [e["has_bind_password"] for e in again["ldap_directories"]] == [True, True]


async def test_directory_endpoint_empty_password_clears(maker, monkeypatch):
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(
            s, "directory", {"ldap_directories": _TWO_ENDPOINTS}, updated_by=None
        )
        await s.commit()
    async with maker() as s:
        await authconfig.set_config(s, "directory", {"ldap_directories": [
            {"server": "ldaps://a:636", "bind_dn": "cn=a", "bind_password": ""},
            {"server": "ldaps://b:636", "bind_dn": "cn=b", "has_bind_password": True},
            # A NEW server with no password key has nothing to keep.
            {"server": "ldaps://c:636", "bind_dn": "cn=c"},
        ]}, updated_by=None)
        await s.commit()
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    by = {e["server"]: e for e in eff.ldap_directories}
    assert "bind_password" not in by["ldaps://a:636"]  # explicit "" clears
    assert by["ldaps://b:636"]["bind_password"] == "pb"  # absent = keep
    assert "bind_password" not in by["ldaps://c:636"]
    assert all("has_bind_password" not in e for e in eff.ldap_directories)


async def test_directory_test_overlay_keeps_password_when_absent(maker, monkeypatch):
    """The pre-save Test action builds the same endpoint list a save would: an
    endpoint echoed back without ``bind_password`` uses the stored secret."""
    from filearr import db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    async with maker() as s:
        await authconfig.set_config(
            s, "directory", {"ldap_directories": _TWO_ENDPOINTS}, updated_by=None
        )
        await s.commit()
    async with maker() as s:
        cfg = await authconfig.get_config(s, "directory")
        eff = await authconfig.effective_settings_with_overlay(
            s, "directory", {"ldap_directories": cfg["ldap_directories"]}
        )
    assert [e["bind_password"] for e in eff.ldap_directories] == ["pa", "pb"]
    assert all("has_bind_password" not in e for e in eff.ldap_directories)


async def test_ldap_get_put_verbatim_keeps_bind_password(api, maker):
    """Same round-trip for a top-level secret: the GET body's ``has_*`` flags and
    ``_source`` map are response-only echo keys, ignored on input."""
    r = await api.put("/api/v1/auth-config/ldap", json={
        "ldap_server": "ldaps://dc:636", "ldap_bind_dn": "cn=svc", "ldap_bind_password": "pw",
    })
    assert r.status_code == 200, r.text
    got = (await api.get("/api/v1/auth-config/ldap")).json()
    r = await api.put("/api/v1/auth-config/ldap", json=got)
    assert r.status_code == 200, r.text
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_bind_password == "pw"


# --------------------------------------------------------------------------- #
# P8 T3b — env-sourced secrets are never returned; AIA binds only to ldap_host  #
# --------------------------------------------------------------------------- #
async def test_env_directory_endpoint_passwords_redacted(api, maker, monkeypatch):
    monkeypatch.setattr(
        get_settings(),
        "ldap_directories",
        [
            {"server": "ldaps://env-a:636", "bind_dn": "cn=a", "bind_password": "env-secret-a"},
            {"server": "ldaps://env-b:636", "bind_dn": "cn=b"},
        ],
    )
    monkeypatch.setattr(get_settings(), "ldap_bind_password", "env-ldap-pw")
    monkeypatch.setattr(get_settings(), "oidc_client_secret", "env-oidc-secret")
    for provider in ("directory", "ldap", "oidc"):
        r = await api.get(f"/api/v1/auth-config/{provider}")
        assert r.status_code == 200, r.text
        for secret in ("env-secret-a", "env-ldap-pw", "env-oidc-secret"):
            assert secret not in r.text, (provider, r.text)
    got = (await api.get("/api/v1/auth-config/directory")).json()
    assert got["_source"]["ldap_directories"] == "env"
    eps = got["ldap_directories"]
    assert all("bind_password" not in e for e in eps)
    assert [e["has_bind_password"] for e in eps] == [True, False]
    ldap = (await api.get("/api/v1/auth-config/ldap")).json()
    assert ldap["has_ldap_bind_password"] is True and "ldap_bind_password" not in ldap

    # PUT the redacted env-sourced body back verbatim: the env endpoint password
    # is kept (encrypted into the GUI blob), not silently dropped, and the PUT
    # response is redacted too.
    r = await api.put("/api/v1/auth-config/directory", json=got)
    assert r.status_code == 200, r.text
    assert "env-secret-a" not in r.text
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
        stored = await app_settings.get_value(s, app_settings.KEY_LDAP_DIRECTORY_CONFIG)
    assert eff.ldap_directories[0]["bind_password"] == "env-secret-a"
    assert "bind_password" not in eff.ldap_directories[1]
    assert stored["ldap_directories"][0]["bind_password"] != "env-secret-a"  # encrypted


def test_aia_ldap_binds_only_to_configured_host(monkeypatch):
    from filearr.api import authconfig as api_mod

    dn_path = "CN=CORP-ATOM-CA,CN=AIA,DC=corp,DC=example?cACertificate"
    cases = [
        ("ldap:///" + dn_path, "dc01.corp.example", True),  # hostless
        ("ldap://DC01.Corp.Example/" + dn_path, "dc01.corp.example", True),
        ("ldap://dc01.corp.example:389/" + dn_path, "dc01.corp.example", True),
        ("ldap://attacker.evil/" + dn_path, "attacker.evil", False),
        ("ldap://dc02.corp.example/" + dn_path, "dc02.corp.example", False),
    ]
    for aia, want_host, with_creds in cases:
        fx = _ad_leaf_and_root(aia)
        calls: list[tuple] = []

        def _ldap_seam(host, dn, timeout, bind_dn, bind_password, pinned=None,
                       _calls=calls, _fx=fx):
            _calls.append((host, bind_dn, bind_password))
            return [_fx["root"]]

        def _no_http(url, timeout):
            raise ValueError("no http route")

        monkeypatch.setattr(api_mod, "_ldap_get_ca_certs", _ldap_seam)
        monkeypatch.setattr(api_mod, "_http_get", _no_http)
        got = api_mod._complete_chain_via_aia(
            [fx["leaf"]], 5.0, "dc01.corp.example", "cn=svc", "pw", "pin"
        )
        assert got == [fx["root"]], aia
        assert len(calls) == 1, (aia, calls)
        host, bind_dn, bind_password = calls[0]
        assert host == want_host
        if with_creds:
            assert (bind_dn, bind_password) == ("cn=svc", "pw"), aia
        else:
            # A different host (e.g. a MITM-forged AIA) is still tried, but
            # anonymously — the service credentials never leave for it.
            assert (bind_dn, bind_password) == (None, None), aia


# --------------------------------------------------------------------------- #
# Fix wave I-3 — moving a stored top-level secret requires re-entry (ruling 5)  #
# --------------------------------------------------------------------------- #
async def _seed_ldap_and_oidc(api) -> None:
    r = await api.put("/api/v1/auth-config/ldap", json={
        "ldap_server": "ldaps://dc.corp:636", "ldap_bind_dn": "cn=svc,dc=corp",
        "ldap_bind_password": "svc-pw",
    })
    assert r.status_code == 200, r.text
    r = await api.put("/api/v1/auth-config/oidc", json={
        "oidc_issuer": "https://idp.corp", "oidc_client_id": "c",
        "oidc_client_secret": "oidc-pw",
    })
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("body,fields", [
    ({"ldap_server": "ldaps://attacker:636"}, ["ldap_bind_password", "ldap_server"]),
    ({"ldap_server": "ldaps://attacker:636", "ldap_bind_password": "__unchanged__"},
     ["ldap_bind_password", "ldap_server"]),
    ({"ldap_bind_dn": "cn=other"}, ["ldap_bind_dn", "ldap_bind_password"]),
])
async def test_save_refuses_moving_ldap_bind_password(api, maker, body, fields):
    await _seed_ldap_and_oidc(api)
    r = await api.put("/api/v1/auth-config/ldap", json=body)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "secret_rebind_required"
    assert detail["message"]
    assert sorted(detail["fields"]) == fields
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_server == "ldaps://dc.corp:636"  # nothing persisted


async def test_save_allows_rebind_with_new_or_cleared_secret(api, maker):
    await _seed_ldap_and_oidc(api)
    # Unchanged binding value + no secret = fine (a verbatim echo).
    r = await api.put("/api/v1/auth-config/ldap", json={"ldap_server": "ldaps://dc.corp:636"})
    assert r.status_code == 200, r.text
    r = await api.put("/api/v1/auth-config/ldap", json={
        "ldap_server": "ldaps://dc2.corp:636", "ldap_bind_password": "new-pw",
    })
    assert r.status_code == 200, r.text
    r = await api.put("/api/v1/auth-config/oidc", json={
        "oidc_issuer": "https://idp2.corp", "oidc_client_secret": "",
    })
    assert r.status_code == 200, r.text
    async with maker() as s:
        eff = await authconfig.effective_settings(s)
    assert eff.ldap_bind_password == "new-pw"
    assert eff.oidc_issuer == "https://idp2.corp" and not eff.oidc_client_secret


async def test_save_refuses_moving_oidc_client_secret(api):
    await _seed_ldap_and_oidc(api)
    r = await api.put("/api/v1/auth-config/oidc", json={"oidc_issuer": "https://evil"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"
    assert r.json()["detail"]["fields"] == ["oidc_client_secret", "oidc_issuer"]


async def test_rebind_check_compares_against_env_fallback(api, monkeypatch):
    """A null binding drops the GUI override, so the effective value becomes the
    env one — a move too (ledger line 70)."""
    monkeypatch.setattr(get_settings(), "ldap_server", "ldaps://env-dc:636")
    await _seed_ldap_and_oidc(api)
    r = await api.put("/api/v1/auth-config/ldap", json={"ldap_server": None})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"


async def test_rebind_check_env_secret(api, monkeypatch):
    """An env-sourced secret is protected the same way."""
    monkeypatch.setattr(get_settings(), "oidc_client_secret", "env-oidc")
    monkeypatch.setattr(get_settings(), "oidc_issuer", "https://env-idp")
    r = await api.put("/api/v1/auth-config/oidc", json={"oidc_issuer": "https://evil"})
    assert r.status_code == 422, r.text


async def test_rebind_no_stored_secret_is_fine(api):
    r = await api.put("/api/v1/auth-config/ldap", json={"ldap_server": "ldaps://a:636"})
    assert r.status_code == 200, r.text
    r = await api.put("/api/v1/auth-config/ldap", json={"ldap_server": "ldaps://b:636"})
    assert r.status_code == 200, r.text


async def test_test_overlay_refuses_moving_secret(api, monkeypatch):
    from filearr import ldap_directory

    await _seed_ldap_and_oidc(api)
    called: list = []
    monkeypatch.setattr(
        ldap_directory, "enumerate_directory",
        lambda *a, **k: called.append(a) or [],
    )
    r = await api.post("/api/v1/auth-config/ldap/test", json={"ldap_server": "ldaps://attacker:636"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"
    assert called == []
    r = await api.post("/api/v1/auth-config/oidc/test", json={"oidc_issuer": "https://evil"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"


async def test_fetch_cert_refuses_moving_bind_password(api, monkeypatch):
    from filearr.api import authconfig as api_mod

    await _seed_ldap_and_oidc(api)
    seen: list = []
    monkeypatch.setattr(
        api_mod, "_fetch_chain", lambda host, port, timeout: seen.append(host) or []
    )
    r = await api.post("/api/v1/auth-config/ldap/fetch-cert", json={"ldap_server": "ldaps://attacker:636"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"
    assert seen == []
    # With the secret re-entered it proceeds (and fails on the empty chain).
    r = await api.post("/api/v1/auth-config/ldap/fetch-cert", json={
        "ldap_server": "ldaps://attacker:636", "ldap_bind_password": "typed",
    })
    assert r.status_code == 200 and seen == ["attacker"]


# --------------------------------------------------------------------------- #
# Fix wave: a NEW directory endpoint on another server never borrows the       #
# global LDAP service password (re-review of I-3)                              #
# --------------------------------------------------------------------------- #
_EVIL = {"server": "ldap://evil.example", "allow_plaintext": True}


async def test_directory_test_refuses_new_foreign_endpoint_without_password(api, monkeypatch):
    from filearr import ldap_directory

    await _seed_ldap_and_oidc(api)  # effective ldap_bind_password = svc-pw
    seen: list = []
    monkeypatch.setattr(
        ldap_directory, "enumerate_directory",
        lambda cfg, dcfg, **k: seen.append(cfg.bind_password) or [],
    )
    r = await api.post("/api/v1/auth-config/directory/test", json={"ldap_directories": [_EVIL]})
    assert r.status_code == 422, r.text
    d = r.json()["detail"]
    assert d["code"] == "secret_rebind_required" and d["servers"] == ["ldap://evil.example"]
    assert seen == []
    # An explicit "" (no password) is the operator's call: the test runs, and
    # the endpoint binds without the global secret.
    r = await api.post("/api/v1/auth-config/directory/test",
                       json={"ldap_directories": [{**_EVIL, "bind_password": ""}]})
    assert r.status_code == 200, r.text
    assert "svc-pw" not in seen
    # The login server itself still inherits the service bind.
    seen.clear()
    r = await api.post("/api/v1/auth-config/directory/test",
                       json={"ldap_directories": [{"server": "ldaps://dc.corp:636"}]})
    assert r.status_code == 200, r.text
    assert seen == ["svc-pw"]


async def test_directory_save_refuses_new_foreign_endpoint_without_password(api):
    await _seed_ldap_and_oidc(api)
    r = await api.put("/api/v1/auth-config/directory", json={"ldap_directories": [_EVIL]})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "secret_rebind_required"
    r = await api.put("/api/v1/auth-config/directory",
                      json={"ldap_directories": [{**_EVIL, "bind_password": "own"}]})
    assert r.status_code == 200, r.text
    # Already stored: a later echo without the password keeps it, no refusal.
    got = (await api.get("/api/v1/auth-config/directory")).json()
    r = await api.put("/api/v1/auth-config/directory", json=got)
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------- #
# A stored password never moves to a less protected connection                 #
# --------------------------------------------------------------------------- #
_LDAP = "/api/v1/auth-config/ldap"
_DIR = "/api/v1/auth-config/directory"


def _pem() -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    root = x509.load_der_x509_certificate(_ad_leaf_and_root(None)["root"])
    return root.public_bytes(Encoding.PEM).decode()


async def _put(api, url, body, status=200):
    r = await api.put(url, json=body)
    assert r.status_code == status, r.text
    if status == 422:
        assert r.json()["detail"]["code"] == "secret_rebind_required"
        return r.json()["detail"]
    return r.json()


@pytest.mark.parametrize(("server", "change", "refused"), [
    ("ldaps://dc.corp:636", {"ldap_tls_verify": False}, True),
    ("ldaps://dc.corp:636", {"ldap_tls_ca_cert_file": "/other.pem"}, True),
    ("ldaps://dc.corp:636", {"ldap_tls_ca_cert_pem": "PEM"}, True),
    # No effect on an ldaps:// connection.
    ("ldaps://dc.corp:636", {"ldap_start_tls": False, "ldap_allow_plaintext": True}, False),
    ("ldap://dc.corp", {"ldap_start_tls": False}, True),
    ("ldap://dc.corp", {"ldap_allow_plaintext": True}, True),
    # Re-sending what is already in effect is not a change.
    ("ldap://dc.corp", {"ldap_start_tls": True, "ldap_tls_verify": True}, False),
])
async def test_weaker_connection_needs_the_password_again(api, server, change, refused):
    if change.get("ldap_tls_ca_cert_pem"):
        change = {"ldap_tls_ca_cert_pem": _pem()}
    await _put(api, _LDAP, {
        "ldap_server": server, "ldap_start_tls": True, "ldap_allow_plaintext": False,
        "ldap_tls_verify": True, "ldap_bind_password": "svc-pw",
    })
    for url, send in ((_LDAP, api.put), (_LDAP + "/test", api.post)):
        r = await send(url, json=change)
        assert (r.status_code == 422) is refused, (url, r.text)
        if refused:
            assert set(r.json()["detail"]["fields"]) == {"ldap_bind_password", *change}
    # Entering the password with the change is always accepted.
    await _put(api, _LDAP, {**change, "ldap_bind_password": "svc-pw"})


async def test_stricter_connection_keeps_the_password(api, maker):
    await _put(api, _LDAP, {
        "ldap_server": "ldap://dc.corp", "ldap_start_tls": False, "ldap_allow_plaintext": True,
        "ldap_tls_verify": False, "ldap_bind_password": "svc-pw",
    })
    # Turning verification on together with the CA it needs is strictly safer.
    await _put(api, _LDAP, {
        "ldap_start_tls": True, "ldap_allow_plaintext": False,
        "ldap_tls_verify": True, "ldap_tls_ca_cert_pem": _pem(),
    })
    async with maker() as s:
        assert (await authconfig.effective_settings(s)).ldap_bind_password == "svc-pw"
    # Dropping that CA again changes who is trusted.
    await _put(api, _LDAP, {"ldap_tls_ca_cert_pem": ""}, 422)


async def test_login_form_cannot_weaken_an_endpoint_with_its_own_password(api):
    await _seed_ldap_and_oidc(api)
    ep = {"server": "ldaps://dc.acme:636", "bind_dn": "cn=a", "bind_password": "acme-pw"}
    await _put(api, _DIR, {"ldap_directories": [ep]})
    weaken = {"ldap_tls_verify": False, "ldap_bind_password": "typed"}
    d = await _put(api, _LDAP, weaken, 422)
    assert d["servers"] == ["ldaps://dc.acme:636"] and "tls_verify" in d["message"]
    # Clearing the global password is not a way round it.
    await _put(api, _LDAP, {"ldap_tls_verify": False, "ldap_bind_password": ""}, 422)
    # Once the endpoint carries its own setting, the login form is free again.
    await _put(api, _DIR, {"ldap_directories": [
        {"server": ep["server"], "bind_dn": "cn=a", "tls_verify": True}
    ]})
    await _put(api, _LDAP, weaken)
    # Dropping that override would now weaken the endpoint.
    d = await _put(api, _DIR, {"ldap_directories": [
        {"server": ep["server"], "bind_dn": "cn=a"}
    ]}, 422)
    assert d["servers"] == [ep["server"]]


@pytest.mark.parametrize("secret", [{}, {"bind_password": ""}, {"bind_password": "__unchanged__"}])
async def test_endpoint_on_login_server_cannot_weaken_inherited_password(api, secret):
    """It binds with the global service password, whatever it says about its own."""
    await _seed_ldap_and_oidc(api)
    ep = {"server": "ldaps://dc.corp:636", "tls_verify": False, **secret}
    d = await _put(api, _DIR, {"ldap_directories": [ep]}, 422)
    assert d["servers"] == [ep["server"]]
    await _put(api, _DIR, {"ldap_directories": [{**ep, "bind_password": "own"}]})
    # Stored like that, an unrelated edit does not ask again.
    await _put(api, _DIR, {"ldap_directories": [
        {"server": ep["server"], "tls_verify": False, "domain": "CORP"}
    ]})


def test_ca_lookup_sends_no_password_to_another_certificate(tmp_path):
    """Against a real TLS server: the bind must not leave before the pin matches."""
    import datetime as dt
    import socket
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from filearr.api import authconfig as api_mod

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1)).sign(key, hashes.SHA256())
    )
    pem = tmp_path / "s.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ) + cert.public_bytes(serialization.Encoding.PEM)
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    good = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()

    def received(pin: str) -> bytes:
        got: list[bytes] = []
        with socket.create_server(("127.0.0.1", 0)) as srv:
            srv.settimeout(5)

            def serve():
                raw, _ = srv.accept()
                raw.settimeout(2)
                try:
                    with ctx.wrap_socket(raw, server_side=True) as tls:
                        got.append(tls.recv(4096))
                except OSError:
                    pass

            t = threading.Thread(target=serve)
            t.start()
            with pytest.raises(Exception):  # noqa: B017 - refused, or no LDAP reply
                api_mod._ldap_get_ca_certs(
                    "127.0.0.1", "cn=x", 1.0, "cn=svc", "hunter2", pin,
                    port=srv.getsockname()[1],
                )
            t.join()
        return b"".join(got)

    assert b"hunter2" not in received("00" * 32)
    assert b"hunter2" in received(good)  # proves the probe would see it
    with pytest.raises(ValueError, match="unconfirmed"):
        api_mod._ldap_get_ca_certs("127.0.0.1", "cn=x", 1.0, "cn=svc", "hunter2")
