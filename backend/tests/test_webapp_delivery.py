"""Delivery of the built console: what browsers may keep, and what it may run."""

from __future__ import annotations

import pytest

from filearr.config import get_settings
from filearr.main import create_app

from .test_docs_serving import _make_client, app_factory  # noqa: F401 - fixture


@pytest.fixture
def console(app_factory):  # noqa: F811
    static = app_factory / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>" + "x" * 2000 + "</html>", encoding="utf-8")
    (static / "sw.js").write_text("// sw", encoding="utf-8")
    (static / "assets" / "index-AbCd1234.js").write_text("let a=1;" * 500, encoding="utf-8")
    docs = app_factory / "docs-site-html"
    docs.mkdir()
    (docs / "index.html").write_text("<script>inline()</script>", encoding="utf-8")
    return _make_client(create_app())


async def test_only_hashed_files_are_kept(console):
    async with console as c:
        r = await c.get("/assets/index-AbCd1234.js")
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
        for path in ("/", "/index.html", "/sw.js"):
            r = await c.get(path)
            assert r.headers["cache-control"] == "no-cache", path
            again = await c.get(path, headers={"If-None-Match": r.headers["etag"]})
            assert again.status_code == 304, path
            assert again.headers["cache-control"] == "no-cache"
        # A chunk an update removed must not be remembered as missing.
        gone = await c.get("/assets/old-00000000.js")
        assert gone.status_code == 404 and "immutable" not in gone.headers.get("cache-control", "")


async def test_text_is_compressed_without_a_proxy(console):
    async with console as c:
        r = await c.get("/assets/index-AbCd1234.js", headers={"Accept-Encoding": "gzip"})
        assert r.headers["content-encoding"] == "gzip"
        assert int(r.headers["content-length"]) < 400
        assert r.text == "let a=1;" * 500


async def test_security_headers(console, monkeypatch):
    async with console as c:
        csp = (await c.get("/")).headers["content-security-policy"]
        assert "script-src 'self';" in csp and "frame-ancestors 'self'" in csp
        # The map's optional background tiles come from a host each person picks.
        assert "img-src 'self' data: blob: https:;" in csp and "connect-src 'self';" in csp
        # Every response says who may frame it and how to treat its type.
        for path in ("/docs/", "/api/docs", "/api/llm/v1/docs", "/api/v1/nope"):
            h = (await c.get(path)).headers
            assert h["content-security-policy"].endswith("frame-ancestors 'self'"), path
            assert h["cross-origin-opener-policy"] == "same-origin"
            assert "camera=()" in h["permissions-policy"]
            assert h["x-content-type-options"] == "nosniff"
            assert h["referrer-policy"] == "same-origin"
        monkeypatch.setattr(get_settings(), "frame_ancestors", "'self' https://dash.example")
        csp = (await c.get("/")).headers["content-security-policy"]
        assert csp.endswith("frame-ancestors 'self' https://dash.example")


async def test_docs_pages_run_no_script_from_elsewhere(app_factory):  # noqa: F811
    swagger = app_factory / "static" / "swagger-ui"
    swagger.mkdir(parents=True)
    (swagger / "swagger-ui-bundle.js").write_text("//", encoding="utf-8")
    docs = app_factory / "docs-site-html"
    docs.mkdir()
    (docs / "index.html").write_text("<script>inline()</script>", encoding="utf-8")
    async with _make_client(create_app()) as c:
        for path in ("/docs/", "/api/docs", "/api/llm/v1/docs"):
            r = await c.get(path)
            assert r.status_code == 200, path
            csp = r.headers["content-security-policy"]
            assert csp.startswith("script-src 'self' 'unsafe-inline';"), path
            assert "https://cdn" not in r.text, path
        assert (await c.get("/api/llm/v1/redoc")).status_code == 404
        assert (await c.get("/api/llm/v1/openapi.json")).status_code == 200


async def test_https_only_is_a_choice(console, monkeypatch):
    async with console as c:
        assert "strict-transport-security" not in (await c.get("/")).headers
        monkeypatch.setattr(get_settings(), "hsts_seconds", 86400)
        for path in ("/", "/api/v1/nope"):
            assert (await c.get(path)).headers["strict-transport-security"] == "max-age=86400"
