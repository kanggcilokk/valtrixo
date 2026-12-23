"""Read-only client for Binance USDT-M futures public market data (no keys, no orders).

Used by the futures data service (universe, candles, mark/index/funding/open interest) and by the signal
engine (contract rules, mark price, funding settlements, paper-trade fills). Every endpoint here is public.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from valtrixo.core.models import Candle
from valtrixo.core.timeframes import Timeframe
from valtrixo.market.rate_limit import WeightLimiter

API = "https://fapi.binance.com"
# request weights (Binance USD-M futures docs)
W_EXCHANGE_INFO = 1
W_PREMIUM_ALL = 10
W_TICKER_24H_ALL = 40
W_BOOK_TICKER_ALL = 5
W_OPEN_INTEREST = 1


def klines_weight(limit: int) -> int:
    return 1 if limit < 100 else 2 if limit < 500 else 5 if limit <= 1000 else 10


class FuturesError(RuntimeError):
    pass


@dataclass(frozen=True)
class Contract:
    symbol: str
    step_size: Decimal | None
    min_qty: Decimal | None
    min_notional: Decimal | None
    tick_size: Decimal | None
    base_asset: str = ""
    onboard_ms: int | None = None  # when the contract was listed


@dataclass(frozen=True)
class Premium:
    mark_price: float
    funding_rate: float  # last settled rate, per funding interval
    next_funding_ms: int
    index_price: float | None = None  # spot index the mark tracks


@dataclass(frozen=True)
class FuturesTicker:
    last_price: Decimal
    change_pct: Decimal
    quote_volume: Decimal  # 24h, USDT


@dataclass(frozen=True)
class FuturesBar:
    open_time: int
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Funding:
    time: int
    rate: float
    mark_price: float | None


def _d(v: Any) -> Decimal | None:
    try:
        d = Decimal(str(v))
    except Exception:
        return None
    return d if d > 0 else None


@dataclass
class FuturesClient:
    base_url: str = API
    client: httpx.AsyncClient | None = None
    timeout_s: float = 10.0
    limiter: WeightLimiter | None = None

    async def _get(self, path: str, params: dict[str, Any] | None = None, weight: int = 1) -> Any:
        if self.limiter is not None:
            await self.limiter.acquire(weight)
        own = self.client is None
        c = self.client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            r = await c.get(f"{self.base_url}{path}", params=params)
        except httpx.HTTPError as exc:
            raise FuturesError(f"Binance Futures unreachable: {type(exc).__name__}") from exc
        finally:
            if own:
                await c.aclose()
        if r.status_code == 451:
            raise FuturesError("Binance Futures refused this server's location (HTTP 451)")
        if r.status_code in (418, 429):
            raise FuturesError(f"Binance Futures rate limit (HTTP {r.status_code}); retrying next candle")
        if r.status_code >= 400:
            raise FuturesError(f"Binance Futures error HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    async def contracts(self) -> dict[str, Contract]:
        """USDT-margined perpetuals that are trading, with their order rules."""
        data = await self._get("/fapi/v1/exchangeInfo", weight=W_EXCHANGE_INFO)
        out: dict[str, Contract] = {}
        for s in data.get("symbols", []):
            if (
                s.get("contractType") != "PERPETUAL"
                or s.get("quoteAsset") != "USDT"
                or s.get("status") != "TRADING"
            ):
                continue
            f = {x.get("filterType"): x for x in s.get("filters", [])}
            out[s["symbol"]] = Contract(
                symbol=s["symbol"],
                step_size=_d(f.get("LOT_SIZE", {}).get("stepSize")),
                min_qty=_d(f.get("LOT_SIZE", {}).get("minQty")),
                min_notional=_d(f.get("MIN_NOTIONAL", {}).get("notional")),
                tick_size=_d(f.get("PRICE_FILTER", {}).get("tickSize")),
                base_asset=str(s.get("baseAsset") or ""),
                onboard_ms=int(s["onboardDate"]) if s.get("onboardDate") else None,
            )
        return out

    async def listed(self) -> dict[str, tuple[str, str]]:
        """Every USDT-margined contract Binance still lists, trading or not: (contract type, status)."""
        data = await self._get("/fapi/v1/exchangeInfo", weight=W_EXCHANGE_INFO)
        return {
            s["symbol"]: (str(s.get("contractType")), str(s.get("status")))
            for s in data.get("symbols", [])
            if s.get("quoteAsset") == "USDT"
        }

    async def premium_index(self) -> dict[str, Premium]:
        """Mark price and last funding rate for every contract (one request)."""
        data = await self._get("/fapi/v1/premiumIndex", weight=W_PREMIUM_ALL)
        out: dict[str, Premium] = {}
        for row in data if isinstance(data, list) else [data]:
            try:
                index = row.get("indexPrice")
                out[row["symbol"]] = Premium(
                    float(row["markPrice"]),
                    float(row.get("lastFundingRate") or 0),
                    int(row.get("nextFundingTime") or 0),
                    float(index) if index not in (None, "") else None,
                )
            except (KeyError, ValueError, TypeError):
                continue
        return out

    async def tickers_24h(self) -> dict[str, FuturesTicker]:
        rows = await self._get("/fapi/v1/ticker/24hr", weight=W_TICKER_24H_ALL)
        out: dict[str, FuturesTicker] = {}
        for r in rows:
            try:
                out[r["symbol"]] = FuturesTicker(
                    Decimal(r["lastPrice"]), Decimal(r["priceChangePercent"]), Decimal(r["quoteVolume"])
                )
            except (KeyError, ArithmeticError, TypeError):
                continue
        return out

    async def book_tickers(self) -> dict[str, tuple[Decimal, Decimal]]:
        """Best bid and ask per contract."""
        rows = await self._get("/fapi/v1/ticker/bookTicker", weight=W_BOOK_TICKER_ALL)
        out: dict[str, tuple[Decimal, Decimal]] = {}
        for r in rows:
            try:
                out[r["symbol"]] = (Decimal(r["bidPrice"]), Decimal(r["askPrice"]))
            except (KeyError, ArithmeticError, TypeError):
                continue
        return out

    async def open_interest(self, symbol: str) -> Decimal | None:
        """Open interest in contracts (base asset units)."""
        row = await self._get("/fapi/v1/openInterest", {"symbol": symbol}, weight=W_OPEN_INTEREST)
        try:
            return Decimal(row["openInterest"])
        except (KeyError, ArithmeticError, TypeError):
            return None

    async def candles(
        self, symbol: str, timeframe: Timeframe, start_ms: int, end_ms: int, limit: int, now_ms: int
    ) -> list[Candle]:
        """Full candles (volume, trades, taker volume) with open time in [start_ms, end_ms], oldest first;
        ``is_closed`` is set from ``now_ms``."""
        rows = await self.kline_rows(symbol, timeframe, start_ms, end_ms, limit)
        out = [Candle.from_rest_kline(symbol, timeframe, r, now_ms) for r in rows]
        return [c for c in out if start_ms <= c.open_time <= end_ms]

    async def kline_rows(
        self, symbol: str, timeframe: Timeframe, start_ms: int, end_ms: int, limit: int
    ) -> list[list[Any]]:
        """Klines as Binance sends them (open time, OHLCV as text, close time, ...), for bulk history."""
        params = {
            "symbol": symbol,
            "interval": timeframe.binance_interval,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": limit,
        }
        rows: list[list[Any]] = await self._get("/fapi/v1/klines", params, weight=klines_weight(limit))
        return rows

    async def klines(
        self, symbol: str, start_ms: int, end_ms: int, interval: str = "15m"
    ) -> list[FuturesBar]:
        """Candles with open time in [start_ms, end_ms], oldest first."""
        rows = await self._get(
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": 1000},
            weight=klines_weight(1000),
        )
        out = [FuturesBar(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows]
        return [b for b in out if start_ms <= b.open_time <= end_ms]

    async def funding_history(self, symbol: str, start_ms: int, end_ms: int) -> list[Funding]:
        rows = await self._get(
            "/fapi/v1/fundingRate",
            {"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": 1000},
        )
        out: list[Funding] = []
        for r in rows:
            mark = r.get("markPrice")
            out.append(Funding(int(r["fundingTime"]), float(r["fundingRate"]), float(mark) if mark else None))
        return sorted(out, key=lambda f: f.time)
