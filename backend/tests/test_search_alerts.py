"""Alerts for new files that match a saved search (filearr.search_alerts)."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from filearr import search_alerts as sa_mod
from filearr.alerts import ops
from filearr.config import get_settings
from filearr.db import get_session
from filearr.main import create_app
from filearr.models import AlertEvent, AlertRule, Item, Library, SavedSearch
from tests.test_move_detection import session  # noqa: F401


class FakeIndex:
    """Answers like Meilisearch for the checksum clause; ``extra`` hits share a checksum."""

    def __init__(self, items):
        self.items, self.calls = items, []

    async def search(self, q, *, filter, offset, limit, **kw):
        self.calls.append((q, filter, kw))
        hashes = set(re.findall(r"'(h[^']*)'", filter.split("quick_hash IN ")[1]))
        hits = [{"id": i} for i, name, h in self.items if h in hashes and q in name]
        return SimpleNamespace(hits=hits[offset : offset + limit])


@pytest.fixture
async def central(session, monkeypatch):  # noqa: F811
    from filearr import db

    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", maker)
    await session.execute(delete(SavedSearch))
    await session.execute(delete(AlertEvent))
    await ops.seed_system_alert_rules(maker)
    await session.execute(
        update(AlertRule).where(AlertRule.name == ops.SAVED_SEARCH_RULE_NAME).values(enabled=True)
    )
    await session.commit()
    lib = Library(name=f"sa-{datetime.now().timestamp()}", root_path="/sa", enabled_categories=[])
    session.add(lib)
    await session.commit()
    session.lib = lib
    return session


async def _add(s, name: str, hashed=True) -> Item:
    item = Item(
        library_id=s.lib.id, path=f"/sa/{name}", rel_path=name, filename=name, extension="mkv",
        size=1, mtime=datetime(2020, 1, 1, tzinfo=UTC), quick_hash=f"h{name}" if hashed else None,
    )
    s.add(item)
    await s.commit()
    return item


async def _search(s, name="Trunks", q="trunk", **kw) -> SavedSearch:
    row = SavedSearch(
        name=name, params={"q": q}, alert_params={"q": q, **kw},
        alert_through=datetime.now(UTC) - timedelta(minutes=5),
    )
    s.add(row)
    await s.commit()
    return row


async def _run(s, *items, later=timedelta(minutes=20)):
    index = FakeIndex([(str(i.id), i.filename, i.quick_hash) for i in items])
    out = await sa_mod.run(index, now=datetime.now(UTC) + later)
    return out, index


async def _messages(s) -> list[str]:
    rows = await s.execute(
        select(AlertEvent).where(AlertEvent.event_type == ops.SAVED_SEARCH_EVENT)
    )
    return [e.payload["message"] for e in rows.scalars()]


async def test_new_match_alerts_once(central):
    await _search(central)
    a, b = await _add(central, "trunk one.mkv"), await _add(central, "other.mkv")
    out, index = await _run(central, a, b)
    assert out == {"searches": 1, "alerts": 1}
    assert await _messages(central) == [
        '1 new file matches the saved search "Trunks": trunk one.mkv'
    ]
    assert index.calls[0][2]["matching_strategy"] == "all"
    out, _ = await _run(central, a, b, later=timedelta(minutes=40))
    assert out["alerts"] == 0


async def test_files_from_before_do_not_alert(central):
    old = await _add(central, "trunk old.mkv")
    row = await _search(central)
    row.alert_through = datetime.now(UTC) + timedelta(seconds=1)
    await central.commit()
    out, _ = await _run(central, old)
    assert out["alerts"] == 0


async def test_an_older_file_with_the_same_contents_is_not_named(central):
    await _search(central)
    new = await _add(central, "trunk new.mkv")
    index = FakeIndex([
        ("00000000-0000-7000-8000-000000000000", "trunk old.mkv", new.quick_hash),
        (str(new.id), new.filename, new.quick_hash),
    ])
    await sa_mod.run(index, now=datetime.now(UTC) + timedelta(minutes=20))
    [message] = await _messages(central)
    assert message.startswith("1 new file ")


async def test_waits_for_a_file_that_is_not_read_yet(central):
    await _search(central)
    a = await _add(central, "trunk slow.mkv", hashed=False)
    assert (await _run(central))[0]["alerts"] == 0
    a.quick_hash = "hslow"
    await central.commit()
    assert (await _run(central, a, later=timedelta(minutes=40)))[0]["alerts"] == 1


async def test_a_file_that_is_never_read_does_not_hold_alerts_for_ever(central):
    await _search(central)
    await _add(central, "trunk broken.mkv", hashed=False)
    b = await _add(central, "trunk fine.mkv")
    assert (await _run(central, b))[0]["alerts"] == 0
    assert (await _run(central, b, later=timedelta(hours=30)))[0]["alerts"] == 1


async def test_filters_of_the_search_apply(central):
    await _search(central, extension="mkv", size_gte="10", file_category="video", semantic="0.5")
    a = await _add(central, "trunk.mkv")
    _, index = await _run(central, a)
    _, clause, kw = index.calls[0]
    for part in ("extension = 'mkv'", "size >= 10", "file_category = 'video'"):
        assert part in clause
    assert "is_sidecar = false" in clause
    assert "hybrid" not in kw


async def test_one_broken_search_does_not_stop_the_others(central):
    await _search(central, name="Bad", geo_lat="1")
    await _search(central, name="Good")
    a = await _add(central, "trunk.mkv")
    out, _ = await _run(central, a)
    assert out["alerts"] == 1


async def test_many_matches_are_counted_not_listed(central):
    await _search(central)
    items = [await _add(central, f"trunk {n}.mkv") for n in range(7)]
    await _run(central, *items)
    [message] = await _messages(central)
    assert message.startswith("7 new files match the saved search") and "and 2 more" in message


async def test_switch_is_for_administrators_and_starts_from_now(central, monkeypatch):
    maker = async_sessionmaker(central.bind, expire_on_commit=False)
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    app = create_app()

    async def _session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        body = {"name": "S", "params": {"q": "x"}}
        made = (await c.post("/api/v1/saved-searches", json=body)).json()
        assert made["alert"] is False
        url = f"/api/v1/saved-searches/{made['id']}/alert"
        r = await c.put(url, json={"params": {"q": "x", "nope": "1"}})
        assert r.status_code == 422
        r = await c.put(url, json={"params": {"q": "x", "geo_lat": "1"}})
        assert r.status_code == 422
        r = await c.put(url, json={"params": {"q": "x", "size_gte": "5"}})
        assert r.status_code == 200 and r.json()["alert"] is True
        row = await central.get(SavedSearch, made["id"])
        assert datetime.now(UTC) - row.alert_through < timedelta(minutes=1)
        # Other parameters are another search: the alert would no longer fit.
        r = await c.patch(f"/api/v1/saved-searches/{made['id']}", json={"params": {"q": "y"}})
        assert r.json()["alert"] is False
        await c.put(url, json={"params": {"q": "y"}})
        r = await c.request("DELETE", url)
        assert r.status_code == 200 and r.json()["alert"] is False
        monkeypatch.setattr(get_settings(), "auth_enabled", True)
        assert (await c.put(url, json={"params": {"q": "x"}})).status_code in (401, 403)
