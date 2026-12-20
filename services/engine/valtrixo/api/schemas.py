"""Typed API contracts. Decimal values are serialised as strings to preserve exchange precision."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

DecimalStr = Annotated[Decimal, PlainSerializer(lambda d: format(d, "f"), return_type=str, when_used="json")]


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    version: str
    time: datetime


class AssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    symbol: str
    base_asset: str
    quote_asset: str
    in_universe: bool
    universe_rank: int | None
    exclusion_reason: str | None
    listed_at: datetime | None
    tick_size: DecimalStr | None
    step_size: DecimalStr | None
    min_notional: DecimalStr | None


class TimeframeHealthOut(BaseModel):
    status: Literal["ok", "stale", "missing"]
    last_closed_open_time: int | None = Field(description="UTC milliseconds")
    forming_partial: bool


class TickerOut(BaseModel):
    symbol: str
    universe_rank: int | None
    last_price: DecimalStr | None
    price_change_pct_24h: DecimalStr | None
    high_24h: DecimalStr | None
    low_24h: DecimalStr | None
    volume_24h: DecimalStr | None
    quote_volume_24h: DecimalStr | None
    bid_price: DecimalStr | None
    ask_price: DecimalStr | None
    spread_bps: DecimalStr | None
    data_status: Literal["ok", "stale", "incomplete", "unavailable"]
    timeframe_health: dict[str, TimeframeHealthOut]
    captured_at: datetime


class TickerListOut(BaseModel):
    scanner_run_id: int | None
    captured_at: datetime | None
    age_seconds: float | None
    is_stale: bool = Field(description="True when the newest completed scan is older than 3 minutes")
    tickers: list[TickerOut]


class CandleOut(BaseModel):
    open_time: int = Field(description="UTC milliseconds")
    close_time: int
    open: DecimalStr
    high: DecimalStr
    low: DecimalStr
    close: DecimalStr
    volume: DecimalStr
    quote_volume: DecimalStr
    trades: int
    source: Literal["rest", "ws", "aggregated"]


class FormingCandleOut(BaseModel):
    open_time: int
    open: DecimalStr
    high: DecimalStr
    low: DecimalStr
    close: DecimalStr
    volume: DecimalStr
    trades: int
    is_partial: bool = Field(description="True when earlier minutes of this bucket were not observed")
    updated_at: datetime


class CandlesOut(BaseModel):
    symbol: str
    timeframe: str
    candles: list[CandleOut] = Field(description="Closed candles only, oldest first")
    forming: FormingCandleOut | None
    data_status: Literal["ok", "stale", "missing"]


class ScannerRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    started_at: datetime
    finished_at: datetime | None
    status: str
    assets_scanned: int
    assets_ok: int
    assets_degraded: int
    error: str | None


class ScannerStatusOut(BaseModel):
    desired_state: Literal["running", "stopped"]
    observed_state: Literal["starting", "running", "degraded", "stopped", "error"]
    worker_alive: bool = Field(description="Heartbeat received within 3 heartbeat intervals")
    worker_id: str | None
    heartbeat_at: datetime | None
    heartbeat_age_seconds: float | None
    started_at: datetime | None
    last_error: str | None
    universe_size: int
    details: dict[str, Any]
    last_run: ScannerRunOut | None


class WsTicketOut(BaseModel):
    ticket: str
    expires_at: int = Field(description="UTC seconds")
