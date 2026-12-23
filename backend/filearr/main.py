"""FastAPI application factory."""

import asyncio
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.staticfiles import StaticFiles

from filearr import __version__
from filearr.api import v1_router
from filearr.config import get_settings
from filearr.profiles import seed_profiles_to_db
from filearr.search import ensure_index
from filearr.webapp import SecurityHeadersMiddleware, console_app

logger = logging.getLogger("filearr.main")


async def _seed_and_load_presets() -> None:
    from filearr import preset_registry
    from filearr.db import SessionLocal

    try:
        async with SessionLocal() as s:
            await preset_registry.seed_builtins(s)
            await preset_registry.ensure_loaded(s, force=True)
    except Exception:  # noqa: BLE001 - never block boot on the presets table
        pass


def configured_worker_count(environ: Mapping[str, str], argv: Sequence[str]) -> int:
    """API worker processes this server was asked to run: uvicorn's
    ``--workers N`` / ``--workers=N`` on the command line, else the
    ``WEB_CONCURRENCY`` env uvicorn (and gunicorn) honour, else 1."""
    value: str | None = None
    for i, arg in enumerate(argv):
        if arg == "--workers" and i + 1 < len(argv):
            value = argv[i + 1]
        elif arg.startswith("--workers="):
            value = arg.split("=", 1)[1]
    if value is None:
        value = environ.get("WEB_CONCURRENCY")
    try:
        return max(1, int(value)) if value is not None else 1
    except ValueError:
        return 1


def check_single_process(environ: Mapping[str, str], argv: Sequence[str]) -> None:
    """P8 I28 (ruling 9): the API must run as ONE process — SSE stream tokens
    (filearr.streamtokens) and the role/grant caches are per-process, so with
    several workers a token minted on one is unknown to another and browser
    streams reconnect-loop. No behaviour change: log an ERROR so it is visible
    in the console Logs panel and the container log."""
    n = configured_worker_count(environ, argv)
    if n > 1:
        logger.error(
            "Filearr's API must run as a single process, but %d workers are "
            "configured (WEB_CONCURRENCY / --workers). Live streams (scan "
            "progress, job events) will fail intermittently. Run one API "
            "process; scale extraction with worker containers instead.",
            n,
        )


SEARCH_RETRY_SECONDS = 15.0


async def prepare_search() -> asyncio.Task | None:
    """Apply the search index settings. When the search server does not answer, the API
    starts without it and the returned task keeps trying; an index with the wrong key
    (``RuntimeError``) still stops the start."""
    try:
        await ensure_index()
        return None
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001 - any client or network error
        logger.warning("Search server not ready, starting without it: %s", exc)

    async def keep_trying() -> None:
        while True:
            await asyncio.sleep(SEARCH_RETRY_SECONDS)
            try:
                await ensure_index()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Search server still not ready: %s", exc)
            else:
                logger.info("Search server is ready")
                return

    return asyncio.create_task(keep_trying())


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Console Logs panel: persist this process's log stream to app_logs.
    # In lifespan (not create_app) so unit tests on ASGITransport — which
    # skip lifespan — never spawn flusher threads against test databases.
    from filearr.logsink import install as install_logsink

    install_logsink("app")
    check_single_process(os.environ, sys.argv)
    # BK-T1: compare the environment's FILEARR_SECRET_KEY (and the step-ca root
    # pin) against the fingerprints recorded IN this database, stamping them on
    # a fresh instance. Deliberately AFTER install_logsink so a mismatch ERROR
    # lands in the console Logs panel too, and deliberately non-fatal — see
    # filearr.keyguard for why a wrong key must not block boot.
    from filearr import keyguard

    await keyguard.run_startup_check()
    # P4-T1: register the code-shipped metadata profiles (idempotent upsert).
    await seed_profiles_to_db()
    # P2-T7: mirror the builtin exclusion presets into preset_bundles and load
    # the operator's custom ones (best-effort: a pre-migration DB just skips).
    await _seed_and_load_presets()
    search_task = await prepare_search()
    # Open the procrastinate pool ONCE for the app's lifetime. The defer
    # helpers used to open/close per call, which not only churned pools but
    # let concurrent requests close the pool under each other (same class as
    # the worker-side AppNotOpen incident, 2026-08-08). With the pool owned
    # here, every open_pool_if_needed() site becomes a no-op passthrough.
    from filearr.worker import proc_app

    await proc_app.open_async()
    yield
    if search_task is not None:
        search_task.cancel()
    await proc_app.close_async()


def create_app() -> FastAPI:
    settings = get_settings()
    # docs_url/redoc_url are None because /api/docs is registered manually
    # below (self-hosted Swagger assets), which also keeps FastAPI from
    # claiming /docs/oauth2-redirect — the /docs prefix belongs to the bundled
    # documentation site mount.
    app = FastAPI(
        title="Filearr",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/api/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    # The frontend build vendors swagger-ui-dist into static/swagger-ui/ and
    # the SPA mount serves it; a dev checkout without a built frontend falls
    # back to FastAPI's default CDN URLs. Checked once — the image is
    # immutable.
    swagger_local = Path("static/swagger-ui/swagger-ui-bundle.js").is_file()

    asset_kwargs = (
        {
            "swagger_js_url": "/swagger-ui/swagger-ui-bundle.js",
            "swagger_css_url": "/swagger-ui/swagger-ui.css",
            "swagger_favicon_url": "/favicon.ico",
        }
        if swagger_local
        else {}
    )

    def swagger_page(openapi_url: str, title: str):
        return get_swagger_ui_html(
            openapi_url=openapi_url,
            title=f"{title} - API docs",
            oauth2_redirect_url=None,
            **asset_kwargs,
        )

    @app.get("/api/docs", include_in_schema=False)
    async def api_docs():
        return swagger_page("/api/openapi.json", app.title)

    # Registered before the mount below, which would otherwise answer it.
    @app.get("/api/llm/v1/docs", include_in_schema=False)
    async def llm_docs():
        return swagger_page("/api/llm/v1/openapi.json", "Filearr LLM tools")

    # Rotated session cookies ride EVERY response (204s, downloads, SSE, error
    # responses) — pure ASGI, header-only, never buffers a body. See
    # security.SessionCookieMiddleware.
    from filearr.security import SessionCookieMiddleware

    app.add_middleware(SessionCookieMiddleware)
    # P8 M5: cookie-authenticated mutations must come from our own origin (or
    # FILEARR_ALLOWED_ORIGINS); Bearer keys are exempt. See filearr.origin_check.
    from filearr.origin_check import OriginCheckMiddleware

    app.add_middleware(OriginCheckMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, cdn_docs=not swagger_local)
    if settings.environment == "development":
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.include_router(v1_router, prefix="/api/v1")
    # LLM tool facade: its OWN sub-app so /api/llm/v1/openapi.json is a trimmed
    # spec containing only the role-gated tools (OpenWebUI/mcpo import it
    # directly). See docs/research/llm-rag-integration.md.
    from filearr.api.llm import llm_app

    app.mount("/api/llm/v1", llm_app)
    # Bundled documentation site (mkdocs build baked into the image at
    # /app/docs-site-html) — the console Help links here so the manual works
    # offline / on-LAN. Must be mounted before the "/" SPA catch-all.
    try:
        app.mount(
            "/docs", StaticFiles(directory="docs-site-html", html=True), name="docs"
        )
    except RuntimeError:
        pass  # dev mode: no bundled docs
    # Built SPA is copied to /app/static in the Docker image
    try:
        app.mount("/", console_app(), name="spa")
    except RuntimeError:
        pass  # dev mode: frontend served by Vite
    return app


app = create_app()
