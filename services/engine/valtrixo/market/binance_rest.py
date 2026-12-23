"""Binance Spot public market-data REST client (read-only).

This client only calls public, unauthenticated market-data endpoints. It has no code path that can
sign requests, place orders or touch account data.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx

from valtrixo.core.logging import ctx
from valtrixo.core.models import BookTicker, Candle, SymbolInfo, Ticker24h
from valtrixo.core.timeframes import Timeframe, now_ms
from valtrixo.market.rate_limit import WeightLimiter

log = logging.getLogger(__name__)

KLINES_MAX_LIMIT = 1000

# Request weights from the Binance Spot API docs (IP-based).
WEIGHT_PING = 1
WEIGHT_TIME = 1
WEIGHT_EXCHANGE_INFO = 20
WEIGHT_KLINES = 2
WEIGHT_TICKER_24H_ALL = 80
WEIGHT_BOOK_TICKER_ALL = 4
WEIGHT_TICKER_PRICE_ONE = 2
WEIGHT_TICKER_PRICE_MANY = 4


class BinanceError(Exception):
    """Base class for Binance client errors."""


class BinanceRestrictedLocationError(BinanceError):
    """HTTP 451: Binance refuses service to this server's location. Not retryable."""


class BinanceBannedError(BinanceError):
    """HTTP 418: this IP is temporarily banned for exceeding rate limits."""

    def __init__(self, retry_after_s: float) -> None:
        super().__init__(f"IP banned by Binance for {retry_after_s:.0f}s (HTTP 418)")
        self.retry_after_s = retry_after_s


class BinanceRequestError(BinanceError):
    """Non-retryable 4XX error (malformed request, unknown symbol, ...)."""

    def __init__(self, status: int, code: int | None, msg: str) -> None:
        super().__init__(f"HTTP {status} code={code} msg={msg}")
        self.status = status
        self.code = code
        self.msg = msg


class BinanceUnavailableError(BinanceError):
    """Retries exhausted on network errors, 5XX or WAF responses."""


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    d = Decimal(str(value))
    return d if d != 0 else None


class BinanceRestClient:
    def __init__(
        self,
        base_url: str,
        limiter: WeightLimiter,
        *,
        timeout_s: float = 10.0,
        max_retries: int = 5,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock_ms: Callable[[], int] = now_ms,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "valtrixo/0.1 (market-data, read-only)"},
        )
        self.limiter = limiter
        self._max_retries = max_retries
        self._sleep = sleep
        self._clock_ms = clock_ms

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> BinanceRestClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ transport
    def _backoff(self, attempt: int) -> float:
        return float(min(30.0, (2**attempt) * 0.5 + random.uniform(0, 0.5)))

    async def _get(self, path: str, params: dict[str, Any] | None, weight: int) -> Any:
        last_error: str = ""
        for attempt in range(self._max_retries + 1):
            await self.limiter.acquire(weight)
            try:
                resp = await self._client.get(path, params=params)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                log.warning(
                    "binance.rest.network_error", extra=ctx(path=path, attempt=attempt, error=last_error)
                )
                await self._sleep(self._backoff(attempt))
                continue

            used = resp.headers.get("x-mbx-used-weight-1m")
            if used is not None and used.isdigit():
                self.limiter.observe_server_usage(int(used))

            status = resp.status_code
            if status == 200:
                return resp.json()
            if status == 451:
                raise BinanceRestrictedLocationError(
                    "Binance returned HTTP 451 (restricted location). Deploy the worker/API in a permitted "
                    "region (e.g. Render Frankfurt or Singapore) and use data-api.binance.vision."
                )
            if status in (418, 429):
                retry_after = float(resp.headers.get("retry-after", "60") or 60)
                self.limiter.block_for(retry_after)
                log.error(
                    "binance.rest.rate_limited",
                    extra=ctx(path=path, status=status, retry_after_s=retry_after),
                )
                if status == 418:
                    raise BinanceBannedError(retry_after)
                last_error = f"HTTP 429 retry_after={retry_after}"
                continue  # the limiter enforces the wait before the next attempt
            if status == 403 or status >= 500:
                last_error = f"HTTP {status}"
                log.warning(
                    "binance.rest.retryable_status", extra=ctx(path=path, status=status, attempt=attempt)
                )
                await self._sleep(self._backoff(attempt) * (4 if status == 403 else 1))
                continue
            code: int | None = None
            msg = resp.text[:300]
            try:
                body = resp.json()
                raw_code = body.get("code") if isinstance(body, dict) else None
                code = int(raw_code) if raw_code is not None else None
                msg = str(body.get("msg", msg)) if isinstance(body, dict) else msg
            except ValueError:
                pass
            raise BinanceRequestError(status, code, msg)
        raise BinanceUnavailableError(f"{path}: retries exhausted ({last_error})")

    # ------------------------------------------------------------------ endpoints
    async def ping(self) -> None:
        await self._get("/api/v3/ping", None, WEIGHT_PING)

    async def server_time(self) -> int:
        data = await self._get("/api/v3/time", None, WEIGHT_TIME)
        return int(data["serverTime"])

    async def exchange_info(self) -> tuple[list[SymbolInfo], int | None]:
        """Spot symbols and the REQUEST_WEIGHT per-minute limit reported by the exchange."""
        data = await self._get("/api/v3/exchangeInfo", {"permissions": "SPOT"}, WEIGHT_EXCHANGE_INFO)
        weight_limit: int | None = None
        for rl in data.get("rateLimits", []):
            if rl.get("rateLimitType") == "REQUEST_WEIGHT" and rl.get("interval") == "MINUTE":
                weight_limit = int(rl["limit"]) // max(int(rl.get("intervalNum", 1)), 1)
        symbols: list[SymbolInfo] = []
        for s in data.get("symbols", []):
            filters = {f.get("filterType"): f for f in s.get("filters", [])}
            price_f = filters.get("PRICE_FILTER", {})
            lot_f = filters.get("LOT_SIZE", {})
            notional_f = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
            symbols.append(
                SymbolInfo(
                    symbol=s["symbol"],
                    base_asset=s["baseAsset"],
                    quote_asset=s["quoteAsset"],
                    status=s.get("status", "UNKNOWN"),
                    is_spot_trading_allowed=bool(s.get("isSpotTradingAllowed", False)),
                    tick_size=_dec(price_f.get("tickSize")),
                    step_size=_dec(lot_f.get("stepSize")),
                    min_qty=_dec(lot_f.get("minQty")),
                    min_notional=_dec(notional_f.get("minNotional")),
                    base_asset_precision=int(s.get("baseAssetPrecision", 8)),
                    quote_asset_precision=int(s.get("quoteAssetPrecision", s.get("quotePrecision", 8))),
                )
            )
        return symbols, weight_limit

    async def tickers_24h(self) -> list[Ticker24h]:
        data = await self._get("/api/v3/ticker/24hr", None, WEIGHT_TICKER_24H_ALL)
        out: list[Ticker24h] = []
        for t in data:
            out.append(
                Ticker24h(
                    symbol=t["symbol"],
                    last_price=Decimal(t["lastPrice"]),
                    price_change_percent=Decimal(t["priceChangePercent"]),
                    high_price=Decimal(t["highPrice"]),
                    low_price=Decimal(t["lowPrice"]),
                    volume=Decimal(t["volume"]),
                    quote_volume=Decimal(t["quoteVolume"]),
                    open_time=int(t["openTime"]),
                    close_time=int(t["closeTime"]),
                    trade_count=int(t.get("count", 0)),
                )
            )
        return out

    async def book_tickers(self) -> list[BookTicker]:
        data = await self._get("/api/v3/ticker/bookTicker", None, WEIGHT_BOOK_TICKER_ALL)
        return [
            BookTicker(
                symbol=b["symbol"],
                bid_price=Decimal(b["bidPrice"]),
                bid_qty=Decimal(b["bidQty"]),
                ask_price=Decimal(b["askPrice"]),
                ask_qty=Decimal(b["askQty"]),
            )
            for b in data
        ]

    async def ticker_prices(self, symbols: list[str]) -> dict[str, Decimal]:
        """Latest trade price per symbol. Binance refuses the whole request if one symbol is unknown
        (BinanceRequestError, code -1121)."""
        if not symbols:
            return {}
        if len(symbols) == 1:
            row = await self._get("/api/v3/ticker/price", {"symbol": symbols[0]}, WEIGHT_TICKER_PRICE_ONE)
            return {row["symbol"]: Decimal(row["price"])}
        listed = "[" + ",".join(f'"{sym}"' for sym in symbols) + "]"
        rows = await self._get("/api/v3/ticker/price", {"symbols": listed}, WEIGHT_TICKER_PRICE_MANY)
        return {r["symbol"]: Decimal(r["price"]) for r in rows}

    async def klines(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = KLINES_MAX_LIMIT,
    ) -> list[Candle]:
        rows = await self.kline_rows(symbol, timeframe, start_ms=start_ms, end_ms=end_ms, limit=limit)
        now = self._clock_ms()
        return [Candle.from_rest_kline(symbol, timeframe, row, now) for row in rows]

    async def kline_rows(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = KLINES_MAX_LIMIT,
    ) -> list[list[Any]]:
        """Klines as Binance sends them (open time, OHLCV as text, close time, ...), for bulk history."""
        if not 1 <= limit <= KLINES_MAX_LIMIT:
            raise ValueError(f"limit must be within 1..{KLINES_MAX_LIMIT}")
        params: dict[str, Any] = {"symbol": symbol, "interval": timeframe.binance_interval, "limit": limit}
        if start_ms is not None:
            params["startTime"] = start_ms
        if end_ms is not None:
            params["endTime"] = end_ms
        rows: list[list[Any]] = await self._get("/api/v3/klines", params, WEIGHT_KLINES)
        return rows

    async def klines_range(
        self, symbol: str, timeframe: Timeframe, start_ms: int, end_ms: int, *, closed_only: bool = True
    ) -> list[Candle]:
        """All klines with ``start_ms <= open_time <= end_ms``, paginating forward 1000 at a time."""
        out: list[Candle] = []
        cursor = timeframe.bucket_start(start_ms)
        while cursor <= end_ms:
            batch = await self.klines(
                symbol, timeframe, start_ms=cursor, end_ms=end_ms, limit=KLINES_MAX_LIMIT
            )
            if not batch:
                break
            out.extend(c for c in batch if c.open_time <= end_ms and (c.is_closed or not closed_only))
            last = batch[-1].open_time
            if last < cursor:  # defensive: never loop on a non-advancing cursor
                break
            cursor = timeframe.next_open(last)
            if len(batch) < KLINES_MAX_LIMIT:
                break
        return out

    async def recent_closed_klines(self, symbol: str, timeframe: Timeframe, count: int) -> list[Candle]:
        """The newest ``count`` closed klines (forming candle excluded)."""
        now = self._clock_ms()
        end_open = timeframe.last_closed_open_time(now)
        start_open = end_open - (count - 1) * timeframe.milliseconds
        return await self.klines_range(symbol, timeframe, start_open, end_open, closed_only=True)

    async def first_daily_open_time(self, symbol: str) -> int | None:
        """Open time of the symbol's first daily kline: a proxy for its listing date."""
        batch = await self.klines(symbol, Timeframe.D1, start_ms=0, limit=1)
        return batch[0].open_time if batch else None
