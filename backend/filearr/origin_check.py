"""Origin check for cookie-authenticated mutations (P8 M5, ruling 7).

CSRF defence in depth on top of ``SameSite=lax``: an operator who sets
``FILEARR_SESSION_COOKIE_SAMESITE=none`` for an embedded deployment would
otherwise make every mutating endpoint cross-site forgeable.

Rules, applied to POST/PUT/PATCH/DELETE while auth is enabled:

* a request carrying a ``Bearer <token>`` Authorization header (non-empty
  token) is exempt (an attacker's
  page cannot attach one without a CORS preflight, and ``require_scope`` lets
  the Bearer key win over any cookie);
* a request carrying the session cookie must send an ``Origin`` — or, failing
  that, a ``Referer`` — whose scheme://host[:port] is this instance's own
  origin or one listed in ``FILEARR_ALLOWED_ORIGINS``; neither header ⇒ 403;
* the login/bootstrap endpoints have no cookie yet (login CSRF): they are
  refused only when an Origin/Referer is present AND foreign, so a CLI login
  without browser headers still works.

"This instance's own origin" is derived the same way every outward URL is
(:func:`filearr.urls.public_base_url`: ``FILEARR_PUBLIC_BASE_URL``, then
``X-Forwarded-Proto``/``X-Forwarded-Host`` from the TLS front, then the direct
request), plus the request's own ``Host`` under the forwarded scheme. Accepting
the forwarded headers is safe here: a cross-site page cannot set them on a
victim's browser request.

Refusal: 403 ``{"detail": {"code": "origin_mismatch", "message": ...}}``.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

from filearr.config import get_settings

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: Pre-session endpoints checked for login CSRF (only when a header is present).
LOGIN_PATHS = frozenset({"/api/v1/auth/login", "/api/v1/auth/bootstrap"})
_DEFAULT_PORTS = {"http": 80, "https": 443}
MESSAGE = (
    "Request refused: its Origin does not match this Filearr instance. "
    "Behind a reverse proxy, keep the Host header (or send X-Forwarded-Host) and "
    "send X-Forwarded-Proto, or set FILEARR_PUBLIC_BASE_URL to the address you "
    "browse to. If Filearr is embedded in another site, add that origin to "
    "FILEARR_ALLOWED_ORIGINS."
)


def normalise_origin(value: str | None) -> str | None:
    """``scheme://host[:port]`` (lower-cased, default port dropped) of an Origin
    or Referer value, or ``None`` when it is absent, ``null`` or not http(s)."""
    if not value:
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def own_origins(conn: HTTPConnection) -> set[str]:
    """Every origin under which this request legitimately reached us."""
    from filearr.urls import public_base_url

    out: set[str] = set()
    candidates = [public_base_url(conn), str(conn.base_url)]  # type: ignore[arg-type]
    host = conn.headers.get("host")
    if host:
        proto = (conn.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        candidates.append(f"{proto if proto in _DEFAULT_PORTS else conn.url.scheme}://{host}")
    for c in candidates:
        n = normalise_origin(c)
        if n:
            out.add(n)
    return out


def configured_origins(raw: str | None) -> set[str]:
    return {n for n in (normalise_origin(p) for p in (raw or "").split(",")) if n}


def _request_origin(conn: HTTPConnection) -> tuple[bool, str | None]:
    """(header_present, normalised origin) from Origin, falling back to Referer."""
    raw = conn.headers.get("origin")
    if raw is None:
        raw = conn.headers.get("referer")
    if raw is None:
        return False, None
    return True, normalise_origin(raw)


def _has_bearer_token(authz: str | None) -> bool:
    """True only for ``Bearer <non-empty token>`` — the same split as
    ``fastapi.security.utils.get_authorization_scheme_param``. A bare
    ``Bearer `` carries no credential, so the cookie would authenticate and the
    request must NOT be exempt."""
    scheme, _, token = (authz or "").partition(" ")
    return scheme.lower() == "bearer" and bool(token.strip())


def check(conn: HTTPConnection) -> bool:
    """True when the request may proceed (pure apart from settings)."""
    settings = get_settings()
    if not settings.auth_enabled or conn.scope.get("method") not in MUTATING_METHODS:
        return True
    if _has_bearer_token(conn.headers.get("authorization")):
        return True
    has_cookie = bool(conn.cookies.get(settings.session_cookie_name))
    present, origin = _request_origin(conn)
    if not has_cookie:
        if conn.url.path not in LOGIN_PATHS or not present:
            return True
    elif not present:
        return False
    if origin is None:
        return False
    return origin in own_origins(conn) or origin in configured_origins(settings.allowed_origins)


class OriginCheckMiddleware:
    """Pure-ASGI gate applying :func:`check` before routing."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or check(HTTPConnection(scope)):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"detail": {"code": "origin_mismatch", "message": MESSAGE}}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
