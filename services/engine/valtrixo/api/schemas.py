"""Typed API contracts. Decimal values are serialised as strings to preserve exchange precision."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer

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


class SystemConfigOut(BaseModel):
    timeframes: list[str]
    quote_asset: str
    universe_size: int
    scanner_interval_minutes: int
    scan_stale_after_seconds: float
    version: str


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
    is_stale: bool = Field(
        description="True when the newest scan is older than two scan intervals plus a minute"
    )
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


# ------------------------------------------------------------------------------- risk and journal
Pct = Annotated[Decimal, Field(gt=0, le=100)]
PositiveDecimal = Annotated[Decimal, Field(gt=0)]


class RiskSettingsIn(BaseModel):
    """Every limit is user-set; the server stores exactly what is sent and never adjusts it."""

    model_config = ConfigDict(extra="forbid")

    trading_capital: Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=2)]
    risk_per_trade_pct: Pct
    max_open_positions: Annotated[int, Field(ge=1, le=100)]
    daily_loss_limit_pct: Pct
    min_risk_reward: Annotated[Decimal, Field(gt=0, le=100)]
    max_portfolio_exposure_pct: Pct
    consecutive_loss_warning: Annotated[int, Field(ge=1, le=100)]
    fee_rate_pct: Annotated[Decimal, Field(ge=0, le=10, decimal_places=4)]
    slippage_bps: Annotated[Decimal, Field(ge=0, le=10_000, decimal_places=3)]
    # futures; omitted = keep the stored value
    futures_fee_rate_pct: Annotated[Decimal | None, Field(ge=0, le=10, decimal_places=4)] = None
    futures_maker_fee_pct: Annotated[Decimal | None, Field(ge=0, le=10, decimal_places=4)] = None
    max_leverage: Annotated[int | None, Field(ge=1, le=125)] = None
    maintenance_margin_pct: Annotated[Decimal | None, Field(ge=0, lt=50, decimal_places=3)] = None


class RiskSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    profile: str
    trading_capital: DecimalStr
    risk_per_trade_pct: DecimalStr
    max_open_positions: int
    daily_loss_limit_pct: DecimalStr
    min_risk_reward: DecimalStr
    max_portfolio_exposure_pct: DecimalStr
    consecutive_loss_warning: int
    fee_rate_pct: DecimalStr
    slippage_bps: DecimalStr
    futures_fee_rate_pct: DecimalStr
    futures_maker_fee_pct: DecimalStr
    max_leverage: int
    maintenance_margin_pct: DecimalStr
    updated_at: datetime


class RiskAlert(BaseModel):
    level: Literal["info", "warning", "danger"]
    message: str


class RiskStatusOut(BaseModel):
    settings: RiskSettingsOut
    open_positions: int
    open_exposure: DecimalStr
    exposure_pct: DecimalStr | None
    realized_pnl_today: DecimalStr
    daily_loss_used_pct: DecimalStr | None
    consecutive_losses: int
    open_without_stop: int
    alerts: list[RiskAlert]


class RiskCalculationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9]{2,30}$")]
    entry_price: PositiveDecimal
    stop_loss: PositiveDecimal
    take_profits: Annotated[list[PositiveDecimal], Field(max_length=3)] = []
    spread_bps: Annotated[Decimal | None, Field(ge=0, le=10_000)] = Field(
        default=None, description="Defaults to the spread in the latest scan for this symbol"
    )
    market: Literal["spot", "futures"] = "spot"
    side: Literal["long", "short"] = "long"


class TargetOut(BaseModel):
    price: DecimalStr
    reward_per_unit: DecimalStr
    risk_reward: DecimalStr
    profit: DecimalStr


class RiskInputsOut(BaseModel):
    capital: DecimalStr
    risk_per_trade_pct: DecimalStr
    fee_rate_pct: DecimalStr
    slippage_bps: DecimalStr
    spread_bps: DecimalStr | None
    step_size: DecimalStr | None
    min_qty: DecimalStr | None
    min_notional: DecimalStr | None
    tick_size: DecimalStr | None
    open_positions: int
    open_exposure: DecimalStr
    realized_pnl_today: DecimalStr
    consecutive_losses: int


class RiskCalculationOut(BaseModel):
    symbol: str
    status: Literal["ok", "blocked"]
    quantity: DecimalStr
    notional: DecimalStr
    risk_budget: DecimalStr
    risk_amount: DecimalStr
    risk_pct_of_capital: DecimalStr
    price_risk_per_unit: DecimalStr
    loss_per_unit: DecimalStr
    estimated_costs_if_stopped: DecimalStr
    exposure_after_pct: DecimalStr
    primary_risk_reward: DecimalStr | None
    targets: list[TargetOut]
    caps_applied: list[str]
    reasons: list[str]
    warnings: list[str]
    inputs: RiskInputsOut
    market: Literal["spot", "futures"] = "spot"
    side: Literal["long", "short"] = "long"
    futures: dict[str, Any] | None = None  # leverage, margin, liquidation price and their limits


class JournalEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9]{2,30}$")]
    is_paper: bool = False
    signal_id: Annotated[int | None, Field(ge=1)] = None  # the Valtrixo signal this trade followed, if any
    market: Literal["spot", "futures"] = "spot"
    side: Literal["long", "short"] = "long"
    leverage: Annotated[int | None, Field(ge=1, le=125)] = None
    funding: Decimal = Decimal(0)  # paid (+) or received (-), futures
    entry_time: AwareDatetime
    entry_price: PositiveDecimal
    quantity: PositiveDecimal
    stop_loss: PositiveDecimal | None = None
    take_profit: PositiveDecimal | None = None
    exit_time: AwareDatetime | None = None
    exit_price: PositiveDecimal | None = None
    fees: Annotated[Decimal, Field(ge=0)] = Decimal(0)
    setup: Annotated[str | None, Field(max_length=80)] = None
    notes: Annotated[str | None, Field(max_length=4000)] = None
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=30)]], Field(max_length=10)] = []
    # the PAPER trade of a trading mode that this real trade follows, if any
    mode_trade_id: Annotated[int | None, Field(ge=1)] = None


class JournalEntryPatch(BaseModel):
    """Partial update. Send ``exit_time`` and ``exit_price`` together to close a trade; send both as null
    to reopen it."""

    model_config = ConfigDict(extra="forbid")

    is_paper: bool | None = None
    market: Literal["spot", "futures"] | None = None
    side: Literal["long", "short"] | None = None
    leverage: Annotated[int | None, Field(ge=1, le=125)] = None
    funding: Decimal | None = None
    entry_time: AwareDatetime | None = None
    entry_price: PositiveDecimal | None = None
    quantity: PositiveDecimal | None = None
    stop_loss: PositiveDecimal | None = None
    take_profit: PositiveDecimal | None = None
    exit_time: AwareDatetime | None = None
    exit_price: PositiveDecimal | None = None
    fees: Annotated[Decimal | None, Field(ge=0)] = None
    setup: Annotated[str | None, Field(max_length=80)] = None
    notes: Annotated[str | None, Field(max_length=4000)] = None
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=30)]] | None, Field(max_length=10)] = (
        None
    )


class JournalEntryOut(BaseModel):
    id: int
    symbol: str
    status: Literal["open", "closed"]
    is_paper: bool
    signal_id: int | None = None
    mode_trade_id: int | None = None
    follows: str | None = None  # the mode of that signal, e.g. "futures_hours_long"
    market: Literal["spot", "futures"] = "spot"
    side: Literal["long", "short"] = "long"
    leverage: int | None = None
    margin: DecimalStr | None = None
    funding: DecimalStr = Decimal(0)
    entry_time: datetime
    entry_price: DecimalStr
    quantity: DecimalStr
    notional: DecimalStr
    stop_loss: DecimalStr | None
    take_profit: DecimalStr | None
    exit_time: datetime | None
    exit_price: DecimalStr | None
    fees: DecimalStr
    realized_pnl: DecimalStr | None
    initial_risk: DecimalStr | None
    r_multiple: DecimalStr | None
    holding_hours: DecimalStr | None
    setup: str | None
    notes: str | None
    tags: list[str]
    created_at: datetime
    updated_at: datetime


class JournalStatsOut(BaseModel):
    closed_trades: int
    wins: int
    losses: int
    breakeven: int
    win_rate_pct: DecimalStr | None
    gross_profit: DecimalStr
    gross_loss: DecimalStr
    net_pnl: DecimalStr
    profit_factor: DecimalStr | None
    average_win: DecimalStr | None
    average_loss: DecimalStr | None
    expectancy: DecimalStr | None
    average_r: DecimalStr | None
    average_holding_hours: DecimalStr | None
    current_loss_streak: int
    longest_loss_streak: int


class JournalListOut(BaseModel):
    entries: list[JournalEntryOut]
    stats: JournalStatsOut
