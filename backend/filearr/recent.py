"""Reuse an expensive count for a short while.

The overview pages count the whole catalog: instant for a few thousand files,
seconds for a few million, and several open tabs ask again every few seconds. A
result that was quick to compute is never kept, so a small catalog always shows
live numbers; a slow one is served again for up to ``ttl_s``.

Unlike :class:`~filearr.swrcache.SWRCache` the work runs on the caller's own
session and nothing is refreshed in the background. A failure is never kept."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

#: Keys differ by library, folder and the caller's access scope.
_MAX_KEYS = 256


class Recent:
    def __init__(self, *, ttl_s: float = 60.0, slow_s: float = 0.25) -> None:
        self.ttl_s = ttl_s
        self.slow_s = slow_s
        self._kept: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._running: dict[Any, asyncio.Future] = {}

    def clear(self) -> None:
        self._kept.clear()

    def _lookup(self, key: Any) -> tuple[bool, Any]:
        hit = self._kept.get(key)
        if hit is None or time.monotonic() - hit[0] >= self.ttl_s:
            return False, None
        return True, hit[1]

    async def get(self, key: Any, compute: Callable[[], Awaitable[Any]]) -> Any:
        """The kept value for ``key``, or ``compute()``'s. The same question asked
        while it is being answered waits for that answer."""
        found, value = self._lookup(key)
        if found:
            return value
        running = self._running.get(key)
        if running is not None and running.get_loop() is asyncio.get_running_loop():
            # Waits without cancelling the other request's work. If that request
            # failed or was dropped there is no value, and this one computes.
            await asyncio.wait({running})
            found, value = self._lookup(key)
            if found:
                return value
        done = asyncio.get_running_loop().create_future()
        self._running[key] = done
        started = time.monotonic()
        try:
            value = await compute()
            now = time.monotonic()
            if now - started >= self.slow_s:
                self._kept[key] = (now, value)
                self._kept.move_to_end(key)
                while len(self._kept) > _MAX_KEYS:
                    self._kept.popitem(last=False)
            return value
        finally:
            if self._running.get(key) is done:
                del self._running[key]
            done.set_result(None)
