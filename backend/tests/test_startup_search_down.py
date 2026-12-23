"""The API starts without its search server and applies the index settings later."""

import asyncio

from filearr import main


async def test_startup_goes_on_without_the_search_server(monkeypatch, caplog):
    calls = 0
    done = asyncio.Event()

    async def ensure():
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ConnectionError("search is down")
        done.set()

    monkeypatch.setattr(main, "ensure_index", ensure)
    monkeypatch.setattr(main, "SEARCH_RETRY_SECONDS", 0.01)
    task = await main.prepare_search()
    assert task is not None  # started without it
    await asyncio.wait_for(done.wait(), 5)
    await task
    assert calls == 3
    assert "search is down" in caplog.text


async def test_startup_prepares_search_at_once_when_it_answers(monkeypatch):
    async def ensure():
        pass

    monkeypatch.setattr(main, "ensure_index", ensure)
    assert await main.prepare_search() is None
