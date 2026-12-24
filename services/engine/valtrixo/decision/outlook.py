"""Reads what the long-term rule and the page about a coin need from the database."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.timeframes import DAY_MS, Timeframe, ms_to_datetime
from valtrixo.db import decision_repo as drepo
from valtrixo.db import onchain_repo as orepo
from valtrixo.db import repositories as repo
from valtrixo.decision import fundamentals as fu
from valtrixo.decision import longterm as lt
from valtrixo.signals.bars import Bars

BTC = "BTC"
QUOTE = "USDT"
BTC_DAYS = 1000
COIN_DAYS = 400
LATE_DAYS = 2  # an older daily candle says nothing about the market now


async def _daily(session: AsyncSession, symbol: str, limit: int, now_ms: int) -> Bars:
    """Closed daily candles; empty when the newest is not of yesterday."""
    rows = await repo.get_closed_candles(session, symbol, Timeframe.D1, limit=limit, end_ms=now_ms - DAY_MS)
    b = Bars.from_candles(Timeframe.D1, rows)
    return b if len(b) and now_ms - int(b.open_time[-1]) < (LATE_DAYS + 1) * DAY_MS else b.until(0)


async def market(session: AsyncSession, now_ms: int) -> lt.MarketNow | None:
    """BTC as the long-term rule sees it at the newest daily close."""
    btc = await _daily(session, BTC + QUOTE, BTC_DAYS, now_ms)
    if not len(btc):
        return None
    since = ms_to_datetime(int(btc.open_time[0]) - (lt.FRESH_DAYS + 1) * DAY_MS)
    return lt.market_now(lt.regimes(btc, await orepo.mvrv(session, BTC, since)))


async def test_report(session: AsyncSession) -> dict[str, Any] | None:
    """The newest history test of the long-term rule on this server."""
    row = (await drepo.newest_records(session, "spot", lt.VERSION)).get(lt.KEY)
    return row.details if row is not None else None


def supported(report: dict[str, Any] | None) -> bool:
    return report is not None and report.get("verdict") == "passed"


@dataclass(frozen=True, slots=True)
class Range:
    days: int
    low: float
    high: float
    inside: float  # share of the cases in history that ended inside such a range


@dataclass(frozen=True, slots=True)
class CoinView:
    price: float | None
    volatility_pct: float | None  # a day
    ranges: list[Range]
    fundamentals: fu.Fundamentals | None


async def coin(session: AsyncSession, asset: str, now_ms: int, report: dict[str, Any] | None) -> CoinView:
    now = ms_to_datetime(now_ms)
    b = await _daily(session, asset + QUOTE, COIN_DAYS, now_ms)
    days = await orepo.days(session, asset, now - timedelta(days=lt.YEAR + fu.WINDOW + fu.NEAR + 5))
    closes: dict[datetime, float] = {
        ms_to_datetime(int(t)): float(c) for t, c in zip(b.open_time, b.close, strict=True)
    }
    found = fu.look(days, closes, now)
    if not len(b):
        return CoinView(None, None, [], found)
    price, sigma = float(b.close[-1]), lt.volatility(b.close)
    ranges = []
    for r in (report or {}).get("ranges", []) if sigma is not None else []:
        if r["passed"] and sigma is not None:
            low, high = lt.price_range(price, sigma, r["days"])
            ranges.append(Range(r["days"], low, high, r["inside"]))
    return CoinView(price, sigma * 100 if sigma is not None else None, ranges, found)
