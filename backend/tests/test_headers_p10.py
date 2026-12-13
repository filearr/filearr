"""P10-T1: cache + security headers on every response, CSP modes, the docs
script hashes, app_version from the image, and the download filename helper.

The pure functions are table-tested; the middleware is exercised through
create_app() with no DB (same wiring pattern as test_docs_serving.py).
"""

from __future__ import annotations

import base64
import hashlib
import re

import httpx
import pytest

from filearr import __version__
from filearr.config import Settings, get_settings
from filearr.headers import (
    IMMUTABLE,
    MAIN_CSP,
    NO_CACHE,
    SWAGGER_ASSETS,
    cache_control_for,
    content_disposition,
    inline_script_hashes,
    security_headers,
)
from filearr.main import create_app

BASELINE = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

RULED_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'self'; "
    "manifest-src 'self'; font-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


# --------------------------------------------------------------------------- #
# cache_control_for                                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # content-hashed: cached forever
        ("/assets/index-Bx12abCD.js", IMMUTABLE),
        ("/assets/Agents-9f8e7d.css", IMMUTABLE),
        ("/assets/fonts/inter-latin.woff2", IMMUTABLE),
        ("/workbox-5a1b2c3d.js", IMMUTABLE),
        # unhashed vendored swagger assets: a day
        ("/swagger-ui/swagger-ui-bundle.js", SWAGGER_ASSETS),
        ("/swagger-ui/swagger-ui.css", SWAGGER_ASSETS),
        # the shell and everything unhashed: always revalidate
        ("/", NO_CACHE),
        ("/index.html", NO_CACHE),
        ("/sw.js", NO_CACHE),
        ("/registerSW.js", NO_CACHE),
        ("/manifest.webmanifest", NO_CACHE),
        ("/favicon.ico", NO_CACHE),
        ("/favicon.svg", NO_CACHE),
        ("/icon-192.png", NO_CACHE),
        ("/icon-512.png", NO_CACHE),
        ("/apple-touch-icon.png", NO_CACHE),
        ("/theme-boot.js", NO_CACHE),
        ("/docs", NO_CACHE),
        ("/docs/", NO_CACHE),
        ("/docs/reference/configuration/", NO_CACHE),
        ("/docs/assets/javascripts/bundle.abc.min.js", NO_CACHE),
        ("/some-unknown.bin", NO_CACHE),
        # look-alikes that are NOT hashed classes
        ("/workbox-5a1b2c3d.js.map", NO_CACHE),
        ("/sub/workbox-5a1b2c3d.js", NO_CACHE),
        ("/assetsfoo.js", NO_CACHE),
        # API: untouched (routes own their caching, e.g. the thumbnail)
        ("/api", None),
        ("/api/v1/version", None),
        ("/api/v1/items/0190/thumb", None),
        ("/api/docs", None),
        ("/api/openapi.json", None),
        ("/api/llm/v1/docs", None),
    ],
)
def test_cache_control_for_path_classes(path, expected):
    assert cache_control_for(path) == expected


@pytest.mark.parametrize("status", [301, 307, 404, 500])
def test_cache_control_never_caches_a_failed_hashed_asset(status):
    # A missing chunk must not be cached for a year (it would defeat the
    # deploy-time chunk recovery); non-2xx static responses revalidate.
    assert cache_control_for("/assets/gone-abc123.js", status) == NO_CACHE
    assert cache_control_for("/swagger-ui/swagger-ui.css", status) == NO_CACHE
    assert cache_control_for("/api/v1/version", status) is None


def test_cache_control_304_keeps_the_class():
    assert cache_control_for("/assets/x-abc.js", 304) == IMMUTABLE


# --------------------------------------------------------------------------- #
# security_headers                                                             #
# --------------------------------------------------------------------------- #


def test_main_csp_is_the_ruled_policy():
    assert MAIN_CSP == RULED_CSP


@pytest.mark.parametrize("path", ["/", "/assets/a.js", "/api/v1/version", "/sw.js"])
def test_security_headers_enforce(path):
    h = security_headers(path, "enforce", ["'sha256-AAA='"])
    for k, v in BASELINE.items():
        assert h[k] == v
    assert h["Content-Security-Policy"] == RULED_CSP
    assert "Content-Security-Policy-Report-Only" not in h
    assert "Strict-Transport-Security" not in h  # Caddy's job, on TLS only


def test_security_headers_report_only_switches_the_header_name():
    h = security_headers("/", "report-only", [])
    assert h["Content-Security-Policy-Report-Only"] == RULED_CSP
    assert "Content-Security-Policy" not in h
    assert all(h[k] == v for k, v in BASELINE.items())


def test_security_headers_off_keeps_the_baseline():
    h = security_headers("/", "off", [])
    assert "Content-Security-Policy" not in h
    assert "Content-Security-Policy-Report-Only" not in h
    assert all(h[k] == v for k, v in BASELINE.items())


@pytest.mark.parametrize("path", ["/api/docs", "/api/llm/v1/docs"])
def test_swagger_pages_get_the_hash_policy(path):
    hashes = ["'sha256-abc='", "'sha256-def='"]
    csp = security_headers(path, "enforce", hashes)["Content-Security-Policy"]
    assert "script-src 'self' 'sha256-abc=' 'sha256-def='; " in csp
    # everything else is the main policy
    assert csp == RULED_CSP.replace(
        "script-src 'self';", "script-src 'self' 'sha256-abc=' 'sha256-def=';"
    )
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]


def test_swagger_cdn_fallback_allows_jsdelivr_only_on_the_docs_page():
    csp = security_headers("/api/docs", "enforce", ["'sha256-x='"], swagger_cdn=True)[
        "Content-Security-Policy"
    ]
    assert "script-src 'self' https://cdn.jsdelivr.net 'sha256-x='" in csp
    assert "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net" in csp
    main = security_headers("/", "enforce", ["'sha256-x='"], swagger_cdn=True)
    assert main["Content-Security-Policy"] == RULED_CSP


def test_docs_site_policy_hashes_and_material_fonts():
    csp = security_headers("/docs/index.html", "enforce", [], site_script_hashes=["'sha256-s='"])[
        "Content-Security-Policy"
    ]
    assert "script-src 'self' 'sha256-s='" in csp
    assert "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com" in csp
    assert "font-src 'self' https://fonts.gstatic.com" in csp
    assert "frame-ancestors 'none'" in csp


def test_inline_script_hashes_skips_src_and_json_scripts():
    html = (
        '<script src="/x.js"></script>'
        '<script id="__config" type="application/json">{"a":1}</script>'
        "<script>alert(1)</script>"
        '<script type="module">go()</script>'
        "<script>alert(1)</script>"
    )

    def h(s: str) -> str:
        return "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"

    assert inline_script_hashes(html) == [h("alert(1)"), h("go()")]


# --------------------------------------------------------------------------- #
# Content-Disposition                                                          #
# --------------------------------------------------------------------------- #


def test_content_disposition_ascii():
    assert content_disposition("filearr-export-1.csv") == (
        'attachment; filename="filearr-export-1.csv"'
    )


def test_content_disposition_non_ascii_has_fallback_and_rfc5987():
    v = content_disposition('Rapport été "final".csv')
    assert v == (
        'attachment; filename="Rapport ete _final_.csv"; '
        "filename*=UTF-8''Rapport%20%C3%A9t%C3%A9%20%22final%22.csv"
    )


def test_content_disposition_strips_control_chars():
    v = content_disposition("a\r\nb.csv")
    assert "\r" not in v and "\n" not in v
    assert v.startswith('attachment; filename="a__b.csv"')


# --------------------------------------------------------------------------- #
# Settings + version                                                           #
# --------------------------------------------------------------------------- #


def test_csp_mode_setting_validated(monkeypatch):
    monkeypatch.delenv("FILEARR_CSP_MODE", raising=False)
    assert Settings().csp_mode == "enforce"
    monkeypatch.setenv("FILEARR_CSP_MODE", "Report-Only")
    assert Settings().csp_mode == "report-only"
    monkeypatch.setenv("FILEARR_CSP_MODE", "off")
    assert Settings().csp_mode == "off"
    monkeypatch.setenv("FILEARR_CSP_MODE", "loose")
    with pytest.raises(ValueError):
        Settings()


def test_app_version_env_and_fallback(monkeypatch):
    from filearr.buildinfo import app_version

    monkeypatch.delenv("FILEARR_VERSION", raising=False)
    assert app_version() == __version__
    monkeypatch.setenv("FILEARR_VERSION", "   ")
    assert app_version() == __version__
    monkeypatch.setenv("FILEARR_VERSION", "v1.4.2")
    assert app_version() == "v1.4.2"


# --------------------------------------------------------------------------- #
# Middleware integration (create_app, no DB)                                   #
# --------------------------------------------------------------------------- #


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A built-SPA + docs-site layout in a scratch cwd, auth off."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FILEARR_CSP_MODE", raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", False)
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "swagger-ui").mkdir()
    (static / "index.html").write_text("<html><body>shell</body></html>")
    (static / "assets" / "index-abc123.js").write_text("console.log(1)")
    (static / "workbox-1a2b3c.js").write_text("// wb")
    (static / "sw.js").write_text("// sw")
    (static / "manifest.webmanifest").write_text("{}")
    (static / "swagger-ui" / "swagger-ui-bundle.js").write_text("// bundle")
    (static / "swagger-ui" / "swagger-ui.css").write_text("/* css */")
    docs = tmp_path / "docs-site-html"
    docs.mkdir()
    (docs / "index.html").write_text("<html><script>__md_scope=1</script><h1>manual</h1></html>")
    yield settings
    get_settings.cache_clear()


def _assert_baseline(r):
    for k, v in BASELINE.items():
        assert r.headers[k] == v, (r.url, k)
    assert "strict-transport-security" not in r.headers


async def test_middleware_static_classes(site):
    async with _client(create_app()) as c:
        r = await c.get("/assets/index-abc123.js")
        assert r.status_code == 200
        assert r.headers["cache-control"] == IMMUTABLE
        _assert_baseline(r)
        assert r.headers["content-security-policy"] == RULED_CSP

        r = await c.get("/workbox-1a2b3c.js")
        assert r.headers["cache-control"] == IMMUTABLE

        for p in ("/", "/index.html", "/sw.js", "/manifest.webmanifest"):
            r = await c.get(p)
            assert r.status_code == 200, p
            assert r.headers["cache-control"] == NO_CACHE, p
            _assert_baseline(r)

        r = await c.get("/swagger-ui/swagger-ui.css")
        assert r.headers["cache-control"] == SWAGGER_ASSETS

        # a missing hashed chunk is NOT cached immutably
        r = await c.get("/assets/missing-zzz.js")
        assert r.status_code == 404
        assert r.headers["cache-control"] == NO_CACHE
        _assert_baseline(r)


async def test_middleware_api_json_gets_security_but_no_cache_header(site):
    async with _client(create_app()) as c:
        r = await c.get("/api/v1/version")
        assert r.status_code == 200
        assert "cache-control" not in r.headers
        _assert_baseline(r)
        assert r.headers["content-security-policy"] == RULED_CSP


async def test_middleware_keeps_a_route_set_cache_control(site):
    # The thumbnail route sets its own immutable header; the middleware must
    # never override a header a route already chose.
    from fastapi.responses import Response

    app = create_app()

    @app.get("/api/v1/_probe_thumb")
    async def _probe():
        return Response(
            b"x",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "X-Frame-Options": "SAMEORIGIN",
            },
        )

    # routes registered after the SPA mount would be shadowed; move it first
    app.router.routes.insert(0, app.router.routes.pop())
    async with _client(app) as c:
        r = await c.get("/api/v1/_probe_thumb")
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert r.headers["x-frame-options"] == "SAMEORIGIN"
        assert r.headers.get_list("x-frame-options") == ["SAMEORIGIN"]
        assert r.headers["x-content-type-options"] == "nosniff"


_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


def _sha(s: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"


@pytest.mark.parametrize("path", ["/api/docs", "/api/llm/v1/docs"])
async def test_swagger_page_csp_hash_matches_served_inline_script(site, path):
    async with _client(create_app()) as c:
        r = await c.get(path)
        assert r.status_code == 200, r.text
        scripts = _SCRIPT_RE.findall(r.text)
        assert scripts, "swagger page has an inline init script"
        csp = r.headers["content-security-policy"]
        script_src = csp.split("script-src ", 1)[1].split(";", 1)[0]
        for s in scripts:
            assert _sha(s) in script_src.split(), (path, script_src)
        assert "'unsafe-inline'" not in script_src
        assert "cdn.jsdelivr.net" not in csp  # local swagger assets present
        _assert_baseline(r)


async def test_llm_redoc_is_not_served(site):
    async with _client(create_app()) as c:
        r = await c.get("/api/llm/v1/redoc")
        assert r.status_code == 404


async def test_docs_site_csp_hashes_its_inline_scripts(site):
    async with _client(create_app()) as c:
        r = await c.get("/docs/")
        assert r.status_code == 200
        assert r.headers["cache-control"] == NO_CACHE
        assert _sha("__md_scope=1") in r.headers["content-security-policy"]


async def test_report_only_mode_switches_header_name(site, monkeypatch):
    monkeypatch.setattr(site, "csp_mode", "report-only")
    async with _client(create_app()) as c:
        r = await c.get("/")
        assert r.headers["content-security-policy-report-only"] == RULED_CSP
        assert "content-security-policy" not in r.headers
        _assert_baseline(r)


async def test_off_mode_sends_no_csp(site, monkeypatch):
    monkeypatch.setattr(site, "csp_mode", "off")
    async with _client(create_app()) as c:
        r = await c.get("/api/v1/version")
        assert "content-security-policy" not in r.headers
        assert "content-security-policy-report-only" not in r.headers
        _assert_baseline(r)


async def test_version_endpoint_reports_image_version(site, monkeypatch):
    monkeypatch.setenv("FILEARR_VERSION", "v9.9.9")
    async with _client(create_app()) as c:
        r = await c.get("/api/v1/version")
        assert r.json()["app_version"] == "v9.9.9"
        r = await c.get("/api/v1/health")
        assert r.json()["version"] == "v9.9.9"
    monkeypatch.delenv("FILEARR_VERSION")
    async with _client(create_app()) as c:
        r = await c.get("/api/v1/version")
        assert r.json()["app_version"] == __version__


def test_about_application_section_uses_app_version(monkeypatch):
    from filearr.about import application_section

    monkeypatch.setenv("FILEARR_VERSION", "v2.0.0-rc1")
    assert application_section(build={"id": "x"})["app_version"] == "v2.0.0-rc1"
