"""Slow whole-catalog counts are reused briefly; quick ones and failures never."""

from __future__ import annotations

import asyncio

import pytest

from filearr.recent import Recent

pytestmark = pytest.mark.asyncio


def _counter(delay=0.0, fail=False):
    calls = []

    async def compute():
        calls.append(1)
        await asyncio.sleep(delay)
        if fail:
            raise RuntimeError("no")
        return len(calls)

    return calls, compute


async def test_a_quick_result_is_always_live():
    _, compute = _counter()
    r = Recent(slow_s=0.05)
    assert [await r.get("k", compute) for _ in range(3)] == [1, 2, 3]


async def test_a_slow_result_is_reused_until_it_expires():
    _, compute = _counter(0.03)
    r = Recent(slow_s=0.01, ttl_s=0.1)
    assert [await r.get("k", compute) for _ in range(3)] == [1, 1, 1]
    assert await r.get("other", compute) == 2
    await asyncio.sleep(0.12)
    assert await r.get("k", compute) == 3


async def test_simultaneous_callers_share_one_computation():
    calls, compute = _counter(0.05)
    r = Recent(slow_s=0.01)
    assert await asyncio.gather(*(r.get("k", compute) for _ in range(5))) == [1] * 5
    assert len(calls) == 1


async def test_a_failure_is_not_kept_and_waiters_try_themselves():
    calls, compute = _counter(0.02, fail=True)
    r = Recent(slow_s=0.01)
    got = await asyncio.gather(*(r.get("k", compute) for _ in range(2)), return_exceptions=True)
    assert all(isinstance(g, RuntimeError) for g in got) and len(calls) == 2
    assert not r._running


async def test_a_dropped_request_does_not_strand_the_next():
    _, compute = _counter(0.05)
    r = Recent(slow_s=0.01)
    first = asyncio.create_task(r.get("k", compute))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(r.get("k", compute))
    await asyncio.sleep(0.01)
    first.cancel()
    assert await asyncio.wait_for(second, 1) == 2
