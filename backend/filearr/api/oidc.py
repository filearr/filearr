"""OIDC SSO endpoints (Phase 6, P6-T5).

Two routes under ``/api/v1/auth/oidc``:

* ``GET /login``    — start the flow: generate PKCE + ``state`` + ``nonce`` (stored
  server-side, single-use, TTL), 302 to the IdP authorization endpoint.
* ``GET /callback`` — the IdP return: validate ``state``, exchange the code (PKCE),
  validate the ID token (sig/iss/aud/exp/nonce/at_hash), JIT-provision or link the
  principal, MINT THE STANDARD P6-T1 SESSION COOKIE, 302 to the app.

Both fail closed: when OIDC is not enabled+configured they 404 (so an auth-off /
un-configured deployment is byte-for-byte unchanged), and any error in the flow
redirects to the SPA root with a generic ``?sso_error=<reason>`` flag — never a
stack trace or a partial session.
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from filearr import audit, authx, oidc, ratelimit, roles
from filearr.db import get_session
from filearr.security import set_session_cookie

router = APIRouter()

# Same auth-method logging convention as api/auth.py ("filearr.auth"): every
# login outcome names its method so log lines from the three providers collate.
logger = logging.getLogger("filearr.auth")


def _require_enabled(settings) -> None:
    if not settings.oidc_is_configured:
        # Fail closed: the feature is off / half-configured — behave as if the
        # route does not exist.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "OIDC is not enabled")


def _callback_url(request: Request, settings) -> str:
    """The redirect_uri handed to the IdP. Prefers the explicit
    ``FILEARR_OIDC_REDIRECT_URI``; otherwise derives it from the request base
    (honouring the TLS front's X-Forwarded-Proto/Host)."""
    if settings.oidc_redirect_uri:
        return settings.oidc_redirect_uri
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    return f"{proto}://{host}/api/v1/auth/oidc/callback"


def _safe_return_to(raw: str | None) -> str:
    """Only a local, single-slash absolute path is allowed as a post-login target
    (blocks open-redirect via ``//evil`` or an absolute URL). Default ``/``.

    ``raw[1]`` must be neither ``/`` NOR ``\\``: browsers normalise ``\\`` to
    ``/`` in special-scheme URLs, so ``/\\evil.example`` resolves to
    ``//evil.example`` — an off-site redirect that a bare ``startswith("//")``
    check misses. A lone ``/`` (the root) has no ``raw[1]`` and is fine. The
    leading ``/`` already prevents a scheme, so an in-path ``:`` is harmless
    (a legitimate query string may contain one); a control char is refused
    (defence against a smuggled CR/LF in the Location header)."""
    if not raw or not raw.startswith("/"):
        return "/"
    if len(raw) > 1 and raw[1] in "/\\":
        return "/"
    if any(ord(c) < 0x20 for c in raw):
        return "/"
    return raw


@router.get("/auth/oidc/login")
async def oidc_login(
    request: Request,
    return_to: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    from filearr import authconfig

    eff = await authconfig.effective_settings(session)
    _require_enabled(eff)
    try:
        cfg = oidc.OidcConfig.from_settings(eff)
        meta = await oidc.fetch_metadata(cfg)
        state = oidc.random_token()
        nonce = oidc.random_token()
        verifier, challenge = oidc.generate_pkce()
        await oidc.create_login_state(
            session,
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            return_to=_safe_return_to(return_to),
        )
        await session.commit()
        url = oidc.build_authorization_url(
            meta,
            cfg,
            state=state,
            nonce=nonce,
            code_challenge=challenge,
            redirect_uri=_callback_url(request, eff),
        )
    except oidc.OIDCError as exc:
        await session.rollback()
        return RedirectResponse(
            url="/?" + urlencode({"sso_error": exc.reason}),
            status_code=status.HTTP_303_SEE_OTHER,
        )
    # 303 so the browser issues a GET to the IdP.
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/auth/oidc/callback")
async def oidc_callback(
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    from filearr import authconfig

    eff = await authconfig.effective_settings(session)
    _require_enabled(eff)

    def _fail(reason: str, return_to: str = "/") -> RedirectResponse:
        # The client only ever sees the short reason token; the log line is the
        # operator's diagnostic (which method failed and why).
        logger.info(
            "login failed: method=oidc reason=%s ip=%s",
            reason,
            ratelimit.client_ip(request),
        )
        sep = "&" if "?" in return_to else "?"
        return RedirectResponse(
            url=f"{return_to}{sep}{urlencode({'sso_error': reason})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    if error:
        return _fail(error)
    if not code or not state:
        return _fail("missing_code")

    try:
        cfg = oidc.OidcConfig.from_settings(eff)
        nonce, verifier, return_to = await oidc.consume_login_state(session, state)
        # Persist the state consumption even if a later step fails (single-use).
        await session.commit()
    except oidc.OIDCError as exc:
        await session.rollback()
        return _fail(exc.reason)

    try:
        meta = await oidc.fetch_metadata(cfg)
        tokens = await oidc.exchange_code(
            meta,
            cfg,
            code=code,
            redirect_uri=_callback_url(request, eff),
            code_verifier=verifier,
        )
        jwks = await oidc.fetch_jwks(cfg, meta["jwks_uri"])
        # The role map may target custom roles; refresh the registry before the
        # (sync) claims → role resolution inside authenticate().
        await roles.ensure_loaded(session)
        provider = oidc.OIDCProvider(cfg)
        auth_result = provider.authenticate(
            {
                "id_token": tokens["id_token"],
                "access_token": tokens.get("access_token") or "",
                "nonce": nonce,
                "jwks": jwks,
                "signing_algs": oidc.allowed_algs(meta),
            }
        )
        result = await oidc.provision_principal(session, auth_result)
        token = await authx.create_session(
            session,
            result.principal_id,
            ip_address=ratelimit.client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
        await session.commit()
    except oidc.OIDCError as exc:
        await session.rollback()
        return _fail(exc.reason, _safe_return_to(return_to))

    # A role/group change alters effective grants → invalidate the grant cache so
    # the very next request recomputes (P6-T4).
    if result.role_changed or result.groups_changed:
        from filearr import grant_cache

        grant_cache.bump_generation()

    # P6-T9: audit the SSO login. The OIDC callback is deliberately EXCLUDED from
    # the P6-T8 rate limiter — the 256-bit single-use ``state`` (consumed above)
    # already gates replay/brute force, so there is no credential to lock.
    await audit.emit(
        audit.OIDC_LOGIN,
        request=request,
        principal_id=result.principal_id,
        details={"method": "oidc"},
    )
    if result.role_demotion_refused:
        await audit.emit(
            audit.ROLE_DEMOTION_REFUSED,
            request=request,
            principal_id=result.principal_id,
            details={"method": "oidc", **result.role_demotion_refused},
        )
    logger.info(
        "login success: principal=%s method=oidc ip=%s",
        result.principal_id,
        ratelimit.client_ip(request),
    )

    response = RedirectResponse(
        url=_safe_return_to(return_to), status_code=status.HTTP_303_SEE_OTHER
    )
    set_session_cookie(response, request, token.raw, expires_absolute=token.expires_absolute)
    return response
