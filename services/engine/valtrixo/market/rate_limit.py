"""Client-side Binance request-weight budget.

Binance meters IP request weight in fixed one-minute windows (``REQUEST_WEIGHT`` / ``MINUTE`` / ``1`` in
``exchangeInfo.rateLimits``) and reports the running total in the ``X-MBX-USED-WEIGHT-1M`` header.
Exceeding the limit yields HTTP 429; continuing after a 429 yields HTTP 418 and an IP ban (2 minutes
up to 3 days). This limiter keeps the process below a configured fraction of the limit, adopts the
server's count when it is higher than ours, and honours ``Retry-After`` blocks.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from valtrixo.core.logging import ctx

log = logging.getLogger(__name__)

WINDOW_SECONDS = 60.0


class WeightLimiter:
    def __init__(
        self,
        budget_per_minute: int,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if budget_per_minute <= 0:
            raise ValueError("budget_per_minute must be positive")
        self._budget = budget_per_minute
        self._clock = clock
        self._sleep = sleep
        self._window = self._current_window()
        self._used = 0
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    @property
    def budget(self) -> int:
        return self._budget

    @property
    def used(self) -> int:
        self._roll()
        return self._used

    @property
    def blocked_until(self) -> float:
        return self._blocked_until

    def set_budget(self, budget_per_minute: int) -> None:
        if budget_per_minute > 0:
            self._budget = budget_per_minute

    def _current_window(self) -> int:
        return int(self._clock() // WINDOW_SECONDS)

    def _roll(self) -> None:
        window = self._current_window()
        if window != self._window:
            self._window = window
            self._used = 0

    async def acquire(self, weight: int) -> None:
        """Wait until ``weight`` fits in the current window's budget, then reserve it."""
        if weight > self._budget:
            raise ValueError(f"request weight {weight} exceeds the whole per-minute budget {self._budget}")
        async with self._lock:
            while True:
                now = self._clock()
                if now < self._blocked_until:
                    await self._sleep(self._blocked_until - now)
                    continue
                self._roll()
                if self._used + weight <= self._budget:
                    self._used += weight
                    return
                wait = (self._window + 1) * WINDOW_SECONDS - now + 0.05
                log.info("binance.weight_budget_wait", extra=ctx(wait_s=round(wait, 2), used=self._used))
                await self._sleep(max(wait, 0.05))

    def observe_server_usage(self, used_weight: int) -> None:
        """Adopt the server's count (``X-MBX-USED-WEIGHT-1M``) when it exceeds the local estimate."""
        self._roll()
        if used_weight > self._used:
            self._used = used_weight

    def block_for(self, seconds: float) -> None:
        """Stop all requests for ``seconds`` (``Retry-After`` on HTTP 429/418)."""
        until = self._clock() + max(seconds, 0.0)
        if until > self._blocked_until:
            self._blocked_until = until
