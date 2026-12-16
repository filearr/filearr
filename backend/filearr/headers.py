"""Baseline response headers: caching, security headers and the CSP (P10-T1).

The backend owns these because the plain ``:8484`` port bypasses Caddy (which
adds only HSTS on its TLS sites). Two pure policy functions decide the values
per request path; :class:`SecurityHeadersMiddleware` (pure ASGI, header-only,
same pattern as :class:`filearr.security.SessionCookieMiddleware`) adds them to
every response WITHOUT overriding a header the route already set, so e.g. the
thumbnail endpoint keeps its own ``immutable`` Cache-Control.

Path classes (rulings 2-4):

* ``/assets/*`` and root ``/workbox-*.js`` are content-hashed -> cached forever.
* ``/swagger-ui/*`` (vendored, unhashed) -> one day.
* ``/api`` and ``/api/*`` -> Cache-Control untouched (routes own it).
* everything else the SPA / docs mounts serve (the shell, ``sw.js``,
  ``registerSW.js``, the manifest, icons, ``theme-boot.js``, ``/docs``) and any
  unknown file -> ``no-cache`` (always revalidate; ETag keeps it cheap).
* a non-2xx static response (a missing chunk after a deploy) is never given a
  long-lived header -> ``no-cache``.

CSP: the main policy is the ruled one. Pages that need inline scripts get the
same policy with ``script-src`` widened ONLY by the sha256 hashes of those
scripts, computed once at startup from the HTML the app actually serves:

* the Swagger pages (``/api/docs``, ``/api/llm/v1/docs``) -- one init script;
* the bundled mkdocs-material manual under ``/docs`` -- a handful of theme
  bootstrap scripts, plus Google Fonts (material's default) for style/font,
  and ``connect-src https://api.github.com`` for the theme's repository
  widget (stars/forks/latest release). Mermaid is vendored into the site
  (scripts/docs_mermaid.py), so no third-party script origin is allowed.
"""

from __future__ import annotations

import base64
import hashlib
import os
import posixpath
import re
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from urllib.parse import quote, unquote

IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
SWAGGER_ASSETS = "public, max-age=86400"

CSP_MODES = ("enforce", "report-only", "off")

#: Every response, API JSON included (ruling 3). No HSTS: Caddy adds it on TLS.
BASELINE_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

#: Directive order is the ruled policy's order; values are source lists.
_BASE_DIRECTIVES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("default-src", ("'self'",)),
    ("script-src", ("'self'",)),
    ("style-src", ("'self'", "'unsafe-inline'")),
    # `https:` admits user-chosen map tile hosts: images are the one relaxed directive.
    ("img-src", ("'self'", "data:", "blob:", "https:")),
    ("connect-src", ("'self'",)),
    ("worker-src", ("'self'",)),
    ("manifest-src", ("'self'",)),
    ("font-src", ("'self'",)),
    ("object-src", ("'none'",)),
    ("frame-ancestors", ("'none'",)),
    ("base-uri", ("'self'",)),
    ("form-action", ("'self'",)),
)

#: HTML pages rendered by FastAPI's Swagger helper (see main.swagger_page).
SWAGGER_PAGES = frozenset({"/api/docs", "/api/llm/v1/docs"})
_FONTS_CSS = "https://fonts.googleapis.com"
_FONTS_FILES = "https://fonts.gstatic.com"
#: mkdocs-material's repo widget (repo_url in mkdocs.yml) fetches from here.
_GITHUB_API = "https://api.github.com"

_WORKBOX_RE = re.compile(r"^/workbox-[A-Za-z0-9_-]+\.js$")


def build_csp(extra: dict[str, Sequence[str]] | None = None) -> str:
    """The ruled policy, with ``extra`` sources appended per directive."""
    extra = extra or {}
    parts = []
    for name, sources in _BASE_DIRECTIVES:
        parts.append(" ".join((name, *sources, *extra.get(name, ()))))
    return "; ".join(parts)


MAIN_CSP = build_csp()


def normalise_path(path: str) -> str | None:
    """The path StaticFiles / the router will actually resolve, for header
    classification: ``posixpath.normpath`` with exactly one leading ``/``
    (``//assets/x`` and ``/assets/./x`` classify as ``/assets/x``).

    ``None`` when any segment is ``..``, raw or percent-decoded: StaticFiles
    normalises ``/assets/../index.html`` to the SHELL, so a traversal path must
    never borrow the class of its raw prefix. Callers treat ``None`` as
    ``no-cache`` + the main CSP."""
    for candidate in (path, unquote(path)):
        if ".." in candidate.replace("\\", "/").split("/"):
            return None
    norm = posixpath.normpath(path or "/")
    norm = "/" + norm.lstrip("/")
    return norm


def _is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def _is_docs_site(path: str) -> bool:
    return path == "/docs" or path.startswith("/docs/")


def cache_control_for(path: str, status: int = 200) -> str | None:
    """Cache-Control for a response to ``path`` (``None`` = leave it alone)."""
    norm = normalise_path(path)
    if norm is None:
        return NO_CACHE
    path = norm
    if _is_api(path):
        return None
    if status >= 300 and status != 304:
        return NO_CACHE
    if path.startswith("/assets/") or _WORKBOX_RE.match(path):
        return IMMUTABLE
    if path.startswith("/swagger-ui/"):
        return SWAGGER_ASSETS
    return NO_CACHE


def csp_for(
    path: str,
    docs_script_hashes: Sequence[str],
    *,
    site_script_hashes: Sequence[str] = (),
    swagger_cdn: str | None = None,
) -> str:
    """The CSP value for ``path`` (independent of the enforce/report-only mode).

    ``swagger_cdn``: the exact CDN path prefix the Swagger pages load from
    when the vendored bundle is missing (dev fallback), e.g.
    ``https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/``; ``None`` normally."""
    norm = normalise_path(path)
    if norm is None:
        return MAIN_CSP
    path = norm
    if path in SWAGGER_PAGES:
        cdn = (swagger_cdn,) if swagger_cdn else ()
        return build_csp({"script-src": (*cdn, *docs_script_hashes), "style-src": cdn})
    if _is_docs_site(path):
        return build_csp(
            {
                "script-src": tuple(site_script_hashes),
                "style-src": (_FONTS_CSS,),
                "font-src": (_FONTS_FILES,),
                "connect-src": (_GITHUB_API,),
            }
        )
    return MAIN_CSP


def security_headers(
    path: str,
    csp_mode: str,
    docs_script_hashes: Sequence[str],
    *,
    site_script_hashes: Sequence[str] = (),
    swagger_cdn: str | None = None,
) -> dict[str, str]:
    """Security headers for a response to ``path``.

    ``csp_mode``: ``enforce`` -> ``Content-Security-Policy``; ``report-only`` ->
    ``Content-Security-Policy-Report-Only``; ``off`` -> no CSP header (the
    baseline headers are sent in every mode)."""
    headers = dict(BASELINE_HEADERS)
    if csp_mode == "off":
        return headers
    name = (
        "Content-Security-Policy-Report-Only"
        if csp_mode == "report-only"
        else "Content-Security-Policy"
    )
    headers[name] = csp_for(
        path,
        docs_script_hashes,
        site_script_hashes=site_script_hashes,
        swagger_cdn=swagger_cdn,
    )
    return headers


# --------------------------------------------------------------------------- #
# Inline-script hashing                                                        #
# --------------------------------------------------------------------------- #

_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\b[^>]*>", re.S | re.I)
_TYPE_RE = re.compile(r"""\btype\s*=\s*["']?([^"'\s>]+)""", re.I)
_JS_TYPES = {"", "module", "text/javascript", "application/javascript"}


def csp_hash(script: str) -> str:
    digest = hashlib.sha256(script.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def inline_script_hashes(html: str) -> list[str]:
    """CSP hash sources for every executable inline ``<script>`` in ``html``,
    de-duplicated in first-seen order. ``src=`` scripts are covered by 'self';
    data blocks (``type="application/json"``) are not executed, so not hashed."""
    out: list[str] = []
    for attrs, body in _SCRIPT_RE.findall(html):
        if re.search(r"\bsrc\s*=", attrs, re.I):
            continue
        m = _TYPE_RE.search(attrs)
        if (m.group(1).lower() if m else "") not in _JS_TYPES:
            continue
        h = csp_hash(body)
        if h not in out:
            out.append(h)
    return out


def site_script_hashes(directory: str | os.PathLike[str]) -> list[str]:
    """Union of inline-script hashes across a static HTML site (the bundled
    manual). Empty when the directory is absent (dev checkout)."""
    root = Path(directory)
    if not root.is_dir():
        return []
    out: list[str] = []
    for f in sorted(root.rglob("*.html")):
        try:
            html = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for h in inline_script_hashes(html):
            if h not in out:
                out.append(h)
    return out


# --------------------------------------------------------------------------- #
# Content-Disposition                                                          #
# --------------------------------------------------------------------------- #


def content_disposition(filename: str, disposition: str = "attachment") -> str:
    """``attachment; filename="<ascii>"`` plus, when the name is not plain ASCII,
    the RFC 5987 ``filename*=UTF-8''<pct-encoded>`` form. The quoted fallback
    keeps accented letters' base form and replaces anything else unsafe in a
    quoted-string (non-ASCII, quotes, backslashes, control chars) with ``_``.
    ``disposition`` must be ``attachment`` or ``inline`` (ValueError otherwise)."""
    if disposition not in ("attachment", "inline"):
        raise ValueError(f"disposition must be 'attachment' or 'inline', got {disposition!r}")
    folded = unicodedata.normalize("NFKD", filename)
    fallback = "".join(
        ch
        if 0x20 <= ord(ch) < 0x7F and ch not in '"\\'
        else ("" if unicodedata.combining(ch) else "_")
        for ch in folded
    )
    value = f'{disposition}; filename="{fallback}"'
    if fallback != filename:
        value += "; filename*=UTF-8''" + quote(filename, safe="")
    return value


# --------------------------------------------------------------------------- #
# Middleware                                                                   #
# --------------------------------------------------------------------------- #


class SecurityHeadersMiddleware:
    """Pure-ASGI: add cache + security headers to every ``http.response.start``.

    Header-only (bodies stream straight through). A header the response already
    carries (case-insensitive name) is never overridden or duplicated. Not
    covered: a bare 500 rendered by Starlette's outermost ServerErrorMiddleware
    (that path never reaches this ``send``)."""

    def __init__(
        self,
        app,
        *,
        csp_mode: str = "enforce",
        docs_script_hashes: Iterable[str] = (),
        site_script_hashes: Iterable[str] = (),
        swagger_cdn: str | None = None,
    ) -> None:
        self.app = app
        # Every policy string is built ONCE here; a request only classifies its
        # path and picks the precomputed header list. Representative paths:
        # main, Swagger page, docs site.
        docs = tuple(docs_script_hashes)
        site = tuple(site_script_hashes)

        def encoded(rep_path: str) -> tuple[tuple[bytes, bytes], ...]:
            h = security_headers(
                rep_path, csp_mode, docs, site_script_hashes=site, swagger_cdn=swagger_cdn
            )
            return tuple((k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in h.items())

        self._main = encoded("/")
        self._swagger = encoded("/api/docs")
        self._site = encoded("/docs/")

    def _security_for(self, path: str) -> tuple[tuple[bytes, bytes], ...]:
        norm = normalise_path(path)
        if norm is None:
            return self._main
        if norm in SWAGGER_PAGES:
            return self._swagger
        if _is_docs_site(norm):
            return self._site
        return self._main

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or "/"
        security = self._security_for(path)

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _v in headers}
                wanted = list(security)
                cc = cache_control_for(path, message.get("status", 200))
                if cc is not None:
                    wanted.append((b"cache-control", cc.encode("latin-1")))
                added = False
                for key, value in wanted:
                    if key not in present:
                        headers.append((key, value))
                        added = True
                if added:
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
