"""Passages (``doc_chunks`` and their search index) look after themselves: files that
were passed over are picked up, and the index is compared with the database."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from meilisearch_python_sdk.errors import MeilisearchApiError
from sqlalchemy import select, text

from filearr import maintenance
from filearr import search as search_mod
from filearr.chunking import CHUNKS_FP_KEY, build_chunk_doc
from filearr.config import get_settings
from filearr.models import DocChunk, Item
from filearr.tasks import chunks as chunks_mod
from tests.test_llm_m2_m3 import _seed, db_maker  # noqa: F401 - fixture


class FakeIndex:
    def __init__(self, client):
        self.c = client

    async def get_stats(self):
        if self.c.docs is None:
            raise _not_found()
        return SimpleNamespace(number_of_documents=len(self.c.docs))

    async def get_documents(self, *, offset, limit, fields):
        assert fields == ["id"]
        ids = sorted(self.c.docs)[offset : offset + limit]
        return SimpleNamespace(results=[{"id": i} for i in ids])

    async def update_documents(self, docs, primary_key):
        self.c.writes.append([d["id"] for d in docs])
        self.c.docs.update({d["id"]: d for d in docs})
        return SimpleNamespace(task_uid=1)

    async def delete_documents(self, ids):
        self.c.deletes.append(list(ids))
        for i in ids:
            self.c.docs.pop(i, None)
        return SimpleNamespace(task_uid=2)


class FakeClient:
    def __init__(self, docs):
        self.docs = docs
        self.writes: list[list[str]] = []
        self.deletes: list[list[str]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def index(self, uid):
        assert uid.endswith("_chunks")
        return FakeIndex(self)

    async def wait_for_task(self, uid, **kw):
        return SimpleNamespace(status="succeeded")


def _not_found():
    err = MeilisearchApiError.__new__(MeilisearchApiError)
    Exception.__init__(err, "no such index")
    err.code = "index_not_found"
    return err


@pytest.fixture
def index(db_maker, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chunks_mod, "SessionLocal", db_maker)
    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    fake = FakeClient({})
    monkeypatch.setattr(search_mod, "client", lambda: fake)

    async def ensure():
        fake.docs = fake.docs or {}

    monkeypatch.setattr(chunks_mod, "ensure_chunks_index", ensure)
    return fake


async def _passages(db_maker, item_id, n=3):  # noqa: F811
    async with db_maker() as s:
        for i in range(n):
            s.add(DocChunk(item_id=uuid.UUID(item_id), chunk_no=i, text_=f"p{i}", sha256="x"))
        await s.commit()
    return [f"{item_id}_{i}" for i in range(n)]


# -- the index against the database ------------------------------------------- #
async def test_missing_passages_are_added_and_strays_removed(db_maker, index):  # noqa: F811
    seed = await _seed(db_maker)
    ids = await _passages(db_maker, seed["doc_id"])
    stray = f"{uuid.uuid4()}_0"
    # The same number on both sides: comparing counts would call this fine.
    index.docs = {ids[0]: {}, ids[1]: {}, stray: {}}

    out = await chunks_mod.check_chunks_index()

    assert set(index.docs) == set(ids)
    assert index.writes == [[ids[2]]] and index.deletes == [[stray]]
    assert (out["added"], out["removed"]) == (1, 1)


async def test_passages_of_a_missing_file_leave_the_index(db_maker, index):  # noqa: F811
    seed = await _seed(db_maker)
    ids = await _passages(db_maker, seed["doc_id"])
    index.docs = {i: {} for i in ids}
    async with db_maker() as s:
        await s.execute(text("UPDATE items SET status = 'missing'"))
        await s.commit()
    await chunks_mod.check_chunks_index()
    assert index.docs == {}


async def test_an_index_in_step_is_not_written(db_maker, index):  # noqa: F811
    seed = await _seed(db_maker)
    index.docs = {i: {} for i in await _passages(db_maker, seed["doc_id"])}
    out = await chunks_mod.check_chunks_index()
    assert not index.writes and not index.deletes
    assert (out["added"], out["removed"]) == (0, 0)


async def test_a_lost_index_is_filled_again(db_maker, index):  # noqa: F811
    seed = await _seed(db_maker)
    ids = await _passages(db_maker, seed["doc_id"])
    index.docs = None
    await chunks_mod.check_chunks_index()
    assert set(index.docs) == set(ids)


async def test_no_index_is_made_when_nobody_uses_passages(db_maker, index):  # noqa: F811
    await _seed(db_maker)
    index.docs = None
    await chunks_mod.check_chunks_index()
    assert index.docs is None


def test_a_passage_without_a_vector_says_so(monkeypatch):
    """Meilisearch refuses the whole batch when one new document is silent about it."""
    item = SimpleNamespace(library_id=1, filename="a", rel_path="a", path_scope=None)
    chunk = SimpleNamespace(item_id=2, chunk_no=0, text_="t", embedding=None)
    monkeypatch.setattr(get_settings(), "semantic_enabled", True)
    assert build_chunk_doc(chunk, item)["_vectors"] == {"default": None}
    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    assert "_vectors" not in build_chunk_doc(chunk, item)


# -- files that were passed over ----------------------------------------------- #
class Deferrer:
    def __init__(self):
        self.ids: list[str] = []

    async def batch_defer_async(self, *jobs):
        self.ids += [j["item_id"] for j in jobs]


@pytest.fixture
def queued(monkeypatch):
    d = Deferrer()
    monkeypatch.setattr(chunks_mod.proc_app, "configure_task", lambda *a, **k: d)
    return d


async def test_a_backfill_waits_until_the_last_one_is_done(  # noqa: F811
    db_maker, index, queued, monkeypatch  # noqa: F811
):
    seed = await _seed(db_maker)

    async def busy(session):
        return 1

    monkeypatch.setattr(chunks_mod, "_outstanding_chunk_jobs", busy)
    assert (await chunks_mod.chunk_missing())["deferred"] == 0
    monkeypatch.undo()
    monkeypatch.setattr(chunks_mod, "SessionLocal", db_maker)
    monkeypatch.setattr(chunks_mod.proc_app, "configure_task", lambda *a, **k: queued)
    assert (await chunks_mod.chunk_missing())["deferred"] == 1
    assert queued.ids == [seed["doc_id"]]


async def test_a_file_with_blank_text_is_asked_once(db_maker, index, queued):  # noqa: F811
    """It has nothing to split. Unmarked it would be queued every run, and enough of
    them would fill every batch."""
    seed = await _seed(db_maker)
    async with db_maker() as s:
        (await s.get(Item, uuid.UUID(seed["doc_id"]))).metadata_ = {"body_text": " \n"}
        await s.commit()
    await chunks_mod.chunk_item(seed["doc_id"])
    assert (await chunks_mod.chunk_missing())["deferred"] == 0


async def test_a_file_whose_passages_were_not_written_is_picked_up_again(
    db_maker, index, queued, monkeypatch  # noqa: F811
):
    seed = await _seed(db_maker)

    async def refuse(*a, **k):
        raise ConnectionError("search engine is down")

    monkeypatch.setattr(chunks_mod, "delete_item_chunk_docs", refuse)
    with pytest.raises(ConnectionError):
        await chunks_mod.chunk_item(seed["doc_id"])
    async with db_maker() as s:
        meta = (await s.scalars(select(Item.metadata_))).one()
    assert CHUNKS_FP_KEY not in meta and meta["body_text"]
    assert (await chunks_mod.chunk_missing())["deferred"] == 1


# -- they run by themselves ----------------------------------------------------- #
def test_both_are_scheduled():
    for key in ("chunk_missing", "check_chunks_index"):
        spec = maintenance.MAINT_TASKS[key]
        assert spec.editable and spec.default_cron and spec.lock, key
        task = chunks_mod.proc_app.tasks[spec.task_name]
        # A retry of a task with a queueing lock collides with the next run.
        assert task.queueing_lock == spec.lock and task.retry_strategy is None, key
