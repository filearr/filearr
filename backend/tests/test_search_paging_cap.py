"""Review-3 A7: search must not hand out a cursor past Meili's maxTotalHits.

Live: "movie" reported 34,177 hits, but every page past offset 1000 came back
empty because pagination.maxTotalHits was never set. The ceiling is now a
setting; the API stops the cursor at it and flags ``truncated``.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from filearr.api.search import _encode_cursor
from filearr.config import get_settings
from filearr.main import create_app


class _Index:
    def __init__(self, total):
        self._total = total

    async def search(self, q, **kwargs):
        return SimpleNamespace(
            hits=[], estimated_total_hits=self._total, facet_distribution={}
        )


class _Client:
    def __init__(self, total):
        self._total = total

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def index(self, name):
        return _Index(self._total)


def _transport(monkeypatch, total, ceiling):
    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s, "auth_enabled", False)
    monkeypatch.setattr(s, "frecency_enabled", False)
    monkeypatch.setattr(s, "meili_max_total_hits", ceiling)
    monkeypatch.setattr("filearr.api.search.client", lambda: _Client(total))
    return httpx.ASGITransport(app=create_app())


async def _get(transport, offset, limit=50):
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/v1/search",
            params={"q": "movie", "limit": limit, "cursor": _encode_cursor(offset)},
        )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_cursor_stops_at_the_ceiling_and_reports_truncated(monkeypatch):
    t = _transport(monkeypatch, total=34_177, ceiling=1_000)
    mid = await _get(t, 900)
    assert mid["next_cursor"] is not None and mid["truncated"] is False
    last = await _get(t, 950)
    assert last["next_cursor"] is None
    assert last["truncated"] is True
    assert last["total"] == 34_177


@pytest.mark.asyncio
async def test_small_result_set_is_never_truncated(monkeypatch):
    t = _transport(monkeypatch, total=120, ceiling=1_000)
    last = await _get(t, 100)
    assert last["next_cursor"] is None and last["truncated"] is False


def test_default_ceiling_is_well_above_meili_default():
    from filearr.config import Settings

    assert Settings().meili_max_total_hits >= 100_000
