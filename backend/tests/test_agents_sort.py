"""P9 T5 (ruling 7) — server sort on ``GET /agents``.

``sort`` ∈ {name, hostname, platform, status, version, created_at, last_seen}
and ``order`` ∈ {asc, desc} map through the shared ``api/_sort.py`` whitelist
onto ``ORDER BY <col> <dir> NULLS LAST, id <dir>``: every key in both
directions, nulls last either way, offset paging stable across ties, a 422
``{code: "bad_sort"}`` for anything off the whitelist, and the default order
(no ``sort``) unchanged — newest first.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import agentsync
from filearr import db as db_mod
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import Agent

BACKEND_DIR = Path(__file__).resolve().parent.parent
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def client(pg_uri, monkeypatch):
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM agents"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "agents_enabled", True)
    app = create_app()

    async def _s():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _s
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, maker
    app.dependency_overrides.clear()
    await engine.dispose()


# Deliberate ties (platform, status, version, hostname) and nulls (version,
# last_seen) so the id tiebreak and NULLS LAST both carry weight.
_SEED = [
    # name, hostname, platform, state, version, last_seen offset (min) or None
    ("delta", "h-b", "linux", "active", "1.2.0", 5),
    ("alpha", "h-a", "windows", "pending", None, None),
    ("echo", "h-b", "linux", "revoked", "1.0.0", 30),
    ("bravo", "h-c", "macos", "active", "1.2.0", None),
    ("charlie", "h-a", "linux", "active", None, 1),
    ("foxtrot", "h-d", "windows", "pending", "1.1.0", 10),
    ("golf", "h-c", "linux", "active", "1.2.0", 5),
]


async def _seed(maker) -> list[Agent]:
    agents = []
    async with maker() as s:
        for i, (name, host, plat, state, ver, seen) in enumerate(_SEED):
            a = Agent(
                id=uuid.uuid4(),
                name=name,
                hostname=host,
                platform=plat,
                agent_version=ver,
                cert_fingerprint=None if state == "pending" else f"fp-{i}",
                revoked_at=T0 if state == "revoked" else None,
                last_seen_at=None if seen is None else T0 - timedelta(minutes=seen),
                created_at=T0 + timedelta(hours=i),
            )
            s.add(a)
            agents.append(a)
        await s.commit()
    return agents


_KEY = {
    "name": lambda a: a.name,
    "hostname": lambda a: a.hostname,
    "platform": lambda a: a.platform,
    "status": agentsync.agent_status,
    "version": lambda a: a.agent_version,
    "created_at": lambda a: a.created_at,
    "last_seen": lambda a: a.last_seen_at,
}


def _expected(agents: list[Agent], key: str, order: str) -> list[str]:
    """ORDER BY key <order> NULLS LAST, id <order> — computed in Python. (The
    seed's text values are plain lowercase ASCII, so any collation agrees.)"""
    get = _KEY[key]
    present = [a for a in agents if get(a) is not None]
    missing = [a for a in agents if get(a) is None]
    desc = order == "desc"
    present.sort(key=lambda a: (get(a), a.id), reverse=desc)
    missing.sort(key=lambda a: a.id, reverse=desc)
    return [str(a.id) for a in present + missing]


async def _ids(c, query: str) -> list[str]:
    r = await c.get(f"/api/v1/agents?limit=200{query}")
    assert r.status_code == 200, r.text
    return [a["id"] for a in r.json()["items"]]


@pytest.mark.parametrize("key", sorted(_KEY))
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_each_key_each_direction(client, key, order):
    c, maker = client
    agents = await _seed(maker)
    assert await _ids(c, f"&sort={key}&order={order}") == _expected(agents, key, order)


@pytest.mark.parametrize("key", ["last_seen", "version"])
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_nulls_last_both_directions(client, key, order):
    c, maker = client
    agents = await _seed(maker)
    by_id = {str(a.id): a for a in agents}
    ids = await _ids(c, f"&sort={key}&order={order}")
    flags = [_KEY[key](by_id[i]) is None for i in ids]
    first_null = flags.index(True)
    assert all(flags[first_null:]) and not any(flags[:first_null])


async def test_sort_without_order_is_ascending(client):
    c, maker = client
    agents = await _seed(maker)
    assert await _ids(c, "&sort=name") == _expected(agents, "name", "asc")


@pytest.mark.parametrize("key", ["platform", "status", "version", "hostname"])
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_offset_paging_is_stable_across_ties(client, key, order):
    """Pages of 2 stitched together are exactly the one-shot order: no row is
    repeated or skipped at a page edge that falls inside a run of ties."""
    c, maker = client
    agents = await _seed(maker)
    stitched: list[str] = []
    for offset in range(0, len(agents), 2):
        r = await c.get(f"/api/v1/agents?limit=2&offset={offset}&sort={key}&order={order}")
        assert r.status_code == 200
        assert r.json()["total"] == len(agents)
        stitched += [a["id"] for a in r.json()["items"]]
    assert stitched == _expected(agents, key, order)
    assert len(set(stitched)) == len(agents)


async def test_default_order_unchanged_newest_first(client):
    c, maker = client
    agents = await _seed(maker)
    newest_first = [str(a.id) for a in sorted(agents, key=lambda a: a.created_at, reverse=True)]
    assert await _ids(c, "") == newest_first
    assert await _ids(c, "&sort=created_at&order=desc") == newest_first


@pytest.mark.parametrize(
    "query",
    [
        "sort=bogus",
        "sort=online",
        "sort=NAME",
        "sort=id",
        "sort=name&order=up",
        "sort=name&order=DESC",
        "order=sideways",
        "sort=",
    ],
)
async def test_bad_sort_or_order_is_422(client, query):
    c, _ = client
    r = await c.get(f"/api/v1/agents?{query}")
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "bad_sort"
    assert isinstance(detail["message"], str) and detail["message"]
