"""The short forms of /stats and /search that single pages use."""

from __future__ import annotations

import pytest

from filearr.api import search as search_api
from tests.test_stats_bounded import client  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_stats_can_return_one_section(client):  # noqa: F811
    body = (await client.get("/api/v1/stats", params={"only": "extract_errors"})).json()
    assert body == {"extract_errors": {}, "degraded": {}}
    assert (await client.get("/api/v1/stats", params={"only": "nope"})).status_code == 422


async def test_map_points_ask_for_little(client, monkeypatch):  # noqa: F811
    asked = {}

    class _Index:
        async def search(self, q, **kw):
            asked.update(kw)

            class R:
                estimated_total_hits = 1
                hits = [{"id": "1", "title": "Rome", "_geo": {"lat": 1, "lng": 2}}]
                facet_distribution = None
                facet_stats = None

            return R()

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        def index(self, _uid):
            return _Index()

    monkeypatch.setattr(search_api, "client", _Client)
    body = (
        await client.get("/api/v1/search", params={"points": "true", "search_in": "names"})
    ).json()
    assert body["hits"] == [{"id": "1", "title": "Rome", "_geo": {"lat": 1, "lng": 2}}]
    assert asked["facets"] is None
    assert asked["attributes_to_retrieve"] == list(search_api.POINT_ATTRS)
    assert "attributes_to_highlight" not in asked and "crop_length" not in asked
    assert "attributes_to_search_on" in asked
    assert "points" not in search_api.SEARCH_PARAM_NAMES


async def test_every_report_is_listed_under_a_heading(client):  # noqa: F811
    from filearr.reports import CANNED_REPORTS, LISTING

    assert set(LISTING) == set(CANNED_REPORTS)
    listed = (await client.get("/api/v1/reports")).json()["reports"]
    assert [r["id"] for r in listed] == list(LISTING)
    assert all(len(r["summary"]) < 80 for r in listed)
