"""Data-access functions. Writes are idempotent; timestamps are converted to/from UTC milliseconds here."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, delete, desc, func, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.models import Candle, CandleSource, SymbolInfo
from valtrixo.core.timeframes import Timeframe, datetime_to_ms, ms_to_datetime
from valtrixo.db.models import (
    Asset,
    MarketCandle,
    MarketCandleForming,
    MarketSnapshot,
    ScannerRun,
    ScannerState,
    Signal,
)
from valtrixo.market.universe import UniverseSelection

BATCH = 1000


def _n(d: Decimal | None) -> Decimal | None:
    """Drop trailing zeros so numeric values are stored compactly (exact value unchanged)."""
    return None if d is None else d.normalize()


def _chunks(rows: Sequence[dict[str, Any]], size: int = BATCH) -> Iterable[Sequence[dict[str, Any]]]:
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


# ------------------------------------------------------------------------------------------ assets
async def upsert_assets(session: AsyncSession, symbols: Iterable[SymbolInfo]) -> dict[str, int]:
    rows = [
        {
            "symbol": s.symbol,
            "base_asset": s.base_asset,
            "quote_asset": s.quote_asset,
            "exchange_status": s.status,
            "is_spot_trading_allowed": s.is_spot_trading_allowed,
            "tick_size": _n(s.tick_size),
            "step_size": _n(s.step_size),
            "min_qty": _n(s.min_qty),
            "min_notional": _n(s.min_notional),
            "base_asset_precision": s.base_asset_precision,
            "quote_asset_precision": s.quote_asset_precision,
        }
        for s in symbols
    ]
    for chunk in _chunks(rows, 500):
        stmt = pg_insert(Asset).values(list(chunk))
        cols: dict[str, Any] = {c: stmt.excluded[c] for c in chunk[0] if c != "symbol"}
        cols["updated_at"] = func.now()
        await session.execute(stmt.on_conflict_do_update(index_elements=[Asset.symbol], set_=cols))
    return await asset_ids(session)


async def asset_ids(session: AsyncSession) -> dict[str, int]:
    result = await session.execute(select(Asset.symbol, Asset.id))
    return {sym: aid for sym, aid in result.all()}


async def listing_cache(session: AsyncSession) -> dict[str, int | None]:
    result = await session.execute(select(Asset.symbol, Asset.listed_at).where(Asset.listed_at.is_not(None)))
    return {sym: datetime_to_ms(ts) for sym, ts in result.all() if ts is not None}


async def apply_universe(
    session: AsyncSession, selection: UniverseSelection, listing: Mapping[str, int | None]
) -> None:
    await session.execute(update(Asset).values(in_universe=False, universe_rank=None))
    for rank, cand in enumerate(selection.selected, start=1):
        await session.execute(
            update(Asset)
            .where(Asset.symbol == cand.symbol)
            .values(in_universe=True, universe_rank=rank, exclusion_reason=None)
        )
    if selection.held:  # watched because they are held: no rank, so signal scans leave them out
        await session.execute(update(Asset).where(Asset.symbol.in_(selection.held)).values(in_universe=True))
    for symbol, reason in selection.excluded.items():
        await session.execute(
            update(Asset).where(Asset.symbol == symbol).values(exclusion_reason=reason.value)
        )
    for symbol, listed in listing.items():
        if listed is not None:
            await session.execute(
                update(Asset)
                .where(Asset.symbol == symbol, Asset.listed_at.is_(None))
                .values(listed_at=ms_to_datetime(listed))
            )


@dataclass(frozen=True, slots=True)
class AssetRow:
    id: int
    symbol: str
    base_asset: str
    quote_asset: str
    in_universe: bool
    universe_rank: int | None
    exclusion_reason: str | None
    listed_at: datetime | None
    tick_size: Decimal | None
    step_size: Decimal | None
    min_notional: Decimal | None


async def list_assets(session: AsyncSession, universe_only: bool = True) -> list[AssetRow]:
    q = select(Asset)
    if universe_only:
        q = q.where(Asset.in_universe.is_(True)).order_by(Asset.universe_rank.nulls_last(), Asset.symbol)
    else:
        q = q.order_by(Asset.symbol)
    result = await session.execute(q)
    return [
        AssetRow(
            a.id,
            a.symbol,
            a.base_asset,
            a.quote_asset,
            a.in_universe,
            a.universe_rank,
            a.exclusion_reason,
            a.listed_at,
            a.tick_size,
            a.step_size,
            a.min_notional,
        )
        for a in result.scalars()
    ]


# ----------------------------------------------------------------------------------------- candles
def _candle_row(c: Candle, asset_id: int) -> dict[str, Any]:
    return {
        "asset_id": asset_id,
        "timeframe": c.timeframe.value,
        "open_time": ms_to_datetime(c.open_time),
        "close_time": ms_to_datetime(c.close_time),
        "open": _n(c.open),
        "high": _n(c.high),
        "low": _n(c.low),
        "close": _n(c.close),
        "volume": _n(c.volume),
        "quote_volume": _n(c.quote_volume),
        "trades": c.trades,
        "taker_buy_base": _n(c.taker_buy_base),
        "taker_buy_quote": _n(c.taker_buy_quote),
        "source": c.source.value,
    }


_VALUE_COLS = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trades",
    "taker_buy_base",
    "taker_buy_quote",
    "source",
    "close_time",
)


async def upsert_closed_candles(
    session: AsyncSession, candles: Iterable[Candle], ids: Mapping[str, int]
) -> int:
    """Insert closed candles; update an existing row only when values change.

    Precedence: a native Binance candle (rest/ws) replaces a locally aggregated one, but an aggregated
    candle never replaces a native one. Forming candles are rejected.
    """
    rows = []
    for c in candles:
        if not c.is_closed:
            raise ValueError("forming candles must not be written to market_candles")
        aid = ids.get(c.symbol)
        if aid is not None:
            rows.append(_candle_row(c, aid))
    written = 0
    for chunk in _chunks(rows):
        stmt = pg_insert(MarketCandle).values(list(chunk))
        ex = stmt.excluded
        tbl = MarketCandle.__table__.c
        stmt = stmt.on_conflict_do_update(
            index_elements=[MarketCandle.asset_id, MarketCandle.timeframe, MarketCandle.open_time],
            set_={col: ex[col] for col in _VALUE_COLS} | {"ingested_at": func.now()},
            where=and_(
                or_(tbl.source == CandleSource.AGGREGATED.value, ex.source != CandleSource.AGGREGATED.value),
                tuple_(*(tbl[c] for c in _VALUE_COLS)).is_distinct_from(
                    tuple_(*(ex[c] for c in _VALUE_COLS))
                ),
            ),
        )
        result = await session.execute(stmt)
        written += result.rowcount or 0  # type: ignore[attr-defined]
    return written


def _row_to_candle(symbol: str, row: Any) -> Candle:
    tf = Timeframe(row.timeframe)
    return Candle(
        symbol=symbol,
        timeframe=tf,
        open_time=datetime_to_ms(row.open_time),
        close_time=datetime_to_ms(row.close_time),
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        quote_volume=row.quote_volume,
        trades=row.trades,
        taker_buy_base=row.taker_buy_base,
        taker_buy_quote=row.taker_buy_quote,
        is_closed=True,
        source=CandleSource(row.source),
    )


async def get_closed_candles(
    session: AsyncSession,
    symbol: str,
    timeframe: Timeframe,
    *,
    limit: int = 500,
    end_ms: int | None = None,
    start_ms: int | None = None,
) -> list[Candle]:
    """Newest ``limit`` closed candles (optionally bounded), returned oldest first."""
    q = (
        select(MarketCandle)
        .join(Asset, Asset.id == MarketCandle.asset_id)
        .where(Asset.symbol == symbol, MarketCandle.timeframe == timeframe.value)
    )
    if end_ms is not None:
        q = q.where(MarketCandle.open_time <= ms_to_datetime(end_ms))
    if start_ms is not None:
        q = q.where(MarketCandle.open_time >= ms_to_datetime(start_ms))
    q = q.order_by(desc(MarketCandle.open_time)).limit(limit)
    result = await session.execute(q)
    rows = list(result.scalars())
    rows.reverse()
    return [_row_to_candle(symbol, r) for r in rows]


async def latest_closed_open_times(session: AsyncSession, timeframe: Timeframe) -> dict[int, int]:
    """asset_id -> newest closed open time (ms) for ``timeframe``; uses the primary-key index."""
    q = text(
        """
        SELECT a.id AS asset_id, lc.open_time
        FROM assets a
        CROSS JOIN LATERAL (
          SELECT open_time FROM market_candles mc
          WHERE mc.asset_id = a.id AND mc.timeframe = :tf
          ORDER BY open_time DESC LIMIT 1
        ) lc
        WHERE a.in_universe
        """
    )
    result = await session.execute(q, {"tf": timeframe.value})
    return {row.asset_id: datetime_to_ms(row.open_time) for row in result}


async def count_candles(session: AsyncSession, asset_id: int, timeframe: Timeframe) -> int:
    q = (
        select(func.count())
        .select_from(MarketCandle)
        .where(MarketCandle.asset_id == asset_id, MarketCandle.timeframe == timeframe.value)
    )
    return int((await session.execute(q)).scalar_one())


# ----------------------------------------------------------------------------------------- forming
async def upsert_forming(
    session: AsyncSession, candles: Iterable[tuple[Candle, bool]], ids: Mapping[str, int], now: datetime
) -> None:
    rows = []
    for c, partial in candles:
        aid = ids.get(c.symbol)
        if aid is None or c.is_closed:
            continue
        rows.append(
            {
                "asset_id": aid,
                "timeframe": c.timeframe.value,
                "open_time": ms_to_datetime(c.open_time),
                "open": _n(c.open),
                "high": _n(c.high),
                "low": _n(c.low),
                "close": _n(c.close),
                "volume": _n(c.volume),
                "quote_volume": _n(c.quote_volume),
                "trades": c.trades,
                "is_partial": partial,
                "updated_at": now,
            }
        )
    for chunk in _chunks(rows):
        stmt = pg_insert(MarketCandleForming).values(list(chunk))
        cols = {k: stmt.excluded[k] for k in chunk[0] if k not in ("asset_id", "timeframe")}
        stmt = stmt.on_conflict_do_update(
            index_elements=[MarketCandleForming.asset_id, MarketCandleForming.timeframe],
            set_=cols,
            where=MarketCandleForming.open_time <= stmt.excluded.open_time,  # never move backwards
        )
        await session.execute(stmt)


async def get_forming(session: AsyncSession, symbol: str, timeframe: Timeframe) -> MarketCandleForming | None:
    q = (
        select(MarketCandleForming)
        .join(Asset, Asset.id == MarketCandleForming.asset_id)
        .where(Asset.symbol == symbol, MarketCandleForming.timeframe == timeframe.value)
    )
    return (await session.execute(q)).scalar_one_or_none()


# ----------------------------------------------------------------------------------------- scanner
async def create_scanner_run(
    session: AsyncSession, worker_id: str, universe: list[str], now: datetime
) -> int:
    run = ScannerRun(started_at=now, status="running", worker_id=worker_id, universe=universe, details={})
    session.add(run)
    await session.flush()
    return run.id


async def finish_scanner_run(
    session: AsyncSession,
    run_id: int,
    *,
    status: str,
    now: datetime,
    scanned: int,
    ok: int,
    degraded: int,
    error: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    await session.execute(
        update(ScannerRun)
        .where(ScannerRun.id == run_id)
        .values(
            status=status,
            finished_at=now,
            assets_scanned=scanned,
            assets_ok=ok,
            assets_degraded=degraded,
            error=error,
            details=details or {},
        )
    )


async def insert_snapshots(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    keys = {k for r in rows for k in r}
    rows = [{k: r.get(k) for k in keys} for r in rows]  # multi-row VALUES needs identical keys
    for chunk in _chunks(rows):
        await session.execute(pg_insert(MarketSnapshot).values(list(chunk)))


async def latest_completed_run(session: AsyncSession) -> ScannerRun | None:
    q = (
        select(ScannerRun)
        .where(ScannerRun.status.in_(("completed", "partial")))
        .order_by(desc(ScannerRun.started_at))
        .limit(1)
    )
    return (await session.execute(q)).scalar_one_or_none()


async def snapshots_for_run(session: AsyncSession, run_id: int) -> list[tuple[MarketSnapshot, str]]:
    q = (
        select(MarketSnapshot, Asset.symbol)
        .join(Asset, Asset.id == MarketSnapshot.asset_id)
        .where(MarketSnapshot.scanner_run_id == run_id)
        .order_by(MarketSnapshot.universe_rank.nulls_last(), Asset.symbol)
    )
    return [(snap, sym) for snap, sym in (await session.execute(q)).all()]


async def recent_runs(session: AsyncSession, limit: int = 20) -> list[ScannerRun]:
    q = select(ScannerRun).order_by(desc(ScannerRun.started_at)).limit(limit)
    return list((await session.execute(q)).scalars())


async def get_scanner_state(session: AsyncSession) -> ScannerState:
    state = await session.get(ScannerState, 1)
    if state is None:
        raise RuntimeError("scanner_state row missing: run `alembic upgrade head`")
    return state


async def set_desired_state(session: AsyncSession, desired: str, by: str, now: datetime) -> ScannerState:
    if desired not in ("running", "stopped"):
        raise ValueError("desired state must be 'running' or 'stopped'")
    await session.execute(
        update(ScannerState)
        .where(ScannerState.id == 1)
        .values(desired_state=desired, desired_updated_at=now, desired_updated_by=by)
    )
    return await get_scanner_state(session)


async def report_observed_state(
    session: AsyncSession,
    *,
    observed: str,
    worker_id: str,
    now: datetime,
    started_at: datetime | None,
    last_error: str | None,
    details: dict[str, Any],
) -> None:
    await session.execute(
        update(ScannerState)
        .where(ScannerState.id == 1)
        .values(
            observed_state=observed,
            worker_id=worker_id,
            heartbeat_at=now,
            started_at=started_at,
            last_error=last_error,
            details=details,
        )
    )


# --------------------------------------------------------------------------------------- retention
async def apply_retention(
    session: AsyncSession,
    retention_days: Mapping[str, int],
    now: datetime,
    *,
    snapshot_days: int = 14,
    run_days: int = 90,
) -> dict[str, int]:
    """Delete data past its retention window. 0 days = keep forever. Signals are never deleted here."""
    deleted: dict[str, int] = {}
    for tf, days in retention_days.items():
        if days <= 0:
            continue
        cutoff = now - timedelta(days=days)
        res = await session.execute(
            delete(MarketCandle).where(MarketCandle.timeframe == tf, MarketCandle.open_time < cutoff)
        )
        deleted[f"candles_{tf}"] = res.rowcount or 0  # type: ignore[attr-defined]
    res = await session.execute(
        delete(MarketSnapshot).where(MarketSnapshot.captured_at < now - timedelta(days=snapshot_days))
    )
    deleted["snapshots"] = res.rowcount or 0  # type: ignore[attr-defined]
    referenced = select(Signal.scanner_run_id).where(Signal.scanner_run_id.is_not(None))
    res = await session.execute(
        delete(ScannerRun).where(
            ScannerRun.started_at < now - timedelta(days=run_days), ScannerRun.id.not_in(referenced)
        )
    )
    deleted["scanner_runs"] = res.rowcount or 0  # type: ignore[attr-defined]
    return deleted
