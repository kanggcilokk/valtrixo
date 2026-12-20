"""Read-only client for Binance USDT-M futures public market data (no keys, no orders).

Used by the signal engine for contract rules, mark price and funding rate, the 15m futures candles that
paper trades are filled on, and funding settlements. Every endpoint here is public.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

API = "https://fapi.binance.com"


class FuturesError(RuntimeError):
    pass


@dataclass(frozen=True)
class Contract:
    symbol: str
    step_size: Decimal | None
    min_qty: Decimal | None
    min_notional: Decimal | None
    tick_size: Decimal | None


@dataclass(frozen=True)
class Premium:
    mark_price: float
    funding_rate: float  # last settled rate, per funding interval
    next_funding_ms: int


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

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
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
        data = await self._get("/fapi/v1/exchangeInfo")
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
            )
        return out

    async def premium_index(self) -> dict[str, Premium]:
        """Mark price and last funding rate for every contract (one request)."""
        data = await self._get("/fapi/v1/premiumIndex")
        out: dict[str, Premium] = {}
        for row in data if isinstance(data, list) else [data]:
            try:
                out[row["symbol"]] = Premium(
                    float(row["markPrice"]),
                    float(row.get("lastFundingRate") or 0),
                    int(row.get("nextFundingTime") or 0),
                )
            except (KeyError, ValueError, TypeError):
                continue
        return out

    async def klines(
        self, symbol: str, start_ms: int, end_ms: int, interval: str = "15m"
    ) -> list[FuturesBar]:
        """Candles with open time in [start_ms, end_ms], oldest first."""
        rows = await self._get(
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": 1000},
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
