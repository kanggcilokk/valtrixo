"""REST endpoints (Phase 1: health, market data, scanner, WebSocket tickets)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import text

from valtrixo import __version__
from valtrixo.api.deps import AdminRole, ReadRole, SessionDep, SettingsDep
from valtrixo.api.schemas import (
    AssetOut,
    CandleOut,
    CandlesOut,
    FormingCandleOut,
    HealthOut,
    ScannerRunOut,
    ScannerStatusOut,
    SystemConfigOut,
    TickerListOut,
    TickerOut,
    TimeframeHealthOut,
    WsTicketOut,
)
from valtrixo.api.security import issue_ws_ticket
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe, datetime_to_ms, now_ms
from valtrixo.db import repositories as repo
from valtrixo.scanner.health import timeframe_status

router = APIRouter(prefix="/api")

SYMBOL_PATTERN = r"^[A-Z0-9]{2,30}$"


def _now() -> datetime:
    return datetime.now(tz=UTC)


@router.get("/health", response_model=HealthOut, tags=["system"])
async def health(session: SessionDep) -> HealthOut:
    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return HealthOut(status="ok" if db_ok else "degraded", database=db_ok, version=__version__, time=_now())


@router.get("/system/config", response_model=SystemConfigOut, tags=["system"])
async def system_config(settings: SettingsDep, _: ReadRole) -> SystemConfigOut:
    """Non-secret settings the dashboard needs to render correctly."""
    return SystemConfigOut(
        timeframes=[tf.value for tf in settings.timeframes],
        quote_asset=settings.universe_quote_asset,
        universe_size=settings.universe_size,
        scanner_interval_minutes=settings.scanner_interval_minutes,
        scan_stale_after_seconds=settings.scan_stale_after_seconds,
        version=__version__,
    )


# ------------------------------------------------------------------------------------------ market
@router.get("/market/assets", response_model=list[AssetOut], tags=["market"])
async def market_assets(
    session: SessionDep, _: ReadRole, universe_only: Annotated[bool, Query()] = True
) -> list[AssetOut]:
    rows = await repo.list_assets(session, universe_only=universe_only)
    return [AssetOut.model_validate(r) for r in rows]


@router.get("/market/ticker", response_model=TickerListOut, tags=["market"])
async def market_ticker(
    session: SessionDep,
    settings: SettingsDep,
    _: ReadRole,
    symbol: Annotated[str | None, Query(pattern=SYMBOL_PATTERN)] = None,
) -> TickerListOut:
    """Latest scanner snapshot per universe asset (price, 24h stats, spread, data freshness)."""
    run = await repo.latest_completed_run(session)
    if run is None:
        return TickerListOut(
            scanner_run_id=None, captured_at=None, age_seconds=None, is_stale=True, tickers=[]
        )
    snaps = await repo.snapshots_for_run(session, run.id)
    tickers = [
        TickerOut(
            symbol=sym,
            universe_rank=s.universe_rank,
            last_price=s.last_price,
            price_change_pct_24h=s.price_change_pct_24h,
            high_24h=s.high_24h,
            low_24h=s.low_24h,
            volume_24h=s.volume_24h,
            quote_volume_24h=s.quote_volume_24h,
            bid_price=s.bid_price,
            ask_price=s.ask_price,
            spread_bps=s.spread_bps,
            data_status=s.data_status,
            timeframe_health={k: TimeframeHealthOut(**v) for k, v in s.timeframe_health.items()},
            captured_at=s.captured_at,
        )
        for s, sym in snaps
        if symbol is None or sym == symbol
    ]
    if symbol is not None and not tickers:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{symbol} is not in the latest scan")
    age = (_now() - run.started_at).total_seconds()
    return TickerListOut(
        scanner_run_id=run.id,
        captured_at=run.started_at,
        age_seconds=age,
        is_stale=age > settings.scan_stale_after_seconds,
        tickers=tickers,
    )


@router.get("/market/candles", response_model=CandlesOut, tags=["market"])
async def market_candles(
    session: SessionDep,
    settings: SettingsDep,
    _: ReadRole,
    symbol: Annotated[str, Query(pattern=SYMBOL_PATTERN)],
    timeframe: Timeframe,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    end_time: Annotated[int | None, Query(ge=0, description="UTC ms; newest open time to include")] = None,
) -> CandlesOut:
    if timeframe not in settings.timeframes:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"timeframe {timeframe.value} is not enabled")
    ids = await repo.asset_ids(session)
    if symbol not in ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown symbol {symbol}")
    candles = await repo.get_closed_candles(session, symbol, timeframe, limit=limit, end_ms=end_time)
    forming_row = await repo.get_forming(session, symbol, timeframe) if end_time is None else None
    last = candles[-1].open_time if candles else None
    st = timeframe_status(
        last, timeframe, now_ms(), settings.stale_factor, int(settings.stale_grace_seconds * 1000)
    )
    forming = None
    if forming_row is not None and (last is None or datetime_to_ms(forming_row.open_time) > last):
        forming = FormingCandleOut(
            open_time=datetime_to_ms(forming_row.open_time),
            open=forming_row.open,
            high=forming_row.high,
            low=forming_row.low,
            close=forming_row.close,
            volume=forming_row.volume,
            trades=forming_row.trades,
            is_partial=forming_row.is_partial,
            updated_at=forming_row.updated_at,
        )
    return CandlesOut(
        symbol=symbol,
        timeframe=timeframe.value,
        candles=[
            CandleOut(
                open_time=c.open_time,
                close_time=c.close_time,
                open=c.open,
                high=c.high,
                low=c.low,
                close=c.close,
                volume=c.volume,
                quote_volume=c.quote_volume,
                trades=c.trades,
                source=c.source.value,
            )
            for c in candles
        ],
        forming=forming,
        data_status=st.value,
    )


# ----------------------------------------------------------------------------------------- scanner
async def build_scanner_status(session: Any, settings: Settings) -> ScannerStatusOut:
    state = await repo.get_scanner_state(session)
    runs = await repo.recent_runs(session, limit=1)
    universe = len(await repo.list_assets(session, universe_only=True))
    age = (_now() - state.heartbeat_at).total_seconds() if state.heartbeat_at else None
    alive = (
        age is not None
        and age <= 3 * settings.scanner_heartbeat_seconds + settings.scanner_control_poll_seconds
    )
    observed = state.observed_state
    last_error = state.last_error
    if not alive:
        # The stored observed state is only trustworthy while the worker is heartbeating.
        if observed != "stopped":
            observed = "error"
        if state.desired_state == "running":
            last_error = last_error or "no worker heartbeat: is the worker process running?"
    return ScannerStatusOut(
        desired_state=state.desired_state,
        observed_state=observed,
        worker_alive=alive,
        worker_id=state.worker_id,
        heartbeat_at=state.heartbeat_at,
        heartbeat_age_seconds=age,
        started_at=state.started_at,
        last_error=last_error,
        universe_size=universe,
        details=state.details,
        last_run=ScannerRunOut.model_validate(runs[0]) if runs else None,
    )


@router.get("/scanner/status", response_model=ScannerStatusOut, tags=["scanner"])
async def scanner_status(session: SessionDep, settings: SettingsDep, _: ReadRole) -> ScannerStatusOut:
    return await build_scanner_status(session, settings)


@router.get("/scanner/runs", response_model=list[ScannerRunOut], tags=["scanner"])
async def scanner_runs(
    session: SessionDep, _: ReadRole, limit: Annotated[int, Query(ge=1, le=200)] = 20
) -> list[ScannerRunOut]:
    return [ScannerRunOut.model_validate(r) for r in await repo.recent_runs(session, limit=limit)]


@router.post("/scanner/start", response_model=ScannerStatusOut, tags=["scanner"])
async def scanner_start(session: SessionDep, settings: SettingsDep, _: AdminRole) -> ScannerStatusOut:
    """Ask the worker to run the scanner. The worker applies it within SCANNER_CONTROL_POLL_SECONDS."""
    async with session.begin():
        await repo.set_desired_state(session, "running", "api:admin", _now())
    return await build_scanner_status(session, settings)


@router.post("/scanner/stop", response_model=ScannerStatusOut, tags=["scanner"])
async def scanner_stop(session: SessionDep, settings: SettingsDep, _: AdminRole) -> ScannerStatusOut:
    async with session.begin():
        await repo.set_desired_state(session, "stopped", "api:admin", _now())
    return await build_scanner_status(session, settings)


# -------------------------------------------------------------------------------------------- auth
@router.post("/auth/ws-ticket", response_model=WsTicketOut, tags=["auth"])
async def ws_ticket(settings: SettingsDep, role: ReadRole) -> WsTicketOut:
    if not settings.api_ws_ticket_secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "API_WS_TICKET_SECRET is not configured")
    ticket, exp = issue_ws_ticket(settings, role)
    return WsTicketOut(ticket=ticket, expires_at=exp)
