"""The little the tracker asks Binance itself: settled funding, and candles the database does not have.

Candles normally come from the database. They are fetched here only for an opportunity whose coin has left
the universe, so that it can still be followed to its end. They stay in memory: the shared candle tables
belong to the main worker.

**When Binance says no.** The main worker uses the same IP address, and Binance bans addresses, not programs.
So the tracker has a small budget of its own per cycle, never retries at once, and after a rate limit or a ban
asks for nothing until it is over, an hour at least. No request may take longer than ``REQUEST_S``, and all of
a cycle together no longer than ``CYCLE_S``, whatever it is that keeps them. What it could not get waits.

**When Binance says nothing.** An empty or shortened answer looks exactly like a coin that did not trade, and
a result worked out from it would be wrong for good. So an answer counts only when it is believable: candles
are asked for from one that is known already, and the answer has to hold that one, with its price, and every
other one that is known (``check_candles``); funding has to hold the settlement at the last 00, 08 or 16 UTC
before the entry and at every one that was held through, because every contract settles then. Anything else is
no answer, and the opportunity waits.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import numpy as np

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.forecast.features import Funding
from valtrixo.market.binance_futures import Funding as Settlement
from valtrixo.market.binance_futures import FuturesClient, FuturesError
from valtrixo.market.binance_rest import BinanceError, BinanceRequestError, BinanceRestClient
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.signals.bars import Bars

log = logging.getLogger("valtrixo.opportunity.source")
PER_CYCLE = 40  # requests; an ordinary hour needs a handful
WEIGHT_PER_MINUTE = 120  # of the 6000 (Spot) and 2400 (futures) an address may use
LIMIT = 1000
LONG_PAUSE, SHORT_PAUSE = HOUR_MS, 10 * MINUTE_MS
REQUEST_S = 90.0  # more than a full minute's wait for the budget and a slow answer together
CYCLE_S = 600.0
LONGEST_BAN_S = 7 * 86400  # Binance bans for three days at most
SETTLES_MS = 8 * HOUR_MS  # every contract settles at 00, 08 and 16 UTC; some also in between
SETTLED_WITHIN_MS = 15 * MINUTE_MS
SAME_PRICE = 1e-6


class SourceError(RuntimeError):
    """Not available now, or not to be believed. The opportunity waits."""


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


def check_candles(got: Bars, known: np.ndarray, anchor: tuple[int, float]) -> None:
    """Raises unless ``got`` can be believed. ``known`` are the open times of the candles there are already in
    the range that was asked for, and ``anchor`` is the open time and close of the one it began with."""
    if not len(got):
        raise SourceError("an empty answer for candles that are known to exist")
    opened, close = anchor
    if int(got.open_time[0]) != opened or abs(float(got.close[0]) - close) > SAME_PRICE * close:
        raise SourceError("the answer does not begin with the candle that is known")
    if not np.isin(known, got.open_time).all():
        raise SourceError("the answer lacks candles that are known to exist")
    top, bottom = np.maximum(got.open, got.close), np.minimum(got.open, got.close)
    if not ((got.low > 0) & (got.low <= bottom) & (got.high >= top)).all():
        raise SourceError("the answer has impossible prices")


def settlements_due(entry_ms: int, exit_ms: int) -> list[int]:
    """The moments between entry and exit at which every contract settles its funding."""
    return list(range(_settled_before(entry_ms) + SETTLES_MS, exit_ms, SETTLES_MS))


def _settled_before(entry_ms: int) -> int:
    return entry_ms // SETTLES_MS * SETTLES_MS


class BinanceSource:
    def __init__(
        self,
        settings: Settings,
        *,
        spot: BinanceRestClient | None = None,
        futures: FuturesClient | None = None,
        clock: Callable[[], int] = now_ms,
        per_cycle: int = PER_CYCLE,
        cycle_s: float = CYCLE_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        def limiter() -> WeightLimiter:
            return WeightLimiter(WEIGHT_PER_MINUTE, clock=lambda: clock() / 1000)

        self.spot = spot or BinanceRestClient(
            settings.binance_rest_base_url,
            limiter(),
            timeout_s=settings.binance_request_timeout_seconds,
            max_retries=0,
            transport=transport,
        )
        # its own connection, to hear how long Binance wants to be left alone: the client does not tell
        self._http = httpx.AsyncClient(
            timeout=settings.binance_request_timeout_seconds,
            event_hooks={"response": [self._heard]},
            transport=transport,
        )
        self.futures = futures or FuturesClient(
            settings.binance_futures_base_url, client=self._http, limiter=limiter()
        )
        self.clock = clock
        self.per_cycle, self.cycle_s = per_cycle, cycle_s
        self.left, self.seconds_left = per_cycle, cycle_s
        self.paused_until = 0
        self._retry_after_s = 0.0
        self._settled: dict[str, tuple[int, list[Settlement]]] = {}  # of this cycle: since when, and what

    def begin(self) -> None:
        self.left, self.seconds_left = self.per_cycle, self.cycle_s
        self._settled = {}

    def rest_until(self, ms: int) -> None:
        """A pause from before a restart still counts."""
        self.paused_until = max(self.paused_until, ms)

    async def aclose(self) -> None:
        await self.spot.aclose()
        await self._http.aclose()

    async def _heard(self, response: httpx.Response) -> None:
        if response.status_code in (418, 429):
            with contextlib.suppress(ValueError):
                seconds = float(response.headers.get("retry-after") or 0)
                self._retry_after_s = seconds if seconds > 0 else 0.0

    def _spend(self) -> None:
        if self.clock() < self.paused_until:
            raise SourceError("Binance is left alone for a while")
        if self.left <= 0 or self.seconds_left <= 0:
            raise SourceError("what this cycle may ask is used up")
        self.left -= 1

    def _failed(self, problem: str, *, too_much: bool = False) -> SourceError:
        """Leave Binance alone: for as long as it asked for after a rate limit or ban, an hour at least."""
        pause = SHORT_PAUSE
        if too_much:
            blocked_s = max(self._retry_after_s, self.spot.limiter.blocked_until - self.clock() / 1000)
            pause = max(LONG_PAUSE, int(min(blocked_s, LONGEST_BAN_S) * 1000) + MINUTE_MS)
        self.paused_until = max(self.paused_until, self.clock() + pause)
        self._retry_after_s = 0.0
        log.warning(
            "opportunity.binance_failed", extra=ctx(error=problem[:200], pause_min=pause // MINUTE_MS)
        )
        return SourceError(problem)

    async def _ask[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """One request, never longer than ``REQUEST_S``. Whatever goes wrong becomes a SourceError."""
        self._spend()
        began = time.monotonic()
        try:
            async with asyncio.timeout(REQUEST_S):
                return await call()
        except TimeoutError as exc:
            raise self._failed("no answer in time") from exc
        except (BinanceError, FuturesError) as exc:
            said = str(exc)
            if (isinstance(exc, BinanceRequestError) and exc.status == 400) or "HTTP 400" in said:
                raise SourceError(said) from exc  # about this pair only: the others may still ask
            too_much = any(x in said for x in ("HTTP 418", "HTTP 429", "HTTP 451"))
            raise self._failed(said, too_much=too_much) from exc
        except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
            raise self._failed(f"an answer that makes no sense ({type(exc).__name__})") from exc
        finally:
            self.seconds_left -= time.monotonic() - began

    async def candles(self, market: str, symbol: str, tf: Timeframe, start_ms: int, end_ms: int) -> Bars:
        """Closed candles that open in [start, end), as Binance gives them: see ``check_candles``."""
        rows: list[list[Any]] = []
        cursor = start_ms
        while cursor < end_ms:

            async def page(at: int = cursor) -> list[list[Any]]:
                if market == "futures":
                    part = await self.futures.kline_rows(symbol, tf, at, end_ms - 1, LIMIT)
                else:
                    part = await self.spot.kline_rows(symbol, tf, start_ms=at, end_ms=end_ms - 1, limit=LIMIT)
                bars_from_rows(tf, part)  # it has to be readable
                return part

            part = await self._ask(page)
            rows += [r for r in part if int(r[0]) + tf.milliseconds <= end_ms]
            if len(part) < LIMIT:
                break
            cursor = int(part[-1][0]) + tf.milliseconds
        return bars_from_rows(tf, rows)

    async def funding(self, symbol: str, entry_ms: int, exit_ms: int) -> Funding:
        """What was settled after the entry, up to and including the moment of the exit. One request serves
        every opportunity of a contract that ends in the same cycle, when the oldest is asked for first."""
        since, rows = self._settled.get(symbol, (2**62, []))
        before = _settled_before(entry_ms)
        if before < since:
            rows, cursor, now = [], before - SETTLED_WITHIN_MS, self.clock()
            while True:

                async def page(at: int = cursor) -> list[Settlement]:
                    return await self.futures.funding_history(symbol, at, now)

                part = await self._ask(page)
                rows += part
                if len(part) < LIMIT:
                    break
                cursor = part[-1].time + 1
            self._settled[symbol] = (before, rows)
        times = np.array([r.time for r in rows], dtype=np.int64)
        for due in (before, *settlements_due(entry_ms, exit_ms)):
            if not (np.abs(times - due) <= SETTLED_WITHIN_MS).any():
                raise SourceError(
                    f"the answer lacks the funding of {symbol} at {ms_to_datetime(due):%d %b %H:%M} UTC"
                )
        held = (times > entry_ms) & (times <= exit_ms)
        return Funding(times[held], np.array([r.rate for r in rows], dtype=np.float64)[held])
