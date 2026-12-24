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
from valtrixo.forecast.baseline import SIDE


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


async def add_trained_model(session: AsyncSession, row: dict[str, Any]) -> int:
    """Register a newly trained model and retire the earlier ones of the same key, market and horizon."""
    await session.execute(
        update(ForecastModel)
        .where(
            ForecastModel.key == row["key"],
            ForecastModel.market == row["market"],
            ForecastModel.horizon == row["horizon"],
            ForecastModel.status.in_(("active", "candidate")),
        )
        .values(status="retired")
    )
    added = await session.execute(pg_insert(ForecastModel).values(row).returning(ForecastModel.id))
    return int(added.scalar_one())


async def trained_models(session: AsyncSession, key: str, since: datetime) -> list[ForecastModel]:
    """Models in use (active, or candidate for comparison) that were trained after ``since``."""
    q = select(ForecastModel).where(
        ForecastModel.key == key,
        ForecastModel.status.in_(("active", "candidate")),
        ForecastModel.created_at >= since,
    )
    return list((await session.execute(q)).scalars())


@dataclass(frozen=True, slots=True)
class LiveRecord:
    """How issued forecasts of one kind of model did against the random walk on the same coins and times."""

    times: int
    skill_pct: float
    directional_times: int
    direction_accuracy: float | None
    always_one_way: float | None


async def live_record(
    session: AsyncSession, market: str, horizon: str, key: str, since: datetime
) -> LiveRecord | None:
    for r in await performance(session, market, since, False):
        if r["horizon"] == horizon and r["model"] == key and r["scored"] and r["base_pinball"]:
            accuracy, one_way = r["direction_accuracy"], r["always_one_way"]
            return LiveRecord(
                int(r["times"]),
                (1 - float(r["pinball"]) / float(r["base_pinball"])) * 100,
                int(r["directional_times"]),
                float(accuracy) if accuracy is not None else None,
                float(one_way) if one_way is not None else None,
            )
    return None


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
    """The newest forecast per symbol and horizon. Where the horizon has an active model, its forecast is the
    one; a coin it could not forecast in that round falls back to the random walk's. ``edge`` is about the
    direction: whether the model's direction was proven out of sample. ``validated`` is about the range. Only
    forecasts from the last eight days are looked at."""
    q = text(
        """
        SELECT DISTINCT ON (f.symbol, m.horizon)
          f.symbol, m.horizon, m.key AS model, m.version, (m.status = 'active') AS validated,
          (m.status = 'active' AND coalesce((m.validation->>'direction_passed')::boolean, false)) AS edge,
          f.id, f.reference_at, f.target_at, f.valid_until, f.issued_at, f.reference_price,
          f.q10, f.q50, f.q90, f.direction, f.uncertainty, f.regime, f.evidence
        FROM forecast_models m JOIN forecasts f ON f.model_id = m.id
        WHERE m.market = :market AND (m.status = 'active' OR m.key = 'random_walk')
          AND f.reference_at > now() - interval '8 days'
          AND (CAST(:symbol AS text) IS NULL OR f.symbol = :symbol)
        ORDER BY f.symbol, m.horizon, f.reference_at DESC, (m.status = 'active') DESC
        """
    )
    return list((await session.execute(q, {"market": market, "symbol": symbol})).mappings())


async def latest_sides(session: AsyncSession, market: str, symbol: str | None = None) -> list[RowMapping]:
    """The newest answer to "higher or lower" per symbol and horizon, proven or not."""
    q = text(
        """
        SELECT DISTINCT ON (f.symbol, m.horizon)
          f.symbol, m.horizon, f.model_id, f.reference_at, f.chance_up, f.evidence
        FROM forecast_models m JOIN forecasts f ON f.model_id = m.id
        WHERE m.market = :market AND m.key = :key AND f.chance_up IS NOT NULL
          AND f.reference_at > now() - interval '8 days'
          AND (CAST(:symbol AS text) IS NULL OR f.symbol = :symbol)
        ORDER BY f.symbol, m.horizon, f.reference_at DESC, m.id DESC
        """
    )
    args = {"market": market, "symbol": symbol, "key": SIDE}
    return list((await session.execute(q, args)).mappings())


async def validations(session: AsyncSession, ids: set[int]) -> dict[int, dict[str, Any]]:
    q = select(ForecastModel.id, ForecastModel.validation).where(ForecastModel.id.in_(ids))
    return {i: v or {} for i, v in (await session.execute(q)).all()} if ids else {}


async def market_facts(session: AsyncSession, market: str, symbol: str) -> RowMapping | None:
    """The newest description of the market (regime and facts), which is stored with the random walk."""
    q = text(
        """
        SELECT f.regime, f.evidence, f.reference_at
        FROM forecasts f JOIN forecast_models m ON m.id = f.model_id
        WHERE m.market = :market AND m.key = 'random_walk' AND f.symbol = :symbol
          AND f.reference_at > now() - interval '8 days'
        ORDER BY f.reference_at DESC LIMIT 1
        """
    )
    return (await session.execute(q, {"market": market, "symbol": symbol})).mappings().first()


async def history(
    session: AsyncSession, market: str, symbol: str, horizon: str, limit: int
) -> list[RowMapping]:
    """Finished forecasts of the kind of model in charge of the horizon now, newest first. Earlier versions of
    it are included: they were issued by the same procedure, trained a few weeks earlier."""
    q = text(
        """
        SELECT f.reference_at, f.target_at, f.reference_price, f.q10, f.q50, f.q90, f.direction, f.status,
               f.actual_price, f.actual_return, f.in_range, f.direction_correct
        FROM forecasts f JOIN forecast_models m ON m.id = f.model_id
        WHERE f.symbol = :symbol AND f.status <> 'open' AND m.market = :market AND m.horizon = :horizon
          AND m.key = coalesce((SELECT key FROM forecast_models
                                WHERE market = :market AND horizon = :horizon AND status = 'active'),
                               'random_walk')
        ORDER BY f.reference_at DESC LIMIT :limit
        """
    )
    args = {"market": market, "symbol": symbol, "horizon": horizon, "limit": limit}
    return list((await session.execute(q, args)).mappings())


async def performance(
    session: AsyncSession, market: str, since: datetime | None, by_regime: bool
) -> list[RowMapping]:
    """Measured results per horizon and kind of model, from scored forecasts only. A trained model is replaced
    every week by a newer version of itself; its versions count as one record. ``base_pinball`` is the random
    walk's loss on exactly the same symbols and times, so the skill compares like with like."""
    regime = "coalesce(f.regime, 'unknown')" if by_regime else "CAST(NULL AS text)"
    q = text(
        f"""
        SELECT r.*, newest.version, newest.status FROM (
        SELECT m.horizon, m.key AS model, max(m.id) AS newest_id, {regime} AS regime,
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
        GROUP BY 1, 2, 4
        ) r JOIN forecast_models newest ON newest.id = r.newest_id
        """  # noqa: S608 - the only interpolated text is one of two constants above
    )
    return list((await session.execute(q, {"market": market, "since": since})).mappings())
