"""GUI-editable auth-provider configuration (2026-08-20).

LDAP/AD login, the AD directory sync, and OIDC SSO were env-only
(``FILEARR_LDAP_*`` / ``FILEARR_OIDC_*``). This module lets an admin configure
them from the console instead, WITHOUT losing the env path: a value saved here
**overrides** the matching env default per field (the env stays the
bootstrap/fallback so the first admin can still sign in before anything is
configured), and :func:`effective_settings` produces the merged
:class:`~filearr.config.Settings` every auth reader uses.

Storage: three JSON blobs in the ``app_settings`` KV table
(``ldap_config`` / ``ldap_directory_config`` / ``oidc_config``), keyed by the
exact ``Settings`` field name so the overlay is a plain ``model_copy(update=…)``.
A strict per-provider field allow-list is the injection guard — the API can only
ever set fields named here, never arbitrary Settings.

Secrets (``ldap_bind_password``, ``oidc_client_secret``, and each cross-forest
endpoint's ``bind_password``) are AES-GCM encrypted at rest under
``FILEARR_SECRET_KEY`` (the same key/scheme as alert-channel secrets) and are
NEVER returned by the read API — the client sees a ``has_*`` boolean and sends
the :data:`SECRET_UNCHANGED` sentinel to keep an existing secret on save.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from filearr import app_settings
from filearr.alerts import crypto
from filearr.config import Settings, get_settings

logger = logging.getLogger("filearr.authconfig")

# A sentinel a client sends to mean "keep the stored secret" (vs. "" = clear it).
SECRET_UNCHANGED = "__unchanged__"

# --- Per-provider field allow-lists (the injection guard) ------------------- #
# Non-secret LDAP-login fields.
LDAP_FIELDS: frozenset[str] = frozenset(
    {
        "ldap_enabled", "ldap_server", "ldap_start_tls", "ldap_allow_plaintext",
        "ldap_tls_verify", "ldap_tls_ca_cert_file", "ldap_tls_ca_cert_pem",
        "ldap_timeout", "ldap_bind_dn",
        "ldap_user_dn_template", "ldap_user_base", "ldap_user_filter",
        "ldap_attr_username", "ldap_attr_email", "ldap_attr_uid", "ldap_use_memberof",
        "ldap_username_format", "ldap_attr_upn", "ldap_attr_display_name",
        "ldap_attr_memberof", "ldap_group_base", "ldap_group_filter", "ldap_role_map",
        "ldap_default_role", "ldap_auto_provision", "ldap_group_sync",
    }
)
LDAP_SECRETS: frozenset[str] = frozenset({"ldap_bind_password"})

DIRECTORY_FIELDS: frozenset[str] = frozenset(
    {
        "ldap_directory_sync_enabled", "ldap_directory_user_base",
        "ldap_directory_group_base", "ldap_directory_user_filter",
        "ldap_directory_group_filter", "ldap_attr_object_sid", "ldap_attr_object_guid",
        "ldap_attr_display_name", "ldap_attr_sam", "ldap_attr_upn",
        "ldap_attr_member_of_dir", "ldap_directory_domain", "ldap_directory_page_size",
        "ldap_directory_max_objects", "ldap_directories",
    }
)
# ldap_directories is a LIST of endpoint dicts; each may carry a bind_password.
DIRECTORY_SECRETS: frozenset[str] = frozenset()

OIDC_FIELDS: frozenset[str] = frozenset(
    {
        "oidc_enabled", "oidc_issuer", "oidc_client_id", "oidc_scopes",
        "oidc_redirect_uri", "oidc_role_claim", "oidc_role_map", "oidc_default_role",
        "oidc_auto_provision", "oidc_username_claim", "oidc_link_by_email",
        "oidc_group_claim", "oidc_login_state_ttl_minutes", "oidc_http_timeout_s",
    }
)
OIDC_SECRETS: frozenset[str] = frozenset({"oidc_client_secret"})

_PROVIDERS = {
    "ldap": (app_settings.KEY_LDAP_CONFIG, LDAP_FIELDS, LDAP_SECRETS),
    "directory": (app_settings.KEY_LDAP_DIRECTORY_CONFIG, DIRECTORY_FIELDS, DIRECTORY_SECRETS),
    "oidc": (app_settings.KEY_OIDC_CONFIG, OIDC_FIELDS, OIDC_SECRETS),
}


class AuthConfigError(ValueError):
    """A rejected auth-config write (unknown field, missing secret key, ...)."""


# The fields a stored top-level secret is bound to (ruling 5): changing one
# would present the stored secret to a new server/identity, so the change must
# carry the secret explicitly (a new value, or "" to clear). Mirrors the
# frontend's SECRET_BINDINGS (authProviderPayload.ts).
SECRET_BINDINGS: dict[str, tuple[str, ...]] = {
    "ldap_bind_password": ("ldap_server", "ldap_bind_dn"),
    "oidc_client_secret": ("oidc_issuer",),
}


class SecretRebindRequired(AuthConfigError):
    """A binding field moved while its stored secret was left to be kept, or a
    new directory endpoint names another server without its own password."""

    code = "secret_rebind_required"

    def __init__(
        self,
        fields: list[str],
        *,
        servers: list[str] | None = None,
        message: str | None = None,
    ) -> None:
        self.fields = sorted(fields)
        self.servers = list(servers or [])
        if message:
            msg = message
        elif self.servers:
            msg = (
                "The LDAP service password is never sent to another server: enter a "
                "bind password for " + ", ".join(self.servers) + ", or save it "
                "explicitly without one"
            )
        else:
            msg = (
                "A stored secret is never sent to a new server or over a less "
                "protected connection: re-enter it (or clear it) when changing "
                + ", ".join(f for f in self.fields if f not in SECRET_BINDINGS)
            )
        super().__init__(msg)


def _norm_binding(v: Any) -> str:
    return "" if v is None else str(v).strip()


def normalise_ldap_server(v: Any) -> str:
    """Comparable form of an LDAP server URL (trimmed, no trailing slash,
    case-folded — scheme and host are case-insensitive). Shared with
    :func:`filearr.ldap_directory.endpoints_from_settings`."""
    return _norm_binding(v).rstrip("/").lower()


# How an LDAP connection is protected: (global Settings field, endpoint override).
_LDAP_TRANSPORT: tuple[tuple[str, str], ...] = (
    ("ldap_tls_verify", "tls_verify"),
    ("ldap_start_tls", "start_tls"),
    ("ldap_allow_plaintext", "allow_plaintext"),
    ("ldap_tls_ca_cert_file", "tls_ca_cert_file"),
    ("ldap_tls_ca_cert_pem", "tls_ca_cert_pem"),
)


def _transport(settings: Any, endpoint: dict | None = None) -> dict[str, Any]:
    """Effective protection settings, with ``endpoint``'s overrides applied the
    way :func:`filearr.ldap_directory.endpoints_from_settings` applies them."""
    ep = endpoint or {}
    return {g: ep.get(o, getattr(settings, g, None)) for g, o in _LDAP_TRANSPORT}


def _incoming_transport(incoming: dict[str, Any], current: Settings) -> dict[str, Any]:
    """The global protection settings as they would be after saving ``incoming``
    (``None``, and an empty CA box, fall back to the environment)."""
    env = get_settings()
    out = _transport(current)
    for g in out:
        if g in incoming:
            v = incoming[g]
            dropped = v is None or (g == "ldap_tls_ca_cert_pem" and not v)
            out[g] = getattr(env, g, None) if dropped else v
    return out


def weakened_transport(server: Any, old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Fields whose change from ``old`` to ``new`` could expose a password sent to
    ``server``: protection switched off, or a different CA trusted. Strengthening
    never counts, nor does a new CA while the server was not verified at all."""
    bad: list[str] = []
    if not normalise_ldap_server(server).startswith("ldaps://"):
        if old["ldap_start_tls"] and not new["ldap_start_tls"]:
            bad.append("ldap_start_tls")
        if new["ldap_allow_plaintext"] and not old["ldap_allow_plaintext"]:
            bad.append("ldap_allow_plaintext")
    if old["ldap_tls_verify"]:
        if not new["ldap_tls_verify"]:
            bad.append("ldap_tls_verify")
        bad += [
            g
            for g in ("ldap_tls_ca_cert_file", "ldap_tls_ca_cert_pem")
            if _norm_binding(old[g]) != _norm_binding(new[g])
        ]
    return bad


def check_inherited_transport(incoming: dict[str, Any], current: Settings) -> None:
    """A login-form change that weakens the connection also applies to every
    directory endpoint without its own override. Those endpoints' own passwords
    cannot be re-entered on that form, so refuse and say what to do."""
    new = _incoming_transport(incoming, current)
    old = _transport(current)
    servers: list[str] = []
    fields: set[str] = set()
    for ep in getattr(current, "ldap_directories", None) or []:
        if not isinstance(ep, dict) or not ep.get("bind_password"):
            continue
        overrides = {g: ep[o] for g, o in _LDAP_TRANSPORT if o in ep}
        bad = weakened_transport(ep.get("server"), old | overrides, new | overrides)
        if bad:
            servers.append(str(ep.get("server")))
            fields.update(bad)
    if servers:
        names = {g: o for g, o in _LDAP_TRANSPORT}
        raise SecretRebindRequired(
            sorted(fields),
            servers=servers,
            message=(
                "This change would also apply to directory endpoints that have their "
                "own stored password: " + ", ".join(servers) + ". First set "
                + ", ".join(names[f] for f in sorted(fields))
                + " on those endpoints under AD directory sync"
            ),
        )


def check_endpoint_transport(incoming: Any, current: Settings) -> None:
    """Refuse an endpoint that would send a stored password (its own, or the
    service password it inherits on the login server) over a less protected
    connection than before, unless a new password is entered with it."""
    if not isinstance(incoming, list):
        return
    stored = {
        e.get("server"): e
        for e in (getattr(current, "ldap_directories", None) or [])
        if isinstance(e, dict)
    }
    login = normalise_ldap_server(getattr(current, "ldap_server", None))
    bad_servers: list[str] = []
    for ep in incoming:
        if not isinstance(ep, dict) or not ep.get("server"):
            continue  # shape errors are reported by the merge
        server = ep["server"]
        prev = stored.get(server)
        is_new, own = _endpoint_password(ep, prev or {})
        if is_new:
            continue
        if own:
            baselines = [_transport(current, prev)]
        elif normalise_ldap_server(server) == login and getattr(
            current, "ldap_bind_password", None
        ):
            baselines = [_transport(current)]
            if prev and not prev.get("bind_password"):
                baselines.append(_transport(current, prev))
        else:
            continue  # no password to protect
        new = _transport(current, ep)
        if all(weakened_transport(server, old, new) for old in baselines):
            bad_servers.append(str(server))
    if bad_servers:
        raise SecretRebindRequired(
            ["ldap_directories"],
            servers=bad_servers,
            message=(
                "A stored password is never sent over a less protected connection: "
                "enter the bind password again for " + ", ".join(bad_servers)
            ),
        )


def check_endpoint_rebind(incoming: Any, current: Settings) -> None:
    """Re-review of I-3: an endpoint only inherits the global service bind when
    its server IS the login server (ldap_directory.endpoints_from_settings), so
    a NEW endpoint on another server without its own ``bind_password`` would
    silently bind without credentials. While a global ``ldap_bind_password``
    exists, refuse such an endpoint (422) so the operator enters a password or
    sends ``""`` explicitly. Endpoints already configured (stored or env, by
    server) are not re-checked: they keep their own password or none."""
    if not isinstance(incoming, list) or not getattr(current, "ldap_bind_password", None):
        return
    login = normalise_ldap_server(getattr(current, "ldap_server", None))
    known = {
        normalise_ldap_server(e.get("server"))
        for e in (getattr(current, "ldap_directories", None) or [])
        if isinstance(e, dict)
    }
    bad: list[str] = []
    for ep in incoming:
        if not isinstance(ep, dict):
            continue  # shape errors are reported by the merge
        srv = normalise_ldap_server(ep.get("server"))
        if not srv or srv == login or srv in known:
            continue
        if "bind_password" in ep and ep["bind_password"] != SECRET_UNCHANGED:
            continue  # an explicit password, or "" = deliberately none
        bad.append(str(ep.get("server")).strip())
    if bad:
        raise SecretRebindRequired(["ldap_directories"], servers=bad)


def check_secret_rebind(
    incoming: dict[str, Any], secrets: frozenset[str], current: Settings
) -> None:
    """Raise :class:`SecretRebindRequired` when ``incoming`` changes a field a
    currently-EFFECTIVE secret (env or GUI) is bound to without carrying that
    secret (absent or :data:`SECRET_UNCHANGED`). A ``None`` binding drops the GUI
    override, so its new effective value is the env one — compared as such."""
    env = get_settings()
    bad: set[str] = set()
    for secret in secrets:
        if not getattr(current, secret, None):
            continue  # nothing stored to leak
        if secret in incoming and incoming[secret] != SECRET_UNCHANGED:
            continue  # explicit new value or "" (clear)
        for b in SECRET_BINDINGS.get(secret, ()):
            if b not in incoming:
                continue
            new = incoming[b] if incoming[b] is not None else getattr(env, b, None)
            if _norm_binding(new) != _norm_binding(getattr(current, b, None)):
                bad.update({secret, b})
        if secret == "ldap_bind_password":
            server = incoming.get("ldap_server") or getattr(current, "ldap_server", None)
            weaker = weakened_transport(
                server, _transport(current), _incoming_transport(incoming, current)
            )
            if weaker:
                bad.update({secret, *weaker})
    if bad:
        raise SecretRebindRequired(sorted(bad))


def _check_rebinds(
    incoming: dict[str, Any], secrets: frozenset[str], current: Settings
) -> None:
    """Every rule that keeps a stored secret from going somewhere less safe."""
    check_secret_rebind(incoming, secrets, current)
    if "ldap_bind_password" in secrets:
        check_inherited_transport(incoming, current)
    if "ldap_directories" in incoming:
        check_endpoint_rebind(incoming["ldap_directories"], current)
        check_endpoint_transport(incoming["ldap_directories"], current)


def validate_pem_chain(pem: str) -> int:
    """Parse a pasted/fetched CA PEM bundle; return the certificate count.

    Raises :class:`AuthConfigError` if it holds no valid X.509 certificate, so a
    typo/wrong paste is rejected at save time rather than breaking every login.
    ldap3 loads this via ``load_verify_locations(cadata=…)``; we validate with
    ``cryptography`` (already a dependency) which is stricter than ssl."""
    from cryptography import x509

    text = (pem or "").strip()
    if "BEGIN CERTIFICATE" not in text:
        raise AuthConfigError("not a PEM certificate (expected -----BEGIN CERTIFICATE-----)")
    blocks = [b for b in text.split("-----END CERTIFICATE-----") if "BEGIN CERTIFICATE" in b]
    count = 0
    for b in blocks:
        pem_one = (b + "-----END CERTIFICATE-----\n").encode("utf-8")
        try:
            x509.load_pem_x509_certificate(pem_one)
            count += 1
        except Exception as exc:  # noqa: BLE001
            raise AuthConfigError(f"invalid certificate in PEM bundle: {exc}") from exc
    if count == 0:
        raise AuthConfigError("PEM contained no parseable certificate")
    return count


# --------------------------------------------------------------------------- #
# Secret helpers                                                               #
# --------------------------------------------------------------------------- #
def _enc(plaintext: str) -> str:
    return crypto.encrypt_secret(plaintext, crypto.require_content_key())


def _dec(token: str) -> str | None:
    key = crypto.get_content_key()
    if key is None:
        return None
    try:
        return crypto.decrypt_secret(token, key)
    except crypto.SecretDecryptError:
        # A wrong FILEARR_SECRET_KEY (e.g. after a restore) — refuse to serve a
        # broken bind password rather than crash the whole auth path.
        logger.error("authconfig: stored secret failed to decrypt (wrong FILEARR_SECRET_KEY?)")
        return None


def _endpoint_secret_fields() -> frozenset[str]:
    return frozenset({"bind_password"})


# --------------------------------------------------------------------------- #
# Read (redacted) — for the admin API                                          #
# --------------------------------------------------------------------------- #
async def get_config(session: AsyncSession, provider: str) -> dict[str, Any]:
    """The stored config for ``provider`` with secrets REDACTED to ``has_*``
    booleans, plus a per-field ``_source`` map ('gui' | 'env') so the UI can show
    where each effective value comes from. Absent fields fall through to env."""
    key, fields, secrets = _providers(provider)
    stored: dict[str, Any] = dict(await app_settings.get_value(session, key) or {})
    env = get_settings()
    out: dict[str, Any] = {}
    source: dict[str, str] = {}
    for f in sorted(fields):
        if f in stored:
            out[f] = _redact_field(f, stored[f])
            source[f] = "gui"
        else:
            # Env values are redacted exactly like stored ones: an env-sourced
            # ldap_directories carries plaintext endpoint bind_passwords.
            out[f] = _redact_field(f, getattr(env, f, None))
            source[f] = "env"
    for f in sorted(secrets):
        has = bool(stored.get(f)) or bool(getattr(env, f, None))
        out[f"has_{f}"] = has
        source[f] = "gui" if f in stored else ("env" if getattr(env, f, None) else "unset")
    out["_source"] = source
    return out


def _redact_field(field: str, value: Any) -> Any:
    """Redact per-endpoint secrets inside the ldap_directories list; every other
    non-secret field is returned as-is."""
    if field == "ldap_directories" and isinstance(value, list):
        red = []
        for ep in value:
            if isinstance(ep, dict):
                e = {k: v for k, v in ep.items() if k not in _endpoint_secret_fields()}
                e["has_bind_password"] = bool(ep.get("bind_password"))
                red.append(e)
        return red
    return value


# --------------------------------------------------------------------------- #
# Write                                                                         #
# --------------------------------------------------------------------------- #
async def set_config(
    session: AsyncSession, provider: str, incoming: dict[str, Any], *, updated_by=None
) -> None:
    """Validate + persist a provider config. Only allow-listed fields are kept;
    an unknown field is an error (not silently dropped) so a typo surfaces.
    Secrets are encrypted; the :data:`SECRET_UNCHANGED` sentinel keeps the stored
    value, and ``""`` clears it."""
    key, fields, secrets = _providers(provider)
    stored: dict[str, Any] = dict(await app_settings.get_value(session, key) or {})
    incoming = _strip_echo_keys(incoming, secrets)
    allowed = fields | secrets
    unknown = set(incoming) - allowed
    if unknown:
        raise AuthConfigError(f"unknown {provider} fields: {', '.join(sorted(unknown))}")
    current = await effective_settings(session)
    _check_rebinds(incoming, secrets, current)

    new_blob = dict(stored)
    for f, v in incoming.items():
        if f in secrets:
            _apply_secret(new_blob, f, v)
        elif f == "ldap_tls_ca_cert_pem":
            if v:
                validate_pem_chain(str(v))
                new_blob[f] = str(v)
            else:
                new_blob.pop(f, None)
        elif f == "ldap_directories":
            if f in stored:
                new_blob[f] = _merge_endpoints(stored.get(f) or [], v)
            else:
                # First GUI save of an env-sourced list: the redacted GET body
                # carries no passwords, so keep each env endpoint's plaintext
                # secret (re-encrypted into the blob) instead of dropping it.
                new_blob[f] = _merge_endpoints(
                    getattr(get_settings(), f, None) or [], v, prev_plaintext=True
                )
        else:
            if v is None:
                new_blob.pop(f, None)
            else:
                new_blob[f] = v
    await app_settings.set_value(session, key, new_blob, updated_by=updated_by)


def _strip_echo_keys(incoming: dict[str, Any], secrets: frozenset[str]) -> dict[str, Any]:
    """Drop the response-only keys :func:`get_config` adds (``_source`` and the
    ``has_<secret>`` flags) so a client may PUT the GET body back verbatim (P8
    C4). Anything else unknown still fails the allow-list check."""
    echo = {"_source"} | {f"has_{f}" for f in secrets}
    return {k: v for k, v in (incoming or {}).items() if k not in echo}


def _endpoint_password(ep: dict, prev: dict) -> tuple[bool, Any]:
    """Resolve one incoming endpoint's ``bind_password`` against the previous
    endpoint with the same ``server`` (P8 C4, ruling 5): an ABSENT key or the
    :data:`SECRET_UNCHANGED` sentinel keeps the previous secret; an explicit
    ``""``/``None`` clears; anything else is a new plaintext value. Returns
    ``(is_new_plaintext, value)`` with ``value is None`` meaning "no password"."""
    if "bind_password" not in ep or ep["bind_password"] == SECRET_UNCHANGED:
        return False, prev.get("bind_password") or None
    pw = ep["bind_password"]
    if not pw:
        return False, None
    return True, str(pw)


def _clean_endpoint(ep: dict) -> dict:
    """Copy of an incoming endpoint without the ``has_*`` echo keys the redacted
    read adds (``has_bind_password``) — they must never be persisted."""
    return {k: v for k, v in ep.items() if not str(k).startswith("has_")}


def _apply_secret(blob: dict, field: str, value: Any) -> None:
    if value == SECRET_UNCHANGED:
        return  # keep whatever is stored
    if not value:
        blob.pop(field, None)  # clear
        return
    blob[field] = _enc(str(value))


def _merge_endpoints(stored: list, incoming: Any, *, prev_plaintext: bool = False) -> list:
    """Merge the cross-forest endpoint list, preserving each endpoint's stored
    bind_password (matched by the endpoint's ``server``) when the client omits
    the key or sends the SECRET_UNCHANGED sentinel; ``""`` clears it. A server
    not previously stored has nothing to keep, so moving a secret to a new
    server requires re-entry. ``has_*`` echo keys are stripped.
    ``prev_plaintext`` marks ``stored`` as unencrypted (the env list), so a
    kept secret is encrypted on the way in."""
    if not isinstance(incoming, list):
        raise AuthConfigError("ldap_directories must be a list")
    by_server = {e.get("server"): e for e in stored if isinstance(e, dict)}
    out = []
    for ep in incoming:
        if not isinstance(ep, dict) or not ep.get("server"):
            raise AuthConfigError("each ldap_directories entry needs a 'server'")
        e = _clean_endpoint(ep)
        is_new, pw = _endpoint_password(e, by_server.get(e["server"], {}))
        if pw is None:
            e.pop("bind_password", None)
        else:
            # A kept stored secret is already encrypted; a kept env one is not.
            e["bind_password"] = _enc(pw) if (is_new or prev_plaintext) else pw
        out.append(e)
    return out


# --------------------------------------------------------------------------- #
# Effective settings (the overlay every auth reader uses)                      #
# --------------------------------------------------------------------------- #
async def effective_settings(session: AsyncSession) -> Settings:
    """Env :class:`Settings` with the GUI auth blobs overlaid (GUI wins per
    field), secrets decrypted, ready for ``LdapConfig.from_settings`` /
    ``OIDCConfig`` / the directory sync. Falls back to pure env on any load error
    so a transient DB blip never locks everyone out."""
    env = get_settings()
    try:
        overlay: dict[str, Any] = {}
        for _provider, (key, fields, secrets) in _PROVIDERS.items():
            blob = await app_settings.get_value(session, key)
            if not isinstance(blob, dict):
                continue
            for f, v in blob.items():
                if f in secrets:
                    dec = _dec(str(v)) if v else None
                    if dec is not None:
                        overlay[f] = dec
                elif f == "ldap_directories" and isinstance(v, list):
                    overlay[f] = _decrypt_endpoints(v)
                elif f in fields:
                    overlay[f] = v
        return env.model_copy(update=overlay) if overlay else env
    except Exception:  # noqa: BLE001 - never let a config read break auth
        logger.warning("authconfig.effective_settings: falling back to env", exc_info=True)
        return env


async def effective_settings_with_overlay(
    session: AsyncSession, provider: str, form: dict[str, Any]
) -> Settings:
    """Effective settings PLUS an unsaved ``form`` overlay for one provider — the
    exact config a save would produce, for the pre-save Test actions. Never
    persists. Secret handling mirrors :func:`set_config`: ``SECRET_UNCHANGED``
    keeps the currently-effective (stored/env) secret, ``""`` clears it, a value
    is used verbatim (plaintext — the test uses it directly, nothing stored)."""
    _key, fields, secrets = _providers(provider)
    base = await effective_settings(session)  # env + stored GUI, decrypted
    form = _strip_echo_keys(form or {}, secrets)
    _check_rebinds(form, secrets, base)
    overlay: dict[str, Any] = {}
    for f, v in form.items():
        if f in secrets:
            if v == SECRET_UNCHANGED:
                continue  # base already carries the effective secret
            overlay[f] = str(v) if v else None
        elif f == "ldap_directories":
            overlay[f] = _overlay_endpoints(getattr(base, "ldap_directories", None) or [], v)
        elif f in fields:
            overlay[f] = v
    return base.model_copy(update=overlay) if overlay else base


def _overlay_endpoints(base_endpoints: list, incoming: Any) -> list:
    """Endpoint list for a test: decrypted base endpoints (by server) supply the
    bind_password when the form omits it or sends SECRET_UNCHANGED — the same
    keep/clear rules as :func:`_merge_endpoints`, minus the encryption."""
    if not isinstance(incoming, list):
        raise AuthConfigError("ldap_directories must be a list")
    by_server = {e.get("server"): e for e in base_endpoints if isinstance(e, dict)}
    out = []
    for ep in incoming:
        if not isinstance(ep, dict) or not ep.get("server"):
            raise AuthConfigError("each ldap_directories entry needs a 'server'")
        e = _clean_endpoint(ep)
        _is_new, pw = _endpoint_password(e, by_server.get(e["server"], {}))
        if pw is None:
            e.pop("bind_password", None)
        else:
            e["bind_password"] = pw  # plaintext either way (base is decrypted)
        out.append(e)
    return out


def _decrypt_endpoints(endpoints: list) -> list:
    out = []
    for ep in endpoints:
        if not isinstance(ep, dict):
            continue
        e = dict(ep)
        if e.get("bind_password"):
            dec = _dec(str(e["bind_password"]))
            if dec is not None:
                e["bind_password"] = dec
            else:
                e.pop("bind_password", None)
        out.append(e)
    return out


def _providers(provider: str):
    try:
        return _PROVIDERS[provider]
    except KeyError as exc:
        raise AuthConfigError(f"unknown provider {provider!r}") from exc
