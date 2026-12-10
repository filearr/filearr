"""LDAP / Active Directory bind authentication (Phase 6, P6-T6).

The second federation option (brief T25 / ``docs/research/phase-6-identity-auth-
rbac.md`` §2.1). Converges on the same downstream artifacts as OIDC — a stable
external subject + a set of group memberships + a mapped global role — so the
RBAC layer never learns which provider authenticated (:mod:`filearr.provisioning`
is shared).

Library choice — **ldap3**, a deliberate override of the research doc's
python-ldap preference (documented in ``docs/ops/auth.md``): ldap3 is pure-Python
(no C toolchain / libldap headers), carries no known CVEs (checked live
2026-07-13), and — decisively — ships an offline ``MOCK_SYNC`` strategy that lets
the security-critical injection / bind / group-mapping matrix run network-free in
CI. python-ldap has no offline harness (it needs a live directory), so those
tests could not exist. LDAPv3 bind/search is a frozen protocol, so a frozen
(2.9.1, 2021) but un-vulnerable client is an acceptable maintenance risk. The
directory I/O is isolated behind :func:`connect`, so a future swap is localized.

Security posture:
* **TLS-first, never silent plaintext.** ``ldaps://`` uses implicit TLS; a
  non-loopback ``ldap://`` is upgraded with StartTLS (default) and REFUSED
  outright without it unless the operator explicitly opts into plaintext (logged
  loudly). Server-cert verification is on by default.
* **The user's password is verified ONLY by a real bind** — never by a filter
  trick or an attribute compare. An empty password is rejected BEFORE any socket
  is opened (RFC 4513 unauthenticated-bind / anonymous-bind class).
* **LDAP injection closed:** every user-supplied value is
  ``escape_filter_chars``-escaped into filters and DN-escaped into DN templates.
* **Referrals off** (``auto_referrals=False``) so a hostile/misconfigured server
  cannot bounce the bind elsewhere; **read-only** connections; hard connect +
  receive timeouts.
* **Fail-closed:** any config/transport/validation error raises
  :class:`LDAPError`; the login path treats it as an auth failure (generic 401).
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ldap3 import ANONYMOUS, BASE, NONE, SIMPLE, SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import parse_dn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.config import Settings, get_settings

logger = logging.getLogger("filearr.ldap")

_LOOPBACK = {"localhost", "127.0.0.1", "::1", "", None}


class LDAPError(Exception):
    """Any LDAP login failure. ``reason`` is a short machine token; the raw detail
    is never surfaced to the client (the login path maps it to a generic 401)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        # Kept as an attribute (not just folded into the message) so the
        # directory-sync path can surface a per-endpoint diagnostic; the LOGIN
        # path still maps reason -> a generic 401 and never leaks detail.
        self.detail = detail
        super().__init__(detail or reason)


# --------------------------------------------------------------------------- #
# Config snapshot                                                             #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class LdapConfig:
    server: str
    scheme: str
    host: str
    port: int
    transport: str  # 'ldaps' | 'starttls' | 'plaintext'
    tls_verify: bool
    tls_ca_cert_file: str | None
    timeout: int
    bind_dn: str | None
    bind_password: str | None
    user_dn_template: str | None
    user_base: str | None
    user_filter: str
    attr_username: str
    attr_email: str
    attr_uid: str
    use_memberof: bool
    attr_memberof: str
    group_base: str | None
    group_filter: str
    role_map: dict[str, str]
    default_role: str
    auto_provision: bool
    group_sync: bool
    # 2026-08-23 account naming + identity details (see config.ldap_username_format)
    username_format: str = "upn"
    attr_upn: str = "userPrincipalName"
    attr_display_name: str = "displayName"
    # In-memory PEM CA chain (pasted/fetched); default so existing keyword
    # constructions and MOCK test connectors need not pass it.
    tls_ca_cert_data: str | None = None

    @property
    def issuer(self) -> str:
        """The stable identity scope for an LDAP subject = the server host
        (mirrors OIDC's issuer). Identity = (ldap, issuer, subject)."""
        return self.host.lower()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> LdapConfig:
        s = settings or get_settings()
        if not (s.ldap_enabled and s.ldap_server):
            raise LDAPError("not_configured", "LDAP server is unset")
        if not (s.ldap_user_dn_template or s.ldap_user_base):
            raise LDAPError("not_configured", "LDAP needs user_dn_template or user_base")
        parts = urlsplit(s.ldap_server)
        scheme = (parts.scheme or "ldap").lower()
        if scheme not in ("ldap", "ldaps"):
            raise LDAPError("bad_server_url", f"unsupported scheme: {scheme}")
        host = parts.hostname or ""
        use_ssl = scheme == "ldaps"
        port = parts.port or (636 if use_ssl else 389)
        is_loopback = host.lower() in _LOOPBACK
        # Transport policy — never silent plaintext to a remote host.
        if use_ssl:
            transport = "ldaps"
        elif is_loopback:
            transport = "plaintext"  # local dev
        elif s.ldap_start_tls:
            transport = "starttls"
        elif s.ldap_allow_plaintext:
            transport = "plaintext"
            logger.warning(
                "LDAP: plaintext ldap:// to non-loopback host %s (StartTLS off, "
                "ldap_allow_plaintext=true) — credentials cross the wire "
                "unprotected. Use ldaps:// or ldap_start_tls=true.",
                host,
            )
        else:
            raise LDAPError(
                "insecure_transport",
                "refusing plaintext ldap:// to a non-loopback host without "
                "StartTLS; set an ldaps:// server, ldap_start_tls=true, or "
                "(discouraged) ldap_allow_plaintext=true",
            )
        if transport in ("ldaps", "starttls") and not s.ldap_tls_verify:
            logger.warning(
                "LDAP: TLS certificate verification is DISABLED "
                "(ldap_tls_verify=false) — MITM protection is off. Provide "
                "ldap_tls_ca_cert_file and re-enable verification in production."
            )
        return cls(
            server=s.ldap_server,
            scheme=scheme,
            host=host,
            port=port,
            transport=transport,
            tls_verify=s.ldap_tls_verify,
            tls_ca_cert_file=s.ldap_tls_ca_cert_file,
            tls_ca_cert_data=(s.ldap_tls_ca_cert_pem or None),
            timeout=s.ldap_timeout,
            bind_dn=(s.ldap_bind_dn or None),
            bind_password=(s.ldap_bind_password or None),
            user_dn_template=(s.ldap_user_dn_template or None),
            user_base=(s.ldap_user_base or None),
            user_filter=s.ldap_user_filter,
            attr_username=s.ldap_attr_username,
            attr_email=s.ldap_attr_email,
            attr_uid=s.ldap_attr_uid,
            use_memberof=s.ldap_use_memberof,
            attr_memberof=s.ldap_attr_memberof,
            group_base=(s.ldap_group_base or None),
            group_filter=s.ldap_group_filter,
            role_map=s.ldap_role_map_parsed,
            default_role=s.ldap_default_role.strip().lower(),
            auto_provision=s.ldap_auto_provision,
            group_sync=s.ldap_group_sync,
            username_format=(s.ldap_username_format or "upn").strip().lower(),
            attr_upn=s.ldap_attr_upn,
            attr_display_name=s.ldap_attr_display_name,
        )


# --------------------------------------------------------------------------- #
# Resolved identity                                                           #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class LdapIdentity:
    subject: str
    username: str
    email: str | None
    group_dns: tuple[str, ...] = ()
    group_names: tuple[str, ...] = ()
    # 2026-08-23: directory identity details (all optional; older tests omit them)
    dn: str | None = None
    upn: str | None = None
    display_name: str | None = None
    netbios_name: str | None = None  # AD msDS-PrincipalName, DOMAIN\user


@dataclass(slots=True)
class ProvisionResult:
    principal_id: str
    role_changed: bool
    groups_changed: bool
    # Set when the mapped role would have demoted the last enabled admin and
    # the current role was kept instead: {"from_role", "to_role"} (I-4). The
    # login endpoint audits it after its commit.
    role_demotion_refused: dict | None = None


# --------------------------------------------------------------------------- #
# Connection factory (the sole directory-I/O seam — monkeypatched in tests)   #
# --------------------------------------------------------------------------- #
def _escape_dn_value(value: str) -> str:
    """Escape a single value for safe interpolation into a DN component (RFC 4514
    special chars) — used for ``user_dn_template``."""
    out = []
    for i, ch in enumerate(value):
        if ch in '\\,+"<>;=' or ch == "\x00":
            out.append("\\" + ch)
        elif ch == " " and (i == 0 or i == len(value) - 1):
            out.append("\\ ")
        elif ch == "#" and i == 0:
            out.append("\\#")
        else:
            out.append(ch)
    return "".join(out)


def connect(cfg: LdapConfig, *, user: str | None, password: str | None) -> Connection | None:
    """Open a TLS-appropriate connection and attempt a SIMPLE (or ANONYMOUS)
    bind. Returns the bound :class:`Connection`, or ``None`` when the bind was
    REJECTED (bad credentials). Raises :class:`LDAPError` on any transport /
    StartTLS / socket failure. The single point where real sockets are opened —
    tests inject an offline ``MOCK_SYNC`` connector in its place."""
    use_ssl = cfg.transport == "ldaps"
    tls = None
    if cfg.transport in ("ldaps", "starttls"):
        tls = Tls(
            validate=ssl.CERT_REQUIRED if cfg.tls_verify else ssl.CERT_NONE,
            ca_certs_file=cfg.tls_ca_cert_file,
            # Pasted/fetched PEM: ldap3 hands this to load_verify_locations(cadata=)
            # so no file mount is needed. Both file and data may be set — every
            # anchor in either is trusted.
            ca_certs_data=cfg.tls_ca_cert_data or None,
            version=ssl.PROTOCOL_TLS_CLIENT if cfg.tls_verify else ssl.PROTOCOL_TLS,
        )
    server = Server(
        cfg.host, port=cfg.port, use_ssl=use_ssl, tls=tls, get_info=NONE,
        connect_timeout=cfg.timeout,
    )
    auth = SIMPLE if user else ANONYMOUS
    try:
        conn = Connection(
            server,
            user=user or None,
            password=password or None,
            authentication=auth,
            auto_referrals=False,       # never chase referrals
            receive_timeout=cfg.timeout,
            raise_exceptions=False,
            read_only=True,
        )
        conn.open()
        if cfg.transport == "starttls" and not conn.start_tls():
            raise LDAPError("starttls_failed", "StartTLS upgrade was refused")
        if not conn.bind():
            _safe_unbind(conn)
            return None
    except LDAPError:
        raise
    except LDAPException as exc:  # socket/TLS/protocol failure
        raise LDAPError("connection_failed", str(exc)) from exc
    return conn


def _safe_unbind(conn) -> None:
    try:
        if conn is not None:
            conn.unbind()
    except Exception:  # pragma: no cover - cleanup best-effort
        pass


# --------------------------------------------------------------------------- #
# Identity resolution (blocking — run in a threadpool by authenticate_ldap)   #
# --------------------------------------------------------------------------- #
def _attrs_dict(entry) -> dict:
    try:
        return dict(entry.entry_attributes_as_dict)
    except Exception:  # pragma: no cover
        return {}


def _first(values) -> str | None:
    if not values:
        return None
    v = values[0] if isinstance(values, (list, tuple)) else values
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    return str(v)


def _dn_cn(dn: str) -> str:
    """The group's short name (its ``cn`` RDN, else the first RDN value) for the
    name-match ``principal_groups`` sync."""
    try:
        rdns = parse_dn(dn)
    except Exception:
        return dn
    for attr, value, _sep in rdns:
        if attr.lower() == "cn":
            return value
    return rdns[0][1] if rdns else dn


def _bind_service(cfg: LdapConfig, connector) -> Connection:
    """Bind the search/reader identity (the service account, or anonymous when no
    bind_dn is configured). Raises when the bind is refused."""
    conn = connector(cfg, user=cfg.bind_dn or "", password=cfg.bind_password or "")
    if conn is None:
        raise LDAPError("service_bind_failed", "service/anonymous search bind refused")
    return conn


def _user_attrs(cfg: LdapConfig) -> list[str]:
    """Attributes read off the user entry: the login/email/stable-id trio, the
    identity details shown on the Users page (UPN, display name — and AD's
    constructed ``msDS-PrincipalName`` for the DOMAIN\\user form), memberOf."""
    attrs = [cfg.attr_username, cfg.attr_email, cfg.attr_uid]
    for extra in (cfg.attr_upn, cfg.attr_display_name, "msDS-PrincipalName"):
        if extra and extra not in attrs:
            attrs.append(extra)
    if cfg.use_memberof:
        attrs.append(cfg.attr_memberof)
    return attrs


def _search_user(cfg: LdapConfig, reader: Connection, username: str):
    """Search-then-bind step 1: locate exactly one user entry. Returns the entry
    or ``None`` (unknown / ambiguous)."""
    filt = cfg.user_filter.format(username=escape_filter_chars(username))
    attrs = _user_attrs(cfg)
    try:
        reader.search(
            cfg.user_base, filt, search_scope=SUBTREE, attributes=attrs, size_limit=2
        )
    except LDAPException as exc:
        raise LDAPError("search_failed", str(exc)) from exc
    entries = list(reader.entries)
    if len(entries) != 1:
        return None  # 0 = unknown, >1 = ambiguous filter → refuse
    return entries[0]


def _read_entry(cfg: LdapConfig, reader: Connection, dn: str):
    attrs = _user_attrs(cfg)
    try:
        reader.search(dn, "(objectClass=*)", search_scope=BASE, attributes=attrs)
        entries = list(reader.entries)
        return entries[0] if entries else None
    except LDAPException:
        return None


def _extract_attrs(cfg: LdapConfig, entry, user_dn: str, fallback_username: str):
    attrs = _attrs_dict(entry) if entry is not None else {}
    subject = _first(attrs.get(cfg.attr_uid))
    if not subject:
        subject = user_dn
        logger.warning(
            "LDAP: user %s has no %s attribute — falling back to the DN as the "
            "stable subject (a rename will orphan the account). Configure "
            "ldap_attr_uid (entryUUID / objectGUID).",
            user_dn, cfg.attr_uid,
        )
    username = _first(attrs.get(cfg.attr_username)) or fallback_username
    email = _first(attrs.get(cfg.attr_email))
    return subject, username, email


def _identity_details(cfg: LdapConfig, entry, user_dn: str) -> dict[str, str | None]:
    """UPN / display name / NetBIOS form for the Users page and account naming."""
    attrs = _attrs_dict(entry) if entry is not None else {}
    upn = _first(attrs.get(cfg.attr_upn))
    display = _first(attrs.get(cfg.attr_display_name))
    netbios = _first(attrs.get("msDS-PrincipalName"))
    return {
        "dn": user_dn or None,
        "upn": str(upn) if upn else None,
        "display_name": str(display) if display else None,
        "netbios_name": str(netbios) if netbios else None,
    }


def preferred_username(cfg: LdapConfig, identity: LdapIdentity) -> str:
    """The Filearr account name for an LDAP identity per ``username_format``:
    ``upn`` -> userPrincipalName, ``netbios`` -> DOMAIN\\user, ``attr`` -> the
    bare username attribute. Each styled form falls back to the bare name when
    the directory did not supply it (OpenLDAP has no UPN)."""
    fmt = (cfg.username_format or "upn").lower()
    if fmt == "upn" and identity.upn:
        return identity.upn.strip().lower()
    if fmt == "netbios" and identity.netbios_name:
        return identity.netbios_name.strip().lower()
    return (identity.username or "").strip().lower()


def _resolve_groups(cfg: LdapConfig, reader: Connection, entry, user_dn: str) -> tuple[str, ...]:
    if cfg.use_memberof:
        attrs = _attrs_dict(entry) if entry is not None else {}
        vals = attrs.get(cfg.attr_memberof) or []
        return tuple(str(v) for v in vals if v)
    if not cfg.group_base:
        return ()
    filt = cfg.group_filter.format(user_dn=escape_filter_chars(user_dn))
    try:
        reader.search(cfg.group_base, filt, search_scope=SUBTREE, attributes=["cn"])
        return tuple(e.entry_dn for e in reader.entries)
    except LDAPException as exc:
        raise LDAPError("group_search_failed", str(exc)) from exc


def _login_name_variants(username: str) -> list[str]:
    """The accepted spellings of one AD login, in lookup order (2026-08-22).

    Users type whatever their OS trained them to: ``DOMAIN\\user``,
    ``user@domain.tld``, or the bare account name — but the search filter
    matches ONE attribute (``sAMAccountName`` on AD), so only the bare form
    ever found an entry and the other two failed as "invalid credentials".

    The as-typed string is tried FIRST so a ``userPrincipalName``-matching
    ``ldap_user_filter`` keeps seeing the full UPN; the stripped bare name is
    the fallback. The domain qualifier is dropped, not validated — this is
    single-forest normalisation (login talks to one directory; a wrong-domain
    typo simply fails the bind like any unknown user). A multi-forest login
    with a domain selector would need per-domain login endpoints, which only
    directory SYNC has today."""
    variants = [username]
    if "\\" in username:
        bare = username.rsplit("\\", 1)[1].strip()
        if bare and bare not in variants:
            variants.append(bare)
    elif "@" in username:
        bare = username.split("@", 1)[0].strip()
        if bare and bare not in variants:
            variants.append(bare)
    return variants


def resolve_ldap_identity(
    cfg: LdapConfig, username: str, password: str, *, connector=connect
) -> LdapIdentity | None:
    """Verify credentials against the directory and return the resolved identity,
    or ``None`` on auth failure. Blocking — called via a threadpool.

    Order: reject empty creds (never bind anonymously as the user) → locate the
    user DN (template or search-then-bind) → BIND as the user with the presented
    password (the only password check) → read attributes + groups with the
    service/reader connection."""
    username = (username or "").strip()
    if not username or not password:
        # Empty password ⇒ never attempt a bind (RFC 4513 unauthenticated /
        # anonymous-bind class would otherwise "succeed" and impersonate).
        return None

    conns: list[Connection] = []
    try:
        # A reader (service/anonymous) connection is needed for a search-mode
        # lookup, and for attribute/group reads whenever a service account exists.
        svc: Connection | None = None
        if cfg.bind_dn is not None or not cfg.user_dn_template:
            svc = _bind_service(cfg, connector)
            conns.append(svc)

        entry = None
        if cfg.user_dn_template:
            # Template mode composes a DN, so a DOMAIN\\ or @domain decoration
            # can never belong in it — use the bare account name (the last
            # variant; identical to as-typed for an undecorated login).
            bare = _login_name_variants(username)[-1]
            user_dn = cfg.user_dn_template.format(username=_escape_dn_value(bare))
        else:
            variants = _login_name_variants(username)
            for candidate in variants:
                entry = _search_user(cfg, svc, candidate)
                if entry is not None:
                    break
            if entry is None:
                # Stage-level diagnostics (no username — app logs are
                # read-scope): "not found" vs "password rejected" need entirely
                # different operator fixes (user_base/filter vs credentials or
                # bind policy), and the generic 401 hides which one fired.
                logger.info(
                    "ldap auth failed at stage=search: no directory entry "
                    "matched any of %d login-name variant(s) under user_base "
                    "%r — check ldap_user_base covers the account and "
                    "ldap_user_filter matches the login attribute",
                    len(variants),
                    cfg.user_base,
                )
                return None
            user_dn = entry.entry_dn

        # THE password check: bind as the user.
        user_conn = connector(cfg, user=user_dn, password=password)
        if user_conn is None:
            logger.info(
                "ldap auth failed at stage=bind: user DN was located but the "
                "directory rejected the bind (wrong password, disabled/locked "
                "account, or a server bind policy such as required LDAP "
                "signing/channel binding)"
            )
            return None
        conns.append(user_conn)

        reader = svc if svc is not None else user_conn
        if entry is None:
            entry = _read_entry(cfg, reader, user_dn)

        subject, uname, email = _extract_attrs(cfg, entry, user_dn, username)
        details = _identity_details(cfg, entry, user_dn)
        group_dns = _resolve_groups(cfg, reader, entry, user_dn)
        group_names = tuple(_dn_cn(dn) for dn in group_dns)
        return LdapIdentity(
            subject=subject,
            username=uname,
            email=email,
            group_dns=group_dns,
            group_names=group_names,
            dn=details["dn"],
            upn=details["upn"],
            display_name=details["display_name"],
            netbios_name=details["netbios_name"],
        )
    finally:
        for c in conns:
            _safe_unbind(c)


# --------------------------------------------------------------------------- #
# Role mapping + JIT provisioning                                            #
# --------------------------------------------------------------------------- #
def resolve_role(cfg: LdapConfig, group_dns: tuple[str, ...]) -> str | None:
    """Map the user's group DNs → a Filearr global role (evaluated EVERY login).
    Highest-privilege match wins; returns ``None`` to REFUSE when nothing matches
    and ``ldap_default_role`` is empty (fail-closed)."""
    matched: list[str] = []
    for dn in group_dns:
        role = cfg.role_map.get(dn.lower())
        if role:
            matched.append(role)
    if matched:
        # Custom roles are valid targets (2026-08-19); unknown names are dropped
        # with a warning. provision_ldap_principal preloads the registry first.
        from filearr import roles as role_registry

        picked = role_registry.pick_highest(matched, log=logger, source="FILEARR_LDAP_ROLE_MAP")
        if picked is not None:
            return picked
    return cfg.default_role or None


async def provision_ldap_principal(
    session: AsyncSession, cfg: LdapConfig, identity: LdapIdentity
) -> ProvisionResult:
    """Resolve an :class:`LdapIdentity` to a Filearr principal (P6-T6).

    Identity = (auth_provider='ldap', external_issuer=<server host>,
    external_subject=<entryUUID/objectGUID or DN>). No email-linking (LDAP is
    typically the same directory as local accounts — an unrequested surface);
    JIT-provisions an SSO-only user (NULL password_hash) when auto_provision is
    on, else refuses. Role mapping + group sync applied on every login."""
    from filearr import roles as role_registry
    from filearr.models import Principal, User
    from filearr.provisioning import sync_external_groups, unique_username

    # Role map targets may be custom roles: make sure the registry is current
    # before the (sync) mapping consults it.
    await role_registry.ensure_loaded(session)
    role = resolve_role(cfg, identity.group_dns)
    if role is None:
        raise LDAPError("no_role", "user matched no role and ldap_default_role is empty")

    issuer = cfg.issuer
    subject = identity.subject

    row = (
        await session.execute(
            select(User, Principal)
            .join(Principal, Principal.id == User.principal_id)
            .where(
                User.auth_provider == "ldap",
                User.external_issuer == issuer,
                User.external_subject == subject,
            )
        )
    ).first()

    # 2026-08-23: the account is NAMED after the directory source (UPN by
    # default: eric@holzhueter.us) instead of the bare attribute, which collided
    # with same-named local accounts ("eric2") and hid where it came from.
    styled = preferred_username(cfg, identity)
    if row is not None:
        user, principal = row
        # Heal an account named under the old/other style: rename to the styled
        # name when it differs and is free (the login name is not the identity —
        # issuer+subject is — so this is safe and reversible).
        if styled and user.username != styled:
            taken = (
                await session.execute(select(User).where(User.username == styled))
            ).scalar_one_or_none()
            if taken is None:
                logger.info("ldap: renaming account %r -> %r (username_format=%s)",
                            user.username, styled, cfg.username_format)
                user.username = styled
    else:
        if not cfg.auto_provision:
            raise LDAPError("no_account", "no linked account and auto-provision is off")
        base = styled or identity.username or (identity.email or "").split("@")[0] or subject
        username = await unique_username(session, base)
        principal = Principal(kind="user", global_role=role)
        session.add(principal)
        await session.flush()
        user = User(
            principal_id=principal.id,
            username=username,
            email=identity.email or None,
            password_hash=None,  # SSO-only: local password login is refused
            auth_provider="ldap",
            external_issuer=issuer,
            external_subject=subject,
        )
        session.add(user)
        await session.flush()

    if principal.disabled_at is not None:
        raise LDAPError("disabled", "account is disabled")

    from filearr.admin_guard import sso_role_for_login

    applied, demotion_refused = await sso_role_for_login(
        session, principal, role, method="ldap"
    )
    role_changed = principal.global_role != applied
    if role_changed:
        principal.global_role = applied
    user.last_login_at = datetime.now(UTC)
    # Identity details for the admin Users view (informational, re-synced on
    # every login). Display name follows the directory unless unset there.
    if identity.display_name:
        user.display_name = identity.display_name
    if identity.email and not user.email:
        user.email = identity.email
    user.external_profile = {
        "server": issuer,
        "dn": identity.dn,
        "upn": identity.upn,
        "sam": identity.username,
        "netbios": identity.netbios_name,
        "display_name": identity.display_name,
        "groups": list(identity.group_names),
        "group_dns": list(identity.group_dns),
        "mapped_role": role,
    }

    groups_changed = False
    if cfg.group_sync:
        groups_changed = await sync_external_groups(
            session, principal.id, identity.group_names, source="ldap"
        )
    return ProvisionResult(
        principal_id=str(principal.id),
        role_changed=role_changed,
        groups_changed=groups_changed,
        role_demotion_refused=demotion_refused,
    )


async def authenticate_ldap(
    session: AsyncSession, username: str, password: str, *, connector=connect
) -> ProvisionResult | None:
    """Full LDAP login (P6-T6): bind + resolve (blocking, threadpooled) then JIT
    provision. Returns a :class:`ProvisionResult` on success, ``None`` on an auth
    failure. Raises :class:`LDAPError` on config/transport/role-refusal errors —
    the login endpoint maps every one to a generic 401."""
    from starlette.concurrency import run_in_threadpool

    from filearr import authconfig

    # GUI config overlays env (2026-08-20): an admin-saved LDAP config wins.
    cfg = LdapConfig.from_settings(await authconfig.effective_settings(session))
    identity = await run_in_threadpool(
        resolve_ldap_identity, cfg, username, password, connector=connector
    )
    if identity is None:
        return None
    return await provision_ldap_principal(session, cfg, identity)
