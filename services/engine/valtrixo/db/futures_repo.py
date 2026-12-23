"""Database access for USDT-M futures market data: universe, candles and metrics."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db.models import Asset, FuturesCandle, FuturesMetric, FuturesSymbol, TradingJournal

FUTURES_ONLY = "FUTURES_ONLY"  # exchange_status of an asset row for a contract without a Spot pair

CANDLE_VALUES = (
    "close_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trades",
    "taker_buy_base",
    "taker_buy_quote",
)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _row(c: Candle) -> dict[str, Any]:
    return {
        "symbol": c.symbol,
        "timeframe": c.timeframe.value,
        "open_time": ms_to_datetime(c.open_time),
        "close_time": ms_to_datetime(c.close_time),
        "open": c.open,
        "high": c.high,
        "low": c.low,
        "close": c.close,
        "volume": c.volume,
        "quote_volume": c.quote_volume,
        "trades": c.trades,
        "taker_buy_base": c.taker_buy_base,
        "taker_buy_quote": c.taker_buy_quote,
    }


async def upsert_candles(session: AsyncSession, candles: Iterable[Candle]) -> int:
    """Store closed candles; a later copy of the same candle replaces the earlier one. Forming candles are
    refused."""
    rows = []
    for c in candles:
        if not c.is_closed:
            raise ValueError("forming candles must not be written to futures_candles")
        rows.append(_row(c))
    if not rows:
        return 0
    written = 0
    for i in range(0, len(rows), 2000):  # stay under PostgreSQL's bind-parameter limit
        stmt = pg_insert(FuturesCandle).values(rows[i : i + 2000])
        stmt = stmt.on_conflict_do_update(
            index_elements=["symbol", "timeframe", "open_time"],
            set_={k: stmt.excluded[k] for k in CANDLE_VALUES},
        )
        result = await session.execute(stmt)
        written += int(getattr(result, "rowcount", 0) or 0)
    return written


async def latest_open_times(
    session: AsyncSession, symbols: Sequence[str], timeframe: Timeframe
) -> dict[str, int]:
    """Open time of the newest stored candle per symbol."""
    if not symbols:
        return {}
    q = (
        select(FuturesCandle.symbol, func.max(FuturesCandle.open_time))
        .where(FuturesCandle.symbol.in_(list(symbols)), FuturesCandle.timeframe == timeframe.value)
        .group_by(FuturesCandle.symbol)
    )
    return {sym: _ms(t) for sym, t in (await session.execute(q)).all()}


def _to_candle(r: FuturesCandle) -> Candle:
    return Candle(
        symbol=r.symbol,
        timeframe=Timeframe(r.timeframe),
        open_time=_ms(r.open_time),
        close_time=_ms(r.close_time),
        open=r.open,
        high=r.high,
        low=r.low,
        close=r.close,
        volume=r.volume,
        quote_volume=r.quote_volume,
        trades=r.trades,
        taker_buy_base=r.taker_buy_base,
        taker_buy_quote=r.taker_buy_quote,
        is_closed=True,
        source=CandleSource.REST,
    )


async def closed_candles(
    session: AsyncSession,
    symbol: str,
    timeframe: Timeframe,
    *,
    limit: int = 500,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> list[Candle]:
    """Newest ``limit`` stored candles (optionally bounded), oldest first."""
    q = select(FuturesCandle).where(
        FuturesCandle.symbol == symbol, FuturesCandle.timeframe == timeframe.value
    )
    if start_ms is not None:
        q = q.where(FuturesCandle.open_time >= ms_to_datetime(start_ms))
    if end_ms is not None:
        q = q.where(FuturesCandle.open_time <= ms_to_datetime(end_ms))
    rows = list((await session.execute(q.order_by(desc(FuturesCandle.open_time)).limit(limit))).scalars())
    rows.reverse()
    return [_to_candle(r) for r in rows]


async def universe(session: AsyncSession) -> list[FuturesSymbol]:
    q = select(FuturesSymbol).where(FuturesSymbol.in_universe.is_(True)).order_by(FuturesSymbol.universe_rank)
    return list((await session.execute(q)).scalars())


async def position_symbols(session: AsyncSession) -> list[str]:
    """Contracts with an open live position in the journal that still trade. Their candles are kept even
    outside the universe, so the advice for the position has data."""
    q = (
        select(Asset.symbol)
        .join(TradingJournal, TradingJournal.asset_id == Asset.id)
        .join(FuturesSymbol, FuturesSymbol.symbol == Asset.symbol)
        .where(
            TradingJournal.market == "futures",
            TradingJournal.is_paper.is_(False),
            TradingJournal.exit_time.is_(None),
        )
        .distinct()
    )
    return sorted((await session.execute(q)).scalars())


async def contract_symbols(session: AsyncSession) -> list[str]:
    """Contracts that trade now."""
    return list(
        (await session.execute(select(FuturesSymbol.symbol).order_by(FuturesSymbol.symbol))).scalars()
    )


async def ensure_assets(session: AsyncSession, contracts: Sequence[FuturesSymbol]) -> dict[str, Asset]:
    """The ``assets`` row of each contract, which signals and journal entries refer to. A contract without a
    Spot pair of the same name (1000PEPEUSDT) gets a row that is never part of the Spot universe."""
    symbols = [c.symbol for c in contracts]
    q = select(Asset).where(Asset.symbol.in_(symbols))
    found = {a.symbol: a for a in (await session.execute(q)).scalars()}
    missing = [c for c in contracts if c.symbol not in found]
    if missing:
        stmt = pg_insert(Asset).values(
            [
                {
                    "symbol": c.symbol,
                    "base_asset": (c.base_asset or c.symbol.removesuffix("USDT"))[:20],
                    "quote_asset": "USDT",
                    "exchange_status": FUTURES_ONLY,
                    "is_spot_trading_allowed": False,
                    "tick_size": c.tick_size,
                    "step_size": c.step_size,
                    "min_qty": c.min_qty,
                    "min_notional": c.min_notional,
                    "base_asset_precision": 8,
                    "quote_asset_precision": 8,
                }
                for c in missing
            ]
        )
        await session.execute(stmt.on_conflict_do_nothing(index_elements=["symbol"]))
        found = {a.symbol: a for a in (await session.execute(q)).scalars()}
    return found


async def count_stored(
    session: AsyncSession, symbols: Sequence[str], timeframe: Timeframe, open_ms: int
) -> int:
    """How many of ``symbols`` have stored the candle opening at ``open_ms``."""
    if not symbols:
        return 0
    q = (
        select(func.count())
        .select_from(FuturesCandle)
        .where(
            FuturesCandle.symbol.in_(list(symbols)),
            FuturesCandle.timeframe == timeframe.value,
            FuturesCandle.open_time == ms_to_datetime(open_ms),
        )
    )
    return int((await session.execute(q)).scalar_one())


async def insert_metrics(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    if rows:
        stmt = pg_insert(FuturesMetric).values(rows)
        await session.execute(stmt.on_conflict_do_nothing(index_elements=["symbol", "captured_at"]))


async def latest_metrics(session: AsyncSession, symbols: Sequence[str]) -> dict[str, FuturesMetric]:
    if not symbols:
        return {}
    newest = (
        select(FuturesMetric.symbol, func.max(FuturesMetric.captured_at).label("t"))
        .where(FuturesMetric.symbol.in_(list(symbols)))
        .group_by(FuturesMetric.symbol)
        .subquery()
    )
    q = select(FuturesMetric).join(
        newest, (newest.c.symbol == FuturesMetric.symbol) & (newest.c.t == FuturesMetric.captured_at)
    )
    return {m.symbol: m for m in (await session.execute(q)).scalars()}


async def metrics_history(session: AsyncSession, symbol: str, since: datetime) -> list[FuturesMetric]:
    q = (
        select(FuturesMetric)
        .where(FuturesMetric.symbol == symbol, FuturesMetric.captured_at >= since)
        .order_by(FuturesMetric.captured_at)
    )
    return list((await session.execute(q)).scalars())


async def prune(session: AsyncSession, now: datetime, keep_days: dict[str, int], metrics_days: int) -> int:
    """Delete candles and metrics older than their retention. Returns rows deleted."""
    gone = 0
    for tf, days in keep_days.items():
        result = await session.execute(
            delete(FuturesCandle).where(
                FuturesCandle.timeframe == tf, FuturesCandle.open_time < now - timedelta(days=days)
            )
        )
        gone += int(getattr(result, "rowcount", 0) or 0)
    result = await session.execute(
        delete(FuturesMetric).where(FuturesMetric.captured_at < now - timedelta(days=metrics_days))
    )
    return gone + int(getattr(result, "rowcount", 0) or 0)
