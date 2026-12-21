"""USDT-M futures market data: the futures universe with funding, basis and open interest, data health,
candles and metric history. Read-only; everything comes from what the worker's futures data service stored."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep
from valtrixo.api.schemas import DecimalStr
from valtrixo.core.timeframes import MINUTE_MS, Timeframe, ms_to_datetime
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import FuturesMetric, FuturesSymbol
from valtrixo.market.futures_data import FUT_TFS
from valtrixo.scanner.health import TimeframeStatus, timeframe_status

router = APIRouter(prefix="/api/futures", tags=["futures"])
GRACE_MS = 3 * MINUTE_MS
Symbol = Annotated[str, Query(pattern=r"^[A-Z0-9]{2,30}$")]


class ContractOut(BaseModel):
    symbol: str
    rank: int | None
    last_price: DecimalStr | None
    price_change_pct: DecimalStr | None
    quote_volume_24h: DecimalStr | None
    spread_bps: DecimalStr | None
    mark_price: DecimalStr | None
    index_price: DecimalStr | None
    basis_bps: DecimalStr | None
    funding_rate: DecimalStr | None
    next_funding_at: datetime | None
    open_interest: DecimalStr | None
    open_interest_usdt: DecimalStr | None
    metrics_at: datetime | None
    candles: dict[str, str]  # timeframe -> ok / stale / missing
    last_15m_at: datetime | None


class FuturesStatusOut(BaseModel):
    enabled: bool
    universe_size: int
    universe_updated_at: datetime | None
    metrics_at: datetime | None
    fresh: int  # contracts with every timeframe up to date
    stale: list[str]
    last_error: str | None
    last_error_at: datetime | None
    paused_until: datetime | None
    pending_fetches: int


class UniverseOut(BaseModel):
    status: FuturesStatusOut
    contracts: list[ContractOut]


class FuturesCandleOut(BaseModel):
    open_time: int
    open: DecimalStr
    high: DecimalStr
    low: DecimalStr
    close: DecimalStr
    volume: DecimalStr
    quote_volume: DecimalStr


class MetricOut(BaseModel):
    captured_at: datetime
    mark_price: DecimalStr
    index_price: DecimalStr | None
    basis_bps: DecimalStr | None
    funding_rate: DecimalStr | None
    open_interest: DecimalStr | None
    open_interest_usdt: DecimalStr | None


def _ms_dt(v: Any) -> datetime | None:
    return ms_to_datetime(int(v)) if isinstance(v, int | float) and v > 0 else None


@router.get("/universe", response_model=UniverseOut)
async def universe(session: SessionDep, settings: SettingsDep, _: ReadRole) -> UniverseOut:
    """The futures universe, ranked by 24h quote volume, with the latest metrics and the freshness of each
    timeframe, plus the data service's own status."""
    now = int(datetime.now(UTC).timestamp() * 1000)
    rows = await frepo.universe(session)
    symbols = [r.symbol for r in rows]
    metrics = await frepo.latest_metrics(session, symbols)
    latest = {tf: await frepo.latest_open_times(session, symbols, tf) for tf in FUT_TFS}
    contracts: list[ContractOut] = []
    stale: list[str] = []
    for r in rows:
        m = metrics.get(r.symbol)
        states = {
            tf.value: str(timeframe_status(latest[tf].get(r.symbol), tf, now, 2.0, GRACE_MS))
            for tf in FUT_TFS
        }
        if any(v != TimeframeStatus.OK for v in states.values()):
            stale.append(r.symbol)
        last15 = latest[Timeframe.M15].get(r.symbol)
        contracts.append(
            ContractOut(
                symbol=r.symbol,
                rank=r.universe_rank,
                last_price=r.last_price,
                price_change_pct=r.price_change_pct,
                quote_volume_24h=r.quote_volume_24h,
                spread_bps=r.spread_bps,
                mark_price=m.mark_price if m else None,
                index_price=m.index_price if m else None,
                basis_bps=m.basis_bps if m else None,
                funding_rate=m.funding_rate if m else None,
                next_funding_at=m.next_funding_at if m else None,
                open_interest=m.open_interest if m else None,
                open_interest_usdt=m.open_interest_usdt if m else None,
                metrics_at=m.captured_at if m else None,
                candles=states,
                last_15m_at=ms_to_datetime(last15) if last15 is not None else None,
            )
        )
    worker: dict[str, Any] = (await repo.get_scanner_state(session)).details.get("futures") or {}
    newest_metrics = (await session.execute(select(func.max(FuturesMetric.captured_at)))).scalar_one()
    refreshed = (await session.execute(select(func.max(FuturesSymbol.universe_updated_at)))).scalar_one()
    return UniverseOut(
        status=FuturesStatusOut(
            enabled=bool(worker.get("enabled", settings.futures_enabled)),
            universe_size=len(rows),
            universe_updated_at=refreshed,
            metrics_at=newest_metrics,
            fresh=len(rows) - len(stale),
            stale=stale,
            last_error=worker.get("last_error"),
            last_error_at=_ms_dt(worker.get("last_error_at")),
            paused_until=_ms_dt(worker.get("paused_until")),
            pending_fetches=int(worker.get("pending_fetches") or 0),
        ),
        contracts=contracts,
    )


@router.get("/candles", response_model=list[FuturesCandleOut])
async def candles(
    session: SessionDep,
    _: ReadRole,
    symbol: Symbol,
    timeframe: Annotated[str, Query(pattern=r"^(15m|1h|4h|1d)$")] = "1h",
    limit: Annotated[int, Query(ge=1, le=1000)] = 300,
) -> list[FuturesCandleOut]:
    rows = await frepo.closed_candles(session, symbol, Timeframe(timeframe), limit=limit)
    return [
        FuturesCandleOut(
            open_time=c.open_time,
            open=c.open,
            high=c.high,
            low=c.low,
            close=c.close,
            volume=c.volume,
            quote_volume=c.quote_volume,
        )
        for c in rows
    ]


@router.get("/metrics", response_model=list[MetricOut])
async def metrics(
    session: SessionDep,
    _: ReadRole,
    symbol: Symbol,
    hours: Annotated[int, Query(ge=1, le=720)] = 24,
) -> list[MetricOut]:
    if await session.get(FuturesSymbol, symbol) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"kontrak {symbol} tidak dikenal")
    since = datetime.now(UTC) - timedelta(hours=hours)
    return [
        MetricOut(
            captured_at=m.captured_at,
            mark_price=m.mark_price,
            index_price=m.index_price,
            basis_bps=m.basis_bps,
            funding_rate=m.funding_rate,
            open_interest=m.open_interest,
            open_interest_usdt=m.open_interest_usdt,
        )
        for m in await frepo.metrics_history(session, symbol, since)
    ]
