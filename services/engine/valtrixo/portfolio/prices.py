"""Prices for the portfolio: the latest price of each held coin, and a coin's price at a transaction's minute
(to value a fee paid in BNB). Public Binance market data only; nothing here needs or sees an exchange key."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Protocol

import httpx

from valtrixo.core.config import Settings
from valtrixo.core.timeframes import MINUTE_MS, Timeframe
from valtrixo.market.binance_rest import BinanceError, BinanceRequestError, BinanceRestClient
from valtrixo.market.rate_limit import WeightLimiter

UNKNOWN_SYMBOL = -1121
API_WEIGHT_BUDGET = 300  # per minute; the worker keeps the rest of the IP's budget
TIMEOUT_S = 5.0  # a dashboard request waits at most this long for Binance
RETRY_AFTER_FAILURE_S = 30.0  # after a failure, answer from stored prices for a while


async def _no_wait(_seconds: float) -> None:
    return None


class PriceUnavailableError(Exception):
    """Binance could not be reached or refused for another reason than an unknown symbol."""


class UnknownSymbolError(Exception):
    """Binance Spot has no such pair."""


class PriceSource(Protocol):
    async def current(self, symbols: list[str]) -> dict[str, Decimal]:
        """Latest prices of the symbols Binance knows; unknown ones are left out."""

    async def at(self, symbol: str, when: datetime) -> Decimal | None:
        """Close of the 1m candle containing ``when``; None when Binance has no candle there."""

    async def exists(self, symbol: str) -> bool | None:
        """Whether Binance Spot lists the pair; None when that cannot be checked right now."""

    async def aclose(self) -> None: ...


class BinancePriceSource:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ttl_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._ttl = ttl_s
        self._clock = clock
        self._client: BinanceRestClient | None = None
        self._cache: dict[str, tuple[float, Decimal]] = {}
        self._failed_at: float | None = None

    def _rest(self) -> BinanceRestClient:
        if self._client is None:
            self._client = BinanceRestClient(
                self._settings.binance_rest_base_url,
                WeightLimiter(API_WEIGHT_BUDGET),
                timeout_s=min(self._settings.binance_request_timeout_seconds, TIMEOUT_S),
                max_retries=0,  # one attempt and no back-off: the caller falls back to stored prices
                transport=self._transport,
                sleep=_no_wait,
            )
        return self._client

    def _guard(self) -> None:
        if self._failed_at is not None and self._clock() - self._failed_at < RETRY_AFTER_FAILURE_S:
            raise PriceUnavailableError("Binance did not answer a moment ago")

    def _failed(self, exc: Exception) -> PriceUnavailableError:
        self._failed_at = self._clock()
        return PriceUnavailableError(str(exc))

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def current(self, symbols: list[str]) -> dict[str, Decimal]:
        now = self._clock()
        out: dict[str, Decimal] = {}
        for sym in symbols:
            hit = self._cache.get(sym)
            if hit is not None and now - hit[0] < self._ttl:
                out[sym] = hit[1]
        wanted = sorted(set(symbols) - set(out))
        if not wanted:
            return out
        self._guard()
        try:
            fresh = await self._rest().ticker_prices(wanted)
        except BinanceRequestError as exc:
            if exc.code != UNKNOWN_SYMBOL:
                raise self._failed(exc) from exc
            fresh = {}  # one unknown pair spoils the batch: ask one by one
            for sym in wanted:
                try:
                    fresh.update(await self._rest().ticker_prices([sym]))
                except BinanceRequestError as one:
                    if one.code != UNKNOWN_SYMBOL:
                        raise self._failed(one) from one
                except BinanceError as one:
                    raise self._failed(one) from one
        except BinanceError as exc:
            raise self._failed(exc) from exc
        self._failed_at = None
        for sym, price in fresh.items():
            self._cache[sym] = (now, price)
        return out | fresh

    async def at(self, symbol: str, when: datetime) -> Decimal | None:
        ms = int(when.timestamp() * 1000)
        start = ms - ms % MINUTE_MS
        self._guard()
        try:
            rows = await self._rest().klines(symbol, Timeframe.M1, start_ms=start, end_ms=start, limit=1)
        except BinanceRequestError as exc:
            if exc.code == UNKNOWN_SYMBOL:
                raise UnknownSymbolError(symbol) from exc
            raise self._failed(exc) from exc
        except BinanceError as exc:
            raise self._failed(exc) from exc
        self._failed_at = None
        return rows[0].close if rows else None

    async def exists(self, symbol: str) -> bool | None:
        try:
            return symbol in await self.current([symbol])
        except PriceUnavailableError:
            return None
