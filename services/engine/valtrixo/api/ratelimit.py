"""In-memory sliding-window rate limiter (per API instance). Use a shared store if you scale out."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class SlidingWindowLimiter:
    def __init__(
        self, limit: int, window_s: float = 60.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> tuple[bool, float]:
        """Record a hit for ``key``. Returns (allowed, retry_after_seconds)."""
        now = self._clock()
        q = self._hits.setdefault(key, deque())
        while q and q[0] <= now - self.window_s:
            q.popleft()
        if len(q) >= self.limit:
            return False, max(0.0, q[0] + self.window_s - now)
        q.append(now)
        if len(self._hits) > 50_000:  # bound memory under key churn
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self.window_s}
        return True, 0.0
