"""P9-T7 — Postgres↔Meili reconciliation sweep.

Pure diff/cap planner tests plus integration tests driving ``run_reconcile_sweep``
against a throwaway pgserver Postgres with an in-memory fake Meili client. Covers:
count-match no-op, missing-doc repair, orphan deletion, busy-queue skip (real
``procrastinate_jobs`` SQL), cap + carry-over, and the ``/api/stats`` meili
snapshot. The sweep must NEVER write Postgres."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from filearr.tasks.reconcile import ReconcilePlan, plan_reconcile  # noqa: E402


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


# --------------------------------------------------------------------------- #
# Fake Meili client (stateful, in-memory)                                     #
# --------------------------------------------------------------------------- #
class FakeStore:
    def __init__(self, ids=()):
        self.docs: dict[str, dict] = {i: {"id": i} for i in ids}


class FakeIndex:
    def __init__(self, store: FakeStore):
        self.store = store

    async def get_stats(self):
        return SimpleNamespace(number_of_documents=len(self.store.docs), is_indexing=False)

    async def get_documents(self, *, ids=None, offset=0, limit=20, fields=None):
        rows = [self.store.docs[k] for k in sorted(self.store.docs) if ids is None or k in ids]
        page = rows[offset : offset + limit]
        results = [{"id": d["id"]} for d in page] if fields == ["id"] else page
        return SimpleNamespace(results=results, offset=offset, limit=limit, total=len(rows))

    async def add_documents(self, docs, primary_key=None):
        for d in docs:
            self.store.docs[d["id"]] = d

    async def delete_documents(self, ids):
        for i in ids:
            self.store.docs.pop(i, None)


class FakeClient:
    def __init__(self, store: FakeStore, healthy=True):
        self.store = store
        self.healthy = healthy

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def index(self, name):
        return FakeIndex(self.store)

    async def health(self):
        return SimpleNamespace(status="available" if self.healthy else "unavailable")


# --------------------------------------------------------------------------- #
# Pure planner                                                                 #
# --------------------------------------------------------------------------- #
def test_plan_in_sync_is_empty():
    plan = plan_reconcile({"a", "b"}, {"a", "b"}, max_fixes=100)
    assert plan == ReconcilePlan([], [], 0, 0, 0)
    assert not plan.capped


def test_plan_detects_missing_and_orphans():
    pg = {"a", "b", "c"}
    meili = {"b", "c", "x"}  # missing: a ; orphan: x
    plan = plan_reconcile(pg, meili, max_fixes=100)
    assert plan.to_upsert == ["a"]
    assert plan.to_delete == ["x"]
    assert plan.missing_total == 1 and plan.orphan_total == 1
    assert plan.carried == 0


def test_plan_caps_and_carries_deletes_first():
    pg = {"a", "b"}  # both missing from meili
    meili = {"x", "y", "z"}  # all orphans
    plan = plan_reconcile(pg, meili, max_fixes=2)
    # orphan deletes are budgeted before missing upserts
    assert plan.to_delete == ["x", "y"]
    assert plan.to_upsert == []
    assert plan.missing_total == 2 and plan.orphan_total == 3
    # carried = (3-2 orphans) + (2-0 missing) = 3
    assert plan.carried == 3 and plan.capped


def test_plan_cap_spills_budget_into_upserts():
    pg = {"a", "b", "c"}  # missing from meili
    meili = {"x"}  # one orphan
    plan = plan_reconcile(pg, meili, max_fixes=2)
    assert plan.to_delete == ["x"]  # 1 delete
    assert plan.to_upsert == ["a"]  # 1 upsert (remaining budget)
    assert plan.carried == 2  # b, c deferred


# --------------------------------------------------------------------------- #
# Integration: real Postgres + fake Meili                                     #
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def recon_pg(module_db):
    return module_db


@pytest.fixture
async def recon(recon_pg, monkeypatch):
    import filearr.meili_stats as stats_mod
    import filearr.search as search_mod
    import filearr.tasks.reconcile as recon_mod
    from filearr.models import Base

    engine = create_async_engine(_psycopg3(recon_pg.get_uri()))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("DELETE FROM items"))
        await conn.execute(text("DELETE FROM libraries"))
        await conn.execute(text("DROP TABLE IF EXISTS procrastinate_jobs"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(recon_mod, "SessionLocal", maker)

    store = FakeStore()

    def factory():
        return FakeClient(store)

    monkeypatch.setattr(search_mod, "client", factory)
    monkeypatch.setattr(recon_mod, "client", factory)
    monkeypatch.setattr(stats_mod, "client", factory)

    try:
        yield SimpleNamespace(maker=maker, store=store, engine=engine)
    finally:
        await engine.dispose()


async def _mk_library(maker):
    from filearr.models import Library

    async with maker() as s:
        lib = Library(name="lib", root_path="/d")
        s.add(lib)
        await s.commit()
        return lib.id


async def _mk_item(maker, library_id, rel_path, *, status="active"):
    from filearr.models import Item

    async with maker() as s:
        item = Item(
            library_id=library_id,
            file_category="video", file_group="video",
            status=status,
            path=f"/d/{rel_path}",
            rel_path=rel_path,
            filename=rel_path,
            extension="mp4",
            size=1,
            mtime=datetime.now(UTC),
            metadata_={},
        )
        s.add(item)
        await s.commit()
        return str(item.id)


async def _active_ids(maker):
    from sqlalchemy import select

    from filearr.models import Item, ItemStatus

    async with maker() as s:
        rows = (
            await s.execute(select(Item.id).where(Item.status == ItemStatus.active))
        ).scalars()
        return {str(r) for r in rows}


async def test_count_match_is_noop(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    b = await _mk_item(recon.maker, lib, "b.mp4")
    recon.store.docs = {a: {"id": a}, b: {"id": b}}

    out = await run_reconcile_sweep()
    assert out["status"] == "in_sync"
    assert out["postgres"] == out["meili"] == 2
    # store untouched
    assert set(recon.store.docs) == {a, b}


async def test_missing_doc_is_repaired(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    b = await _mk_item(recon.maker, lib, "b.mp4")
    # Meili is missing b entirely (a lost index_sync batch).
    recon.store.docs = {a: {"id": a}}

    out = await run_reconcile_sweep()
    assert out["status"] == "repaired"
    assert out["upserted"] == 1 and out["deleted"] == 0
    assert set(recon.store.docs) == {a, b}
    # the repaired doc is a full projection, not just an id stub
    assert recon.store.docs[b]["rel_path"] == "b.mp4"


async def test_orphan_doc_is_deleted(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    # a tombstoned item must NOT be indexed; its stale doc is an orphan.
    gone = await _mk_item(recon.maker, lib, "gone.mp4", status="missing")
    orphan = "deadbeef-0000-0000-0000-000000000000"
    recon.store.docs = {a: {"id": a}, gone: {"id": gone}, orphan: {"id": orphan}}

    out = await run_reconcile_sweep()
    assert out["status"] == "repaired"
    assert out["deleted"] == 2 and out["upserted"] == 0
    assert set(recon.store.docs) == {a}
    assert set(recon.store.docs) == await _active_ids(recon.maker)


async def test_cap_limits_work_and_carries_over(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    ids = [await _mk_item(recon.maker, lib, f"f{i}.mp4") for i in range(5)]
    recon.store.docs = {}  # everything missing

    out = await run_reconcile_sweep(max_fixes=2)
    assert out["status"] == "repaired"
    assert out["upserted"] == 2
    assert out["carried"] == 3 and out["capped"] is True
    assert len(recon.store.docs) == 2

    # next sweep drains more (carry-over converges)
    out2 = await run_reconcile_sweep(max_fixes=2)
    assert out2["upserted"] == 2 and len(recon.store.docs) == 4
    await run_reconcile_sweep(max_fixes=2)
    assert len(recon.store.docs) == 5
    assert set(recon.store.docs) == set(ids)


async def test_busy_index_queue_skips_sweep(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    await _mk_item(recon.maker, lib, "b.mp4")
    # Meili is out of sync, but the index queue has pending work -> skip to avoid
    # a false-alarm full diff while the backlog is legitimately draining.
    recon.store.docs = {a: {"id": a}}
    async with recon.engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE procrastinate_jobs "
                "(id serial PRIMARY KEY, queue_name text, status text)"
            )
        )
        await conn.execute(
            text("INSERT INTO procrastinate_jobs (queue_name, status) VALUES ('index','todo')")
        )

    out = await run_reconcile_sweep()
    assert out == {"status": "skipped", "reason": "index_queue_busy"}
    # projection left untouched (sweep never ran)
    assert set(recon.store.docs) == {a}


async def test_non_index_queue_work_does_not_block(recon):
    from filearr.tasks.reconcile import run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    recon.store.docs = {a: {"id": a}}
    async with recon.engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE procrastinate_jobs "
                "(id serial PRIMARY KEY, queue_name text, status text)"
            )
        )
        # extract-queue backlog + a finished index job must NOT block the sweep
        await conn.execute(
            text("INSERT INTO procrastinate_jobs (queue_name, status) VALUES ('extract','todo')")
        )
        await conn.execute(
            text("INSERT INTO procrastinate_jobs (queue_name, status) VALUES ('index','succeeded')")
        )

    out = await run_reconcile_sweep()
    assert out["status"] == "in_sync"


async def test_meili_snapshot_reports_drift(recon):
    from filearr.meili_stats import meili_snapshot

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    await _mk_item(recon.maker, lib, "b.mp4")
    recon.store.docs = {a: {"id": a}}  # meili has 1, postgres has 2

    async with recon.maker() as s:
        snap = await meili_snapshot(s)
    assert snap["healthy"] is True
    assert snap["document_count"] == 1
    assert snap["postgres_active"] == 2
    assert snap["drift"] == 1
    assert snap["in_sync"] is False


async def test_meili_snapshot_total_when_meili_down(recon, monkeypatch):
    import filearr.meili_stats as stats_mod
    from filearr.meili_stats import meili_snapshot

    lib = await _mk_library(recon.maker)
    await _mk_item(recon.maker, lib, "a.mp4")

    def down_factory():
        raise RuntimeError("meili unreachable")

    monkeypatch.setattr(stats_mod, "client", down_factory)
    async with recon.maker() as s:
        snap = await meili_snapshot(s)
    assert snap["healthy"] is False
    assert snap["document_count"] is None
    assert snap["drift"] is None and snap["in_sync"] is None
    assert snap["postgres_active"] == 1  # Postgres side still reported


# --------------------------------------------------------------------------- #
# Nightly projection check                                                     #
# --------------------------------------------------------------------------- #
@pytest.fixture
def queued(recon, monkeypatch):
    """Runs a deferred sync against the fake index; records the ids."""
    from filearr.tasks import index_sync

    monkeypatch.setattr(index_sync, "SessionLocal", recon.maker)
    ids: list[str] = []

    async def _defer(item_ids):
        ids.extend(item_ids)
        await index_sync.sync_items(item_ids)

    monkeypatch.setattr(index_sync.sync_items, "defer_async", _defer)
    return ids


async def test_check_settles_and_then_writes_nothing(recon, queued):
    from filearr.tasks.reconcile import check_projection

    lib = await _mk_library(recon.maker)
    ids = [await _mk_item(recon.maker, lib, f"{n}.mp4") for n in range(5)]
    out = await check_projection()
    assert out == {"status": "checked", "checked": 5, "outdated": 5, "orphans": 0}
    assert sorted(queued) == sorted(ids) and set(recon.store.docs) == set(ids)
    queued.clear()
    assert (await check_projection())["outdated"] == 0
    assert queued == []


@pytest.mark.parametrize("change", [
    "UPDATE items SET title = 'new' WHERE id = :id",
    "UPDATE items SET user_metadata = '{\"genre\": \"x\"}' WHERE id = :id",
    # 400 days old: the recency bucket moves without anyone touching the row.
    "UPDATE items SET mtime = now() - interval '400 days' WHERE id = :id",
    "INSERT INTO permission_snapshots (agent_id, item_id, path, collected_at, aces, fidelity,"
    " principals, digest, owner) SELECT a.id, :id, 'p', now(), '[]', 'full', '{}', 'd',"
    " '{\"kind\": \"user\", \"id\": \"S-1\", \"name\": \"eve\"}' FROM agents a LIMIT 1",
])
async def test_check_finds_stale_content(recon, queued, change):
    """The counts agree, so the hourly sweep sees nothing wrong."""
    from filearr.models import Agent
    from filearr.tasks.reconcile import check_projection, run_reconcile_sweep

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    await _mk_item(recon.maker, lib, "b.mp4")
    async with recon.maker() as s:
        if (await s.execute(text("SELECT count(*) FROM agents"))).scalar() == 0:
            s.add(Agent(name="n", hostname="h", platform="linux", cert_fingerprint="FP:recon"))
            await s.commit()
    await check_projection()
    queued.clear()
    before = recon.store.docs[a]
    async with recon.maker() as s:
        await s.execute(text(change), {"id": a})
        await s.commit()
    assert (await run_reconcile_sweep())["status"] == "in_sync"
    assert (await check_projection())["outdated"] == 1
    assert queued == [a] and recon.store.docs[a] != before
    assert (await check_projection())["outdated"] == 0


async def test_check_finds_a_missing_and_a_stray_document_that_cancel_out(recon, queued):
    from filearr.tasks.reconcile import check_projection

    lib = await _mk_library(recon.maker)
    a = await _mk_item(recon.maker, lib, "a.mp4")
    b = await _mk_item(recon.maker, lib, "b.mp4")
    await check_projection()
    queued.clear()
    del recon.store.docs[b]
    stray = "deadbeef-0000-0000-0000-000000000000"
    recon.store.docs[stray] = {"id": stray}
    out = await check_projection()
    assert out["outdated"] == 1 and out["orphans"] == 1
    assert set(recon.store.docs) == {a, b}


async def test_check_asks_for_a_rebuild_when_most_is_stale(recon, queued, monkeypatch):
    import filearr.tasks.reconcile as recon_mod

    monkeypatch.setattr(recon_mod, "_REBUILD_SAMPLE", 3)
    lib = await _mk_library(recon.maker)
    for n in range(4):
        await _mk_item(recon.maker, lib, f"{n}.mp4")
    out = await recon_mod.check_projection()
    assert out["status"] == "rebuild_needed" and queued == []
    out = await recon_mod.check_projection(allow_rebuild=False)
    assert out["status"] == "checked" and len(queued) == 4


async def test_check_waits_for_a_busy_queue(recon, queued, monkeypatch):
    import filearr.tasks.reconcile as recon_mod

    async def _backlog(session, limit):
        return limit

    monkeypatch.setattr(recon_mod, "_index_backlog", _backlog)
    assert (await recon_mod.check_projection())["status"] == "skipped"


async def test_nightly_job_rebuilds_only_when_asked(monkeypatch):
    import filearr.meili_ops as ops
    import filearr.tasks.reconcile as recon_mod
    from filearr import worker

    calls: list = []
    status = "checked"

    async def _check(*, allow_rebuild=True):
        calls.append(("check", allow_rebuild))
        return {"status": status if allow_rebuild else "checked"}

    async def _rebuild():
        calls.append("rebuild")

    monkeypatch.setattr(recon_mod, "check_projection", _check)
    monkeypatch.setattr(ops, "rebuild_via_swap", _rebuild)
    await worker.nightly_reconcile(0)
    assert calls == [("check", True)]
    calls.clear()
    status = "rebuild_needed"
    await worker.nightly_reconcile(0)
    assert calls == [("check", True), "rebuild", ("check", False)]


def test_signature_ignores_the_clock_and_the_api_hides_it():
    from filearr.api.search import _shape_hit
    from filearr.search import SIGNATURE_ATTR, doc_signature

    doc = {"id": "1", "title": "a", "mtime_sort": 5, "tags": ["x"]}
    assert doc_signature(doc) == doc_signature({**doc, "mtime_sort": 6, SIGNATURE_ATTR: "z"})
    assert doc_signature(doc) != doc_signature({**doc, "tags": ["y"]})
    assert SIGNATURE_ATTR not in _shape_hit({**doc, SIGNATURE_ATTR: "z"})
