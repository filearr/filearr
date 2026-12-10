"""Auth gate. Two coexisting credential carriers (research §2.2):

* **Bearer API keys** — prefixed CSPRNG, sha256-hashed at rest (high entropy, so
  no slow KDF needed). Scopes: read / write / admin. Used by *arr-style
  integrations, scripts, other agents. Unchanged from v1.
* **Interactive sessions** (P6-T1) — a Postgres-backed HttpOnly cookie
  (``filearr_session``). A logged-in user's ``global_role`` maps onto the same
  read/write/admin scope vocabulary (``authx.scopes_for_role``) so the existing
  ``require_scope`` dependencies accept either carrier with no per-route change.

Auth can be disabled wholesale for a trusted LAN (``FILEARR_AUTH_ENABLED=false``)
— in that mode this module is a no-op and behaves byte-for-byte as it did before
Phase 6 (no login wall, no cookie handling, existing key scopes untouched)."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from filearr import authx
from filearr.config import get_settings
from filearr.db import get_session
from filearr.models import ApiKey, Item, Principal

_bearer = HTTPBearer(auto_error=False)

KEY_PREFIX = "ck"


def generate_key() -> tuple[str, str, str]:
    """Return (full_key, prefix, sha256_hash). Show full_key to the user once."""
    body = secrets.token_urlsafe(32)
    prefix = f"{KEY_PREFIX}_{body[:6]}"
    full = f"{prefix}_{body[6:]}"
    return full, prefix, hashlib.sha256(full.encode()).hexdigest()


async def _verify_credentials(
    token: str,
    scope: str,
    session: AsyncSession,
    request: Request | None = None,
) -> ApiKey:
    """Validate a raw bearer token against `scope` and record usage.

    Shared by `require_scope` (header auth) and the SSE events endpoint (which
    also accepts the token via query param because `EventSource` can't set
    headers). The token is hashed for the lookup; it is never logged or echoed.
    Raises 401/403 on failure. Returns the matched `ApiKey` on success.
    """
    key_hash = hashlib.sha256(token.encode()).hexdigest()
    result = await session.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
    api_key = result.scalar_one_or_none()
    now = datetime.now(UTC)
    if api_key is None or (api_key.expires_at and api_key.expires_at < now):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired API key")
    # An LLM facade key (llm_role set) is scope-confined ONLY inside /api/llm/v1
    # (path_scope, libraries, reveal_paths, role tool-gating live in
    # api/llm.llm_principal). Its coarse `scopes=["read"]` would otherwise make
    # it a FULL, unrestricted read key on the main /api/v1/* surface — bypassing
    # every facade confinement (bulk item/thumb/export reads over the whole
    # catalog). The facade has its own auth path and never reaches here, so
    # refusing these keys on the main API is safe and closes the bypass.
    if api_key.llm_role is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "LLM keys are only valid on the /api/llm/v1 facade, not the main API",
        )
    # P6-T10: a DISABLED service account takes every key it owns with it
    # (soft-disable, instant: checked per request, no cache).
    if api_key.service_account_id is not None:
        from filearr.models import Principal

        disabled_at = (
            await session.execute(
                select(Principal.disabled_at).where(Principal.id == api_key.service_account_id)
            )
        ).scalar_one_or_none()
        if disabled_at is not None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "API key's service account is disabled"
            )
    # P8 I9: admin ⇒ write ⇒ read, so a pre-P8 write-only key can read too.
    if scope not in expand_scopes(api_key.scopes):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Scope '{scope}' required")
    api_key.last_used_at = now
    if request is not None:
        request.state.actor = api_key.prefix
    await session.commit()
    return api_key


def _request_is_https(request: Request) -> bool:
    """True if the request reached us over TLS, honouring ``X-Forwarded-Proto``
    from the Caddy TLS front (OPS-T1). Gates the cookie ``Secure`` flag: set only
    over https so plain-http LAN access (temporarily allowed) still works."""
    forwarded = request.headers.get("x-forwarded-proto")
    if forwarded:
        return forwarded.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def _cookie_max_age(expires_absolute: datetime | None) -> int:
    """Seconds until the session's absolute expiry. The row's
    ``expires_absolute`` already encodes the EFFECTIVE TTL (per-user override →
    GUI app_setting → env, fixed at creation), so the cookie never outlives —
    nor dies before — the server-side session. Falls back to the env TTL only
    when the expiry is unknown."""
    if expires_absolute is None:
        return get_settings().session_ttl_hours * 3600
    if expires_absolute.tzinfo is None:
        expires_absolute = expires_absolute.replace(tzinfo=UTC)
    return max(0, int((expires_absolute - datetime.now(UTC)).total_seconds()))


def set_session_cookie(
    response: Response,
    request: Request,
    raw_token: str,
    *,
    expires_absolute: datetime | None = None,
) -> None:
    """Set the ``filearr_session`` cookie: HttpOnly always, SameSite from
    ``FILEARR_SESSION_COOKIE_SAMESITE`` (default ``lax`` — the P6-T5 ruling that
    lets an OIDC callback's cross-site 302→/ return carry the freshly-minted
    cookie; ``lax`` still blocks the cookie on cross-site POST/PATCH/DELETE so
    CSRF protection on every mutating endpoint is preserved), and Secure whenever
    the request is https. Max-Age tracks the session's absolute expiry."""
    settings = get_settings()
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=_cookie_max_age(expires_absolute),
        httponly=True,
        samesite=settings.session_cookie_samesite,
        secure=_request_is_https(request),
        path="/",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite=settings.session_cookie_samesite,
        secure=_request_is_https(request),
    )


#: ``request.state`` key carrying a rotated session's ready-made ``Set-Cookie``
#: header value; :class:`SessionCookieMiddleware` appends it to the response.
ROTATED_COOKIE_STATE_KEY = "rotated_session_cookie"


async def resolve_session_principal(
    request: Request,
    session: AsyncSession,
) -> Principal | None:
    """Resolve the session-cookie principal for this request, or ``None``.

    Validates the cookie token (bumping the inactivity window and rotating the
    opaque token when due), then loads the owning principal. A disabled principal
    resolves to ``None`` (fails closed).

    A rotated token is NOT set on an injected ``Response``: FastAPI drops those
    headers whenever the endpoint returns its own Response (204s, downloads,
    streams) or raises. Instead the ready-made ``Set-Cookie`` value is recorded
    on ``request.state`` and :class:`SessionCookieMiddleware` appends it to
    whatever response finally goes out — the single delivery path."""
    settings = get_settings()
    raw = request.cookies.get(settings.session_cookie_name)
    if not raw:
        return None
    validated = await authx.validate_session(session, raw)
    if validated is None:
        return None
    if validated.rotated is not None:
        # Recorded BEFORE the principal checks: the rotation is already
        # committed, so even a 401/403 response must carry the new cookie.
        carrier = Response()
        set_session_cookie(
            carrier,
            request,
            validated.rotated.raw,
            expires_absolute=validated.rotated.expires_absolute,
        )
        setattr(request.state, ROTATED_COOKIE_STATE_KEY, carrier.headers["set-cookie"])
    # Roles are data: make sure the registry the synchronous role resolvers
    # read is fresh before anything maps this principal's role to scopes.
    from filearr import roles as roles_registry

    await roles_registry.ensure_loaded(session)
    principal = await session.get(Principal, validated.principal_id)
    if principal is None or principal.disabled_at is not None:
        return None
    # Stash the session row id (stable across token rotation) so the session-
    # management UI can flag the caller's CURRENT session (P6-T11).
    request.state.session_id = validated.session_id
    return principal


class SessionCookieMiddleware:
    """Pure-ASGI middleware delivering a rotated session cookie on EVERY response.

    Appends the ``Set-Cookie`` recorded by :func:`resolve_session_principal` to
    the ``http.response.start`` message — so it reaches the browser for model
    responses, bare ``Response`` subclasses (204s), ``StreamingResponse`` /
    ``FileResponse`` and SSE, and error responses rendered by the exception
    handlers (HTTPException / validation). Only the start message's headers are
    touched; body messages pass straight through (nothing is buffered, streams
    keep streaming). A response that already sets the session cookie itself
    (login, OIDC callback, logout's clear) wins and is left alone.

    Not covered: an UNHANDLED exception rendered by Starlette's outermost
    ``ServerErrorMiddleware`` (bare 500) — that path never reaches this ``send``.
    The rotation is committed regardless; the next request presenting the old
    token after the in-flight grace re-issues the cookie (authx re-issue path)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Request.state reads/writes scope["state"]; make sure the dict exists
        # up-front so routes and this wrapper share the same object.
        state = scope.setdefault("state", {})
        cookie_prefix = (get_settings().session_cookie_name + "=").encode("latin-1")

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                value = state.get(ROTATED_COOKIE_STATE_KEY)
                if value:
                    headers = list(message.get("headers") or [])
                    already = any(
                        k.lower() == b"set-cookie" and v.startswith(cookie_prefix)
                        for k, v in headers
                    )
                    if not already:
                        headers.append((b"set-cookie", value.encode("latin-1")))
                        message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


#: Scope implication used everywhere scopes are compared: admin implies write
#: implies read.
_SCOPE_IMPLIES = {
    "read": frozenset({"read"}),
    "write": frozenset({"read", "write"}),
    "admin": frozenset({"read", "write", "admin"}),
}


def expand_scopes(scopes) -> frozenset[str]:
    """Expand a scope list through the implication chain (admin ⊇ write ⊇ read)."""
    out: set[str] = set()
    for s in scopes or ():
        out |= _SCOPE_IMPLIES.get(s, frozenset())
    return frozenset(out)


async def caller_scopes(request: Request, session: AsyncSession) -> frozenset[str]:
    """The EXPANDED scope set of the already-authenticated caller (2026-08-20).

    Privilege-ceiling guard support: an endpoint that GRANTS access (minting an
    API key, creating a user, changing a role) must not grant more than the
    caller holds. Resolution rides ``request.state.actor``, which every auth
    path stamps — no second credential verification, no session-token rotation.
    Auth disabled ⇒ the full set (the API is deliberately open)."""
    settings = get_settings()
    if not settings.auth_enabled:
        return frozenset({"read", "write", "admin"})
    actor = getattr(request.state, "actor", None)
    if not actor:
        return frozenset()
    if actor.startswith("principal:"):
        principal = await session.get(Principal, uuid.UUID(actor.split(":", 1)[1]))
        if principal is None:
            return frozenset()
        return expand_scopes(authx.scopes_for_role(principal.global_role))
    # else: an API key's prefix (unique)
    row = (
        await session.execute(select(ApiKey).where(ApiKey.prefix == actor))
    ).scalar_one_or_none()
    return expand_scopes(row.scopes) if row is not None else frozenset()


def require_grant_ceiling(requested: frozenset[str], granted: frozenset[str], what: str) -> None:
    """403 when ``requested`` exceeds ``granted`` — the same-or-less rule."""
    missing = requested - granted
    if missing:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"cannot grant {what} with scope(s) {sorted(missing)} you do not hold yourself",
        )


def require_scope(scope: str):
    async def dependency(
        request: Request,
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
        session: AsyncSession = Depends(get_session),
    ) -> None:
        settings = get_settings()
        if not settings.auth_enabled:
            return
        # 1. Bearer API key (unchanged v1 path — takes precedence when present).
        if creds is not None:
            await _verify_credentials(creds.credentials, scope, session, request)
            return
        # 2. Interactive session cookie (P6-T1). A logged-in user's global role
        #    maps onto the read/write/admin scope vocabulary.
        principal = await resolve_session_principal(request, session)
        if principal is not None:
            granted = authx.scopes_for_role(principal.global_role)
            if scope not in granted:
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"Scope '{scope}' required")
            request.state.actor = f"principal:{principal.id}"
            await session.commit()
            return
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")

    return dependency


# --------------------------------------------------------------------------- #
# P6-T3 — search-scope dependency (server-side proxy RBAC filter).            #
# --------------------------------------------------------------------------- #
def require_search_scope(scope: str = "read"):
    """Auth gate for a SEARCH-surface endpoint that ALSO returns the caller's
    Meilisearch scope filter (P6-T3). Drop-in replacement for
    ``Depends(require_scope(scope))`` on Meili-querying endpoints — it performs
    the identical authentication, then hands back the deny-aware scope-filter
    EXPRESSION (or ``None``) for the endpoint to ``AND`` into its Meili query.

    Return contract (the value injected as the endpoint parameter):

    * ``None`` — inject NO filter (query byte-identical to the pre-P6 path):
      auth disabled, a Bearer API key (trusted integration; per-key path scoping
      is future service-account work — the shared-key search path stays
      untouched), or an ``admin`` session principal (unrestricted, mirrors
      ``rbac.evaluate``'s admin bypass).
    * a filter string — a non-admin session principal's compiled scope filter;
      a principal with no grants compiles to ``path_scope IN []`` (sees nothing,
      fail-closed).

    A single principal resolution happens here (no double session-token rotation
    vs a separate ``require_scope``). An over-ceiling grant set raises
    ``CompilationRefused`` → HTTP 422 (consolidate grants) rather than coarsening
    (R2). The filter is recomputed from live DB grants every request — no cache
    (P6-T4 owns the grant cache + its invalidation)."""
    from filearr import authx
    from filearr.search_scope import scope_filter_for_principal
    from filearr.tenant_tokens import CompilationRefused

    async def dependency(
        request: Request,
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
        session: AsyncSession = Depends(get_session),
    ) -> str | None:
        settings = get_settings()
        if not settings.auth_enabled:
            return None
        # 1. Bearer API key — unchanged v1 path; unrestricted search scope.
        if creds is not None:
            await _verify_credentials(creds.credentials, scope, session, request)
            return None
        # 2. Interactive session cookie (single resolution; rotates if due).
        principal = await resolve_session_principal(request, session)
        if principal is not None:
            granted = authx.scopes_for_role(principal.global_role)
            if scope not in granted:
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"Scope '{scope}' required")
            request.state.actor = f"principal:{principal.id}"
            try:
                scope_filter = await scope_filter_for_principal(
                    session, principal, request=request
                )
            except CompilationRefused as exc:
                # R2: refuse, never coarsen — the admin must consolidate grants.
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)
                ) from exc
            await session.commit()
            return scope_filter
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")

    return dependency


# --------------------------------------------------------------------------- #
# P6-T4 — require_permission: route-level path-scoped RBAC enforcement.        #
#                                                                              #
# Layered ON TOP of the coarse read/write/admin scopes: `require_scope` stays  #
# the coarse gate, `require_permission` refines it per RESOURCE using the pure #
# `rbac.evaluate` engine over the item's `path_scope`. On a migrated endpoint  #
# it REPLACES the coarse `Depends(require_scope(...))` (it performs the         #
# identical authentication + coarse-scope check itself, then returns a         #
# `PermissionContext`) so a single session resolution / token rotation happens #
# per request — the same pattern P6-T3's `require_search_scope` established.    #
#                                                                              #
# Fast path (byte-identical legacy behaviour): auth disabled, a Bearer API key #
# (trusted integration — per-key path scoping is future service-account work), #
# or an `admin` session principal → an UNRESTRICTED context (no per-item check,#
# no SQL filter). Existing `require_scope` tests are unaffected.               #
# --------------------------------------------------------------------------- #

#: RBAC action → coarse scope it lives under (the pre-existing read/write/admin
#: gate). Search/read/download-tier actions need `read`; mutation-tier actions
#: need `write`. A caller may override (e.g. transfers keep `write` for the
#: download action — bytes leaving a machine is mutation-tier there).
_ACTION_COARSE_SCOPE: dict[str, str] = {
    "search_metadata": "read",
    "search_content": "read",
    "download": "read",
    "upload": "write",
    "modify": "write",
    "delete": "write",
    "edit_metadata": "write",
    "manage_alerts": "write",
}

#: The base "can see this at all" action — an item readable in search is readable
#: here. Used for the 404-vs-403 split (below).
VISIBILITY_ACTION = "search_metadata"


class PermissionContext:
    """The resolved RBAC decision surface for one request, returned by
    :func:`require_permission`. Carries the principal's role + effective grants
    (resolved ONCE via the P6-T4 grant cache) so both a collection ``WHERE``
    clause and per-item checks reuse a single fetch.

    ``unrestricted`` is the admin / API-key / auth-off fast path: every check is
    an immediate allow and every SQL clause is ``None`` (no filter) — legacy
    behaviour, byte-for-byte."""

    __slots__ = ("unrestricted", "role", "grants", "action", "use_ltree", "principal")

    def __init__(
        self,
        *,
        unrestricted: bool,
        action: str,
        role=None,
        grants=None,
        use_ltree: bool = False,
        principal: Principal | None = None,
    ) -> None:
        self.unrestricted = unrestricted
        self.action = action
        self.role = role
        self.grants = grants or []
        self.use_ltree = use_ltree
        self.principal = principal

    def _allows(self, path_scope: str | None, action: str) -> bool:
        from filearr import rbac

        if self.unrestricted:
            return True
        if path_scope is None:
            return False  # unstamped item → invisible to a scoped principal
        return rbac.evaluate(self.grants, self.role, path_scope, action).allowed

    def authorize_item(self, item, *, action: str | None = None) -> None:
        """Enforce the 404-vs-403 ruling for ``item``:

        * the item is UNREADABLE (no visibility permission) → **404** (never leak
          the existence of an item outside the caller's scope); and
        * the item is readable but the ACTION (write-tier) is denied → **403**.

        The read-only default action is the visibility action, so a plain GET of
        an unreadable item is a 404 and no separate 403 arises."""
        if self.unrestricted:
            return
        act = action or self.action
        path_scope = getattr(item, "path_scope", None)
        if act == VISIBILITY_ACTION:
            # A plain read: a denial (or no grant) is a 404 — never leak existence.
            if not self._allows(path_scope, VISIBILITY_ACTION):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")
            return
        # A write/download-tier action. If it is granted, allow (a grant on the
        # action implies the item is within scope — no separate read grant
        # needed). Otherwise split 404 (not even visible) vs 403 (visible, action
        # denied) so an out-of-scope item's existence still never leaks.
        if self._allows(path_scope, act):
            return
        if self._allows(path_scope, VISIBILITY_ACTION):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"Action '{act}' denied for this item"
            )
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")

    def can(self, item, *, action: str | None = None) -> bool:
        """Non-raising variant of :meth:`authorize_item` (bool)."""
        if self.unrestricted:
            return True
        act = action or self.action
        return self._allows(getattr(item, "path_scope", None), act)

    def require_capability(self, action: str) -> None:
        """Assert a scoped principal is CAPABLE of ``action`` at all (T10 gate).

        Used by the report/export DOWNLOAD paths: a principal who can VIEW a
        report on screen (``search_metadata``) but was never granted ``download``
        must be refused a file export/artifact. Unrestricted (admin / API key /
        auth-off) → no-op (legacy behaviour, byte-for-byte). Otherwise a 403 when
        the action exceeds the role ceiling OR the principal holds no allow grant
        for it (the per-row ``sql_clause(action=...)`` still scopes which rows the
        capable principal actually receives)."""
        if self.unrestricted:
            return
        if self.role is None or action not in self.role.ceiling:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Action '{action}' is not permitted for your role",
            )
        if not any(g.action == action and g.allow for g in self.grants):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Action '{action}' requires a path grant",
            )

    def scope_snapshot(self) -> dict | None:
        """Serialize this context's scope for a BACKGROUND export job (P11-T5).

        A queued export runs without the originating request, so the caller's
        resolved grants are snapshotted at enqueue time and rebuilt in the job to
        scope its rows (``filearr.exports.scope_clause_from_snapshot``). Returns
        ``None`` for an unrestricted context (no filter). This is a static grant
        snapshot; the download endpoint independently re-checks capability +
        ownership at fetch time (T10)."""
        if self.unrestricted:
            return None
        role = self.role
        # The worker that runs the job has no HTTP request and may not have the
        # roles registry loaded, and a custom role's ceiling can change later:
        # snapshot the ceiling/bypass the request was authorised under too.
        return {
            "role": role.name,
            "ceiling": sorted(role.ceiling),
            "bypass": bool(role.bypass),
            "use_ltree": self.use_ltree,
            "grants": [
                {"path": g.path, "action": g.action, "allow": g.allow}
                for g in self.grants
            ],
        }

    def sql_clause(self, column=None, *, action: str | None = None):
        """A SQLAlchemy ``WHERE`` predicate scoping a collection query to the
        caller's readable rows, or ``None`` (unrestricted → inject no filter).
        Defaults to the item ``path_scope`` column and the visibility action —
        a listing shows exactly what the caller could see in search."""
        from filearr import rbac_sql

        if self.unrestricted:
            return None
        col = column if column is not None else Item.path_scope
        return rbac_sql.scope_where_clause(
            self.role,
            self.grants,
            action=action or VISIBILITY_ACTION,
            column=col,
            use_ltree=self.use_ltree,
        )

    def search_filter(self, *, action: str | None = None, include_sidecars: bool = True):
        """The caller's deny-aware Meilisearch scope filter (or ``None`` when
        unrestricted), for endpoints that query Meili off the SAME resolved
        grants (e.g. ``/items/{id}/similar``). Raises
        ``tenant_tokens.CompilationRefused`` above the size ceiling — the caller
        maps it to HTTP 422 (consolidate grants), exactly like
        ``require_search_scope``."""
        from filearr import tenant_tokens

        if self.unrestricted:
            return None
        return tenant_tokens.rbac_filter_for(
            self.role,
            self.grants,
            action=action or VISIBILITY_ACTION,
            include_sidecars=include_sidecars,
            ceiling=get_settings().meili_scope_filter_ceiling,
        )


def require_permission(action: str, *, coarse: str | None = None):
    """Dependency factory: authenticate + coarse-scope-gate for ``action`` and
    return a :class:`PermissionContext` for per-resource RBAC.

    ``coarse`` overrides the default action→scope mapping (e.g. transfers keep
    ``write`` for the ``download`` action). Mirrors ``require_scope`` /
    ``require_search_scope`` exactly on the auth carriers; the only addition is
    resolving the scoped principal's grants (once, cached) for the returned
    context."""
    from filearr import authx, grant_cache, rbac, rbac_sql

    coarse_scope = coarse or _ACTION_COARSE_SCOPE.get(action, "read")

    async def dependency(
        request: Request,
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
        session: AsyncSession = Depends(get_session),
    ) -> PermissionContext:
        settings = get_settings()
        if not settings.auth_enabled:
            return PermissionContext(unrestricted=True, action=action)
        # 1. Bearer API key — trusted integration, unrestricted (legacy path).
        if creds is not None:
            await _verify_credentials(creds.credentials, coarse_scope, session, request)
            return PermissionContext(unrestricted=True, action=action)
        # 2. Interactive session cookie (single resolution; rotates if due).
        principal = await resolve_session_principal(request, session)
        if principal is not None:
            granted = authx.scopes_for_role(principal.global_role)
            if coarse_scope not in granted:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, f"Scope '{coarse_scope}' required"
                )
            request.state.actor = f"principal:{principal.id}"
            if rbac.role_from_name(principal.global_role).bypass:
                await session.commit()
                return PermissionContext(
                    unrestricted=True, action=action, principal=principal
                )
            role, grants = await grant_cache.load_grants(request, session, principal.id)
            use_ltree = await rbac_sql.path_scope_uses_ltree(session)
            await session.commit()
            return PermissionContext(
                unrestricted=False,
                action=action,
                role=role,
                grants=grants,
                use_ltree=use_ltree,
                principal=principal,
            )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")

    return dependency
