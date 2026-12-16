"""Search documents of items handled one at a time are written in batches."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from filearr.models import SearchPending
from filearr.search import MeiliWriteFailed
from filearr.tasks import embed, index_sync, reconcile


@pytest.fixture
async def pending(pg_uri, monkeypatch):
    """The list on a real database, with the job queue and Meilisearch replaced."""

    uri = pg_uri.replace("postgresql://", "postgresql+psycopg://", 1)
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", uri)
    command.upgrade(cfg, "head")
    engine = create_async_engine(uri)

    class Pending:
        def __init__(self):
            self.jobs: list[int] = []  # delays
            self.single: list[str] = []
            self.written: list[list[str]] = []
            self.maker = async_sessionmaker(engine, expire_on_commit=False)

        async def ids(self) -> list[str]:
            async with self.maker() as s:
                rows = await s.execute(select(SearchPending.item_id).order_by(SearchPending.seq))
                return [str(i) for i in rows.scalars()]

    p = Pending()

    async def defer(in_seconds=0):
        p.jobs.append(in_seconds)

    async def write(ids):
        p.written.append(ids)

    async def singly(*jobs):
        p.single += [i for j in jobs for i in j["item_ids"]]

    for module in (index_sync, reconcile):
        monkeypatch.setattr(module, "SessionLocal", p.maker)
    monkeypatch.setattr(index_sync, "_defer_pending", defer)
    monkeypatch.setattr(index_sync, "_write_items", write)
    monkeypatch.setattr(index_sync.sync_items, "batch_defer_async", singly)
    async with p.maker() as s:
        await s.execute(text("TRUNCATE search_pending"))
        await s.commit()
    yield p
    await engine.dispose()


def _ids(n: int) -> list[str]:
    return [str(uuid.uuid4()) for _ in range(n)]


async def test_items_are_written_together_and_once(pending, monkeypatch):
    monkeypatch.setattr(index_sync, "PENDING_BATCH", 3)
    ids = _ids(5)
    for i in ids:
        await index_sync.queue_for_search([i])
    await index_sync.queue_for_search([ids[0]])  # changed again: moves to the end
    assert await index_sync.sync_pending() == 5
    assert pending.written == [ids[1:4], [ids[4], ids[0]]]
    assert await pending.ids() == []


async def test_item_changed_during_the_write_is_written_again(pending, monkeypatch):
    (item,) = _ids(1)
    await index_sync.queue_for_search([item])
    writes = 0

    async def write(ids):
        nonlocal writes
        writes += 1
        if writes == 1:
            await index_sync.queue_for_search([item])

    monkeypatch.setattr(index_sync, "_write_items", write)
    await index_sync.sync_pending()
    assert writes == 2
    assert await pending.ids() == []


async def test_outage_keeps_the_items_and_tries_again_later(pending, monkeypatch):
    ids = _ids(2)
    await index_sync.queue_for_search(ids)
    pending.jobs.clear()

    async def down(_ids):
        raise ConnectionError("refused")

    monkeypatch.setattr(index_sync, "_write_items", down)
    assert await index_sync.sync_pending() == 0
    assert sorted(await pending.ids()) == sorted(ids)
    assert pending.jobs == [index_sync.PENDING_RETRY_SECONDS]


async def test_refused_batch_falls_back_to_single_items(pending, monkeypatch):
    ids = _ids(3)
    await index_sync.queue_for_search(ids)

    async def refuse(_ids):
        raise MeiliWriteFailed(1, "invalid_document_id", "bad")

    monkeypatch.setattr(index_sync, "_write_items", refuse)
    await index_sync.sync_pending()
    assert sorted(pending.single) == sorted(ids)
    assert await pending.ids() == []


async def test_long_run_hands_over(pending, monkeypatch):
    monkeypatch.setattr(index_sync, "PENDING_BATCH", 1)
    monkeypatch.setattr(index_sync, "PENDING_RUN_SECONDS", 0)
    await index_sync.queue_for_search(_ids(2))
    pending.jobs.clear()
    assert await index_sync.sync_pending() == 1
    assert len(await pending.ids()) == 1
    assert pending.jobs == [0]


async def test_resume_only_when_something_waits(pending):
    await index_sync.resume_pending()
    assert pending.jobs == []
    await index_sync.queue_for_search(_ids(1))
    pending.jobs.clear()
    await index_sync.resume_pending()
    assert pending.jobs == [0]


async def test_waiting_items_count_as_index_backlog(pending):
    await index_sync.queue_for_search(_ids(4))
    async with pending.maker() as s:
        assert await reconcile._index_backlog(s, 3) == 3
        assert await reconcile._index_backlog(s, 10) == 4


async def test_second_job_is_not_queued(monkeypatch):
    async def taken():
        raise AlreadyEnqueued

    monkeypatch.setattr(index_sync.sync_pending, "defer_async", taken)
    await index_sync._defer_pending()


def test_locked_tasks_do_not_retry():
    """A retry goes back to waiting, where the lock allows only one job."""
    for task, lock in (
        (index_sync.sync_pending, "search-pending"),
        (embed.embed_missing, "embed-missing"),
    ):
        assert task.lock == task.queueing_lock == lock
        assert task.retry_strategy is None
