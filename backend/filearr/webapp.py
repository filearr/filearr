"""How the built console is delivered: caching, compression and security headers.

Done here rather than in Caddy so that the plain HTTP port gets the same."""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from filearr.config import get_settings

#: The console runs only its own scripts. Inline STYLES are allowed because Svelte
#: writes ``style=`` attributes; ``blob:`` is for downloads and image previews. Images
#: may come from any https host: the map's background tiles do, from the server each
#: person picks (off until they turn it on).
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'self'; "
    "manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors {ancestors}"
)


class _ConsoleFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code=200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        path = scope.get("path", "")
        if path.startswith("/assets/") and status_code == 200:
            # The name carries a hash of the content, so it never changes.
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        else:
            # index.html, sw.js, the manifest, icons: ask every time (an ETag makes
            # that a 304), or an updated server keeps showing the old console.
            response.headers["cache-control"] = "no-cache"
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["content-security-policy"] = _CSP.format(
                ancestors=frame_ancestors()
            )
        return response


def frame_ancestors() -> str:
    return get_settings().frame_ancestors.strip().replace(";", " ") or "'none'"


def console_app(directory: str = "static") -> ASGIApp:
    """The built SPA. Compressed here: text shrinks to about a quarter and the plain
    HTTP port has no proxy in front that would do it. Raises ``RuntimeError`` when
    there is no build (a dev checkout)."""
    return GZipMiddleware(_ConsoleFiles(directory=directory, html=True), minimum_size=1024)


class SecurityHeadersMiddleware:
    """Headers that are right for every response. Header-only: nothing is buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("x-content-type-options", "nosniff")
                headers.setdefault("referrer-policy", "same-origin")
                headers.setdefault(
                    "content-security-policy", f"frame-ancestors {frame_ancestors()}"
                )
            await send(message)

        await self.app(scope, receive, send_wrapper)
