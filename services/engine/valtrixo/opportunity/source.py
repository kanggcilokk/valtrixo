"""The little the tracker asks Binance itself: settled funding, and candles the database does not have.

Candles normally come from the database. They are fetched here only for an opportunity whose coin has left
the universe, so that it can still be followed to its end. They stay in memory: the shared candle tables
belong to the main worker.

The main worker uses the same IP address, and Binance bans addresses, not programs. So the tracker has a small
budget of its own per cycle, never retries at once, and stops asking for an hour after Binance says it is too
much. What it could not get waits for the next cycle.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import numpy as np

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import HOUR_MS, MINUTE_MS, Timeframe, now_ms
from valtrixo.forecast.features import Funding
from valtrixo.market.binance_futures import Funding as Settlement
from valtrixo.market.binance_futures import FuturesClient, FuturesError
from valtrixo.market.binance_rest import (
    BinanceBannedError,
    BinanceError,
    BinanceRequestError,
    BinanceRestClient,
)
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.signals.bars import Bars

log = logging.getLogger("valtrixo.opportunity.source")
PER_CYCLE = 40  # requests; an ordinary hour needs a handful
WEIGHT_PER_MINUTE = 120  # of the 6000 (Spot) and 2400 (futures) an address may use
LIMIT = 1000
LONG_PAUSE, SHORT_PAUSE = HOUR_MS, 10 * MINUTE_MS


class SourceError(RuntimeError):
    """Not available now. The opportunity waits."""


def empty(tf: Timeframe) -> Bars:
    return Bars.from_candles(tf, [])


def bars_from_rows(tf: Timeframe, rows: list[list[Any]]) -> Bars:
    unique = {int(r[0]): r for r in rows}
    kept = [unique[t] for t in sorted(unique)]
    columns = [np.array([float(r[i]) for r in kept], dtype=np.float64) for i in range(1, 6)]
    return Bars(tf, np.array([int(r[0]) for r in kept], dtype=np.int64), *columns)


def merge(a: Bars, b: Bars) -> Bars:
    """Both, by time. Where both have a candle, the one of ``a`` counts."""
    if not len(b):
        return a
    new = ~np.isin(b.open_time, a.open_time)
    t = np.concatenate([a.open_time, b.open_time[new]])
    order = np.argsort(t, kind="stable")

    def both(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return np.asarray(np.concatenate([x, y[new]])[order])

    return Bars(
        a.timeframe,
        t[order],
        both(a.open, b.open),
        both(a.high, b.high),
        both(a.low, b.low),
        both(a.close, b.close),
        both(a.volume, b.volume),
    )


class BinanceSource:
    def __init__(
        self,
        settings: Settings,
        *,
        spot: BinanceRestClient | None = None,
        futures: FuturesClient | None = None,
        clock: Callable[[], int] = now_ms,
        per_cycle: int = PER_CYCLE,
    ) -> None:
        self.spot = spot or BinanceRestClient(
            settings.binance_rest_base_url,
            WeightLimiter(WEIGHT_PER_MINUTE),
            timeout_s=settings.binance_request_timeout_seconds,
            max_retries=0,
        )
        self.futures = futures or FuturesClient(
            settings.binance_futures_base_url, limiter=WeightLimiter(WEIGHT_PER_MINUTE)
        )
        self.clock = clock
        self.per_cycle = per_cycle
        self.left = per_cycle
        self.paused_until = 0
        self._settled: dict[str, tuple[int, list[Settlement]]] = {}  # of this cycle: since when, and what

    def begin(self) -> None:
        self.left = self.per_cycle
        self._settled = {}

    async def aclose(self) -> None:
        await self.spot.aclose()

    def _spend(self) -> None:
        if self.clock() < self.paused_until:
            raise SourceError("Binance is left alone for a while")
        if self.left <= 0:
            raise SourceError("the requests of this cycle are used up")
        self.left -= 1

    def _failed(self, exc: Exception) -> SourceError:
        text = str(exc)
        too_much = isinstance(exc, BinanceBannedError) or any(
            x in text for x in ("HTTP 418", "HTTP 429", "HTTP 451")
        )
        self.paused_until = self.clock() + (LONG_PAUSE if too_much else SHORT_PAUSE)
        log.warning("opportunity.binance_failed", extra=ctx(error=text, long_pause=too_much))
        return SourceError(text)

    async def candles(self, market: str, symbol: str, tf: Timeframe, start_ms: int, end_ms: int) -> Bars:
        """Closed candles that open in [start, end). Empty when Binance knows no such pair (any more)."""
        rows: list[list[Any]] = []
        cursor = start_ms
        while cursor < end_ms:
            self._spend()
            try:
                if market == "futures":
                    part = await self.futures.kline_rows(symbol, tf, cursor, end_ms - 1, LIMIT)
                else:
                    part = await self.spot.kline_rows(
                        symbol, tf, start_ms=cursor, end_ms=end_ms - 1, limit=LIMIT
                    )
            except BinanceRequestError as exc:
                if exc.status == 400:
                    return empty(tf)
                raise self._failed(exc) from exc
            except (FuturesError, BinanceError) as exc:
                if "HTTP 400" in str(exc):
                    return empty(tf)
                raise self._failed(exc) from exc
            rows += [r for r in part if int(r[0]) + tf.milliseconds <= end_ms]
            if len(part) < LIMIT:
                break
            cursor = int(part[-1][0]) + tf.milliseconds
        return bars_from_rows(tf, rows)

    async def funding(self, symbol: str, entry_ms: int, exit_ms: int) -> Funding:
        """What was settled after the entry, up to and including the moment of the exit. One request serves
        every opportunity of a contract that ends in the same cycle, when the oldest is asked for first."""
        since, rows = self._settled.get(symbol, (2**62, []))
        if entry_ms < since:
            self._spend()
            try:
                rows = await self.futures.funding_history(symbol, entry_ms + 1, self.clock())
            except FuturesError as exc:
                raise self._failed(exc) from exc
            self._settled[symbol] = (entry_ms, rows)
        rows = [r for r in rows if entry_ms < r.time <= exit_ms]
        return Funding(
            np.array([r.time for r in rows], dtype=np.int64),
            np.array([r.rate for r in rows], dtype=np.float64),
        )
