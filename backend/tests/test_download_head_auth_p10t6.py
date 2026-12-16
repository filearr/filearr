"""P10-T6 (ruling 12): the HEAD download probes authenticate exactly like GET.

Every download endpoint the console probes with HEAD (export artifact, backup
dump, canned report, custom report) shares its GET's dependencies, so an
anonymous caller gets the same 401 and an under-scoped key the same 403 on both
methods — the probe is never a way around the gate."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr import db as db_mod
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import ApiKey
from filearr.security import generate_key

BACKEND_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
async def client(pg_uri, monkeypatch):
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
    engine = create_async_engine(pg_uri.replace("postgresql://", "postgresql+psycopg://", 1))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    get_settings.cache_clear()
    monkeypatch.setattr(get_settings(), "auth_enabled", True)
    app = create_app()

    async def _s():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _s
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c, maker
    app.dependency_overrides.clear()
    await engine.dispose()


async def _key(maker, scopes: list[str]) -> dict:
    full, prefix, key_hash = generate_key()
    async with maker() as s:
        s.add(ApiKey(name=f"k-{uuid.uuid4().hex[:6]}", prefix=prefix, key_hash=key_hash,
                     scopes=scopes))
        await s.commit()
    return {"Authorization": f"Bearer {full}"}


# (path, scopes one level short of what the route needs)
CASES = [
    (f"/api/v1/exports/{uuid.uuid4()}/download", []),  # download -> read
    ("/api/v1/system/backups/filearr-20260101T000000Z", ["write"]),  # admin
    ("/api/v1/reports/largest_files?format=csv", []),  # search_metadata -> read
    (f"/api/v1/custom-reports/{uuid.uuid4()}/run?format=csv", ["read"]),  # write
]


@pytest.mark.parametrize(("path", "_scopes"), CASES)
async def test_head_is_401_without_credentials_like_get(client, path, _scopes):
    c, _maker = client
    g = await c.get(path)
    h = await c.head(path)
    assert g.status_code == 401, g.text
    assert h.status_code == 401
    assert h.content == b""


@pytest.mark.parametrize(("path", "scopes"), CASES)
async def test_head_is_403_for_an_underscoped_key_like_get(client, path, scopes):
    c, maker = client
    headers = await _key(maker, scopes)
    g = await c.get(path, headers=headers)
    h = await c.head(path, headers=headers)
    assert g.status_code == 403, g.text
    assert h.status_code == 403
    assert h.content == b""
