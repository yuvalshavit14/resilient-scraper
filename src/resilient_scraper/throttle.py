"""Per-domain request pacing."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


class RateLimiter:
    """Spaces out request starts so a domain sees at most `rate` requests per second.

    Each caller reserves the next free slot under a lock and then sleeps
    outside it, so waiting callers don't serialise on the lock itself.
    """

    def __init__(
        self,
        rate: float | None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.interval = 1.0 / rate if rate else 0.0
        self._clock = clock
        self._sleep = sleep
        self._next_slot = 0.0
        self._lock = asyncio.Lock()

    def slow_down_to(self, interval: float) -> None:
        """Never go faster than one request per `interval` seconds."""
        self.interval = max(self.interval, interval)

    async def acquire(self) -> None:
        if self.interval <= 0:
            return
        async with self._lock:
            now = self._clock()
            start = max(now, self._next_slot)
            self._next_slot = start + self.interval
        if start > now:
            await self._sleep(start - now)
