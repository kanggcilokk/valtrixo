"""Database access for forecasts: the model registry, issued forecasts, their outcomes and performance."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import RowMapping, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db.models import Asset, Forecast, ForecastModel, FuturesCandle, MarketCandle


async def ensure_models(session: AsyncSession, rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], int]:
    """Register missing models; returns (key, market, horizon) -> id for the given version."""
    stmt = pg_insert(ForecastModel).values(rows)
    await session.execute(stmt.on_conflict_do_nothing(index_elements=["key", "version", "market", "horizon"]))
    versions = {r["version"] for r in rows}
    keys = {r["key"] for r in rows}
    q = select(ForecastModel).where(ForecastModel.version.in_(versions), ForecastModel.key.in_(keys))
    return {(m.key, m.market, m.horizon): m.id for m in (await session.execute(q)).scalars()}


async def models(session: AsyncSession) -> list[ForecastModel]:
    q = select(ForecastModel).order_by(ForecastModel.market, ForecastModel.id)
    return list((await session.execute(q)).scalars())


async def insert_forecasts(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Store new forecasts. A forecast that exists for the same model, symbol and time is kept as it is."""
    if not rows:
        return 0
    stmt = pg_insert(Forecast).values(rows)
    stmt = stmt.on_conflict_do_nothing(index_elements=["symbol", "model_id", "reference_at"])
    result = await session.execute(stmt.returning(Forecast.id))
    return len(result.all())


async def issued_symbols(session: AsyncSession, model_ids: Sequence[int], reference_ms: int) -> set[str]:
    q = select(Forecast.symbol).where(
        Forecast.model_id.in_(list(model_ids)), Forecast.reference_at == ms_to_datetime(reference_ms)
    )
    return set((await session.execute(q.distinct())).scalars())


@dataclass(frozen=True, slots=True)
class OpenForecast:
    id: int
    market: str
    symbol: str
    target_at: datetime
    reference_price: Decimal
    q10: float
    q50: float
    q90: float
    direction: str


async def due_for_scoring(session: AsyncSession, now: datetime, limit: int) -> list[OpenForecast]:
    q = (
        select(
            Forecast.id,
            ForecastModel.market,
            Forecast.symbol,
            Forecast.target_at,
            Forecast.reference_price,
            Forecast.q10,
            Forecast.q50,
            Forecast.q90,
            Forecast.direction,
        )
        .join(ForecastModel, ForecastModel.id == Forecast.model_id)
        .where(Forecast.status == "open", Forecast.target_at <= now)
        .order_by(Forecast.target_at, Forecast.symbol)
        .limit(limit)
    )
    return [OpenForecast(*r) for r in (await session.execute(q)).all()]


async def hourly_closes(
    session: AsyncSession, market: str, symbols: Sequence[str], open_time: datetime
) -> dict[str, Decimal]:
    """Stored close of the 1h candle opening at ``open_time``, per symbol."""
    if market == "futures":
        q = select(FuturesCandle.symbol, FuturesCandle.close).where(
            FuturesCandle.symbol.in_(list(symbols)),
            FuturesCandle.timeframe == Timeframe.H1.value,
            FuturesCandle.open_time == open_time,
        )
    else:
        q = (
            select(Asset.symbol, MarketCandle.close)
            .join(MarketCandle, MarketCandle.asset_id == Asset.id)
            .where(
                Asset.symbol.in_(list(symbols)),
                MarketCandle.timeframe == Timeframe.H1.value,
                MarketCandle.open_time == open_time,
            )
        )
    return {sym: close for sym, close in (await session.execute(q)).all()}


async def save_outcome(session: AsyncSession, forecast_id: int, values: dict[str, Any]) -> None:
    await session.execute(
        update(Forecast).where(Forecast.id == forecast_id, Forecast.status == "open").values(**values)
    )


async def latest(session: AsyncSession, market: str, symbol: str | None = None) -> list[RowMapping]:
    """The newest forecast per symbol and horizon from the model in charge of that horizon: the active model
    when there is one, otherwise the random walk. Only forecasts from the last eight days are looked at."""
    q = text(
        """
        WITH lead AS (
          SELECT DISTINCT ON (horizon) id, key, version, horizon, status
          FROM forecast_models
          WHERE market = :market AND (status = 'active' OR key = 'random_walk')
          ORDER BY horizon, (status = 'active') DESC, id DESC
        )
        SELECT DISTINCT ON (f.symbol, lead.horizon)
          f.symbol, lead.horizon, lead.key AS model, lead.version, (lead.status = 'active') AS edge,
          f.id, f.reference_at, f.target_at, f.valid_until, f.issued_at, f.reference_price,
          f.q10, f.q50, f.q90, f.direction, f.uncertainty, f.regime, f.evidence
        FROM lead JOIN forecasts f ON f.model_id = lead.id
        WHERE f.reference_at > now() - interval '8 days'
          AND (CAST(:symbol AS text) IS NULL OR f.symbol = :symbol)
        ORDER BY f.symbol, lead.horizon, f.reference_at DESC
        """
    )
    return list((await session.execute(q, {"market": market, "symbol": symbol})).mappings())


async def history(
    session: AsyncSession, market: str, symbol: str, horizon: str, limit: int
) -> list[RowMapping]:
    """Finished forecasts of the model in charge, newest first."""
    q = text(
        """
        SELECT f.reference_at, f.target_at, f.reference_price, f.q10, f.q50, f.q90, f.direction, f.status,
               f.actual_price, f.actual_return, f.in_range, f.direction_correct
        FROM forecasts f
        WHERE f.symbol = :symbol AND f.status <> 'open' AND f.model_id = (
          SELECT id FROM forecast_models
          WHERE market = :market AND horizon = :horizon AND (status = 'active' OR key = 'random_walk')
          ORDER BY (status = 'active') DESC, id DESC LIMIT 1
        )
        ORDER BY f.reference_at DESC LIMIT :limit
        """
    )
    args = {"market": market, "symbol": symbol, "horizon": horizon, "limit": limit}
    return list((await session.execute(q, args)).mappings())


async def performance(
    session: AsyncSession, market: str, since: datetime | None, by_regime: bool
) -> list[RowMapping]:
    """Measured results per horizon and model, from scored forecasts only. ``base_pinball`` is the random
    walk's loss on exactly the same symbols and times, so the skill compares like with like."""
    regime = "coalesce(f.regime, 'unknown')" if by_regime else "CAST(NULL AS text)"
    q = text(
        f"""
        SELECT m.horizon, m.key AS model, m.version, m.status, {regime} AS regime,
          count(*) FILTER (WHERE f.status = 'scored') AS scored,
          count(DISTINCT f.reference_at) FILTER (WHERE f.status = 'scored') AS times,
          count(*) FILTER (WHERE f.status = 'open') AS open,
          count(*) FILTER (WHERE f.status = 'no_data') AS no_data,
          count(f.direction_correct) AS directional,
          count(DISTINCT f.reference_at) FILTER (WHERE f.direction_correct IS NOT NULL) AS directional_times,
          avg(f.direction_correct::int) AS direction_accuracy,
          greatest(avg((f.actual_return > 0)::int) FILTER (WHERE f.direction_correct IS NOT NULL),
                   avg((f.actual_return < 0)::int) FILTER (WHERE f.direction_correct IS NOT NULL))
            AS always_one_way,
          avg(abs(f.actual_return - f.q50)) AS mae,
          sqrt(avg(power(f.actual_return - f.q50, 2))) AS rmse,
          avg(f.in_range::int) AS coverage,
          avg(f.pinball) FILTER (WHERE b.pinball IS NOT NULL) AS pinball,
          avg(b.pinball) AS base_pinball
        FROM forecasts f
        JOIN forecast_models m ON m.id = f.model_id
        LEFT JOIN (
          forecasts b JOIN forecast_models bm ON bm.id = b.model_id AND bm.key = 'random_walk'
        ) ON b.symbol = f.symbol AND b.reference_at = f.reference_at AND b.status = 'scored'
             AND bm.market = m.market AND bm.horizon = m.horizon
        WHERE m.market = :market AND (CAST(:since AS timestamptz) IS NULL OR f.reference_at >= :since)
        GROUP BY 1, 2, 3, 4, 5
        """  # noqa: S608 - the only interpolated text is one of two constants above
    )
    return list((await session.execute(q, {"market": market, "since": since})).mappings())
