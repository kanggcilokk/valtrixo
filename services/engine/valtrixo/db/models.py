"""SQLAlchemy ORM models. The schema is owned by Alembic migrations in ``valtrixo/db/migrations``.

Conventions: every timestamp is ``timestamptz`` stored in UTC; market values use unconstrained
``numeric`` (exact decimal, no float rounding); append-only tables are protected by triggers created in
the migration.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

TIMEFRAMES_SQL = "('1m','5m','15m','30m','1h','4h','1d','1w')"
SIGNAL_STATES_SQL = (
    "('WAIT','CANDIDATE','PENDING_ENTRY','ACTIVE','TRIGGERED','TP1','TP2','TP3','COMPLETED','STOPPED',"
    "'EXPIRED','INVALIDATED')"
)
TERMINAL_SIGNAL_STATES_SQL = "('COMPLETED','STOPPED','EXPIRED','INVALIDATED')"
DECISIONS_SQL = (
    "('BUY','WAIT','HOLD','PARTIAL_SELL','FULL_SELL','LONG','SHORT','HOLD_LONG','HOLD_SHORT','CLOSE_LONG',"
    "'CLOSE_SHORT')"
)
DECISION_KINDS_SQL = "('pair','holding','position')"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _ts(**kw: Any) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), **kw)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# ------------------------------------------------------------------------------------- market data
class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    base_asset: Mapped[str] = mapped_column(String(20), nullable=False)
    quote_asset: Mapped[str] = mapped_column(String(20), nullable=False)
    exchange_status: Mapped[str] = mapped_column(String(20), nullable=False)
    is_spot_trading_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    tick_size: Mapped[Decimal | None] = mapped_column(Numeric)
    step_size: Mapped[Decimal | None] = mapped_column(Numeric)
    min_qty: Mapped[Decimal | None] = mapped_column(Numeric)
    min_notional: Mapped[Decimal | None] = mapped_column(Numeric)
    base_asset_precision: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    quote_asset_precision: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    listed_at: Mapped[datetime | None] = _ts()  # open time of the first daily kline
    in_universe: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    universe_rank: Mapped[int | None] = mapped_column(SmallInteger)
    exclusion_reason: Mapped[str | None] = mapped_column(String(40))
    first_seen_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (Index("ix_assets_in_universe_rank", "in_universe", "universe_rank"),)


class MarketCandle(Base):
    """Closed candles only. Forming candles live in ``market_candles_forming``."""

    __tablename__ = "market_candles"

    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(3), nullable=False)
    open_time: Mapped[datetime] = _ts(nullable=False)
    close_time: Mapped[datetime] = _ts(nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    quote_volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    taker_buy_base: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    taker_buy_quote: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    ingested_at: Mapped[datetime] = _created()

    __table_args__ = (
        PrimaryKeyConstraint("asset_id", "timeframe", "open_time"),
        CheckConstraint(f"timeframe IN {TIMEFRAMES_SQL}", name="timeframe"),
        CheckConstraint("source IN ('rest','ws','aggregated')", name="source"),
        CheckConstraint("low <= high AND low > 0", name="ohlc"),
        Index("ix_market_candles_open_time_brin", "open_time", postgresql_using="brin"),
    )


class MarketCandleForming(Base):
    """Latest forming (not yet closed) candle per asset and timeframe. Never used for confirmed signals."""

    __tablename__ = "market_candles_forming"

    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(3), nullable=False)
    open_time: Mapped[datetime] = _ts(nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    quote_volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    is_partial: Mapped[bool] = mapped_column(Boolean, nullable=False)  # earlier constituents missing
    updated_at: Mapped[datetime] = _ts(nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("asset_id", "timeframe"),
        CheckConstraint(f"timeframe IN {TIMEFRAMES_SQL}", name="timeframe"),
    )


class ScannerRun(Base):
    __tablename__ = "scanner_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = _ts(nullable=False)
    finished_at: Mapped[datetime | None] = _ts()
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    worker_id: Mapped[str] = mapped_column(String(64), nullable=False)
    universe: Mapped[list[str]] = mapped_column(JSONB, nullable=False)  # survivorship-bias record
    assets_scanned: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    assets_ok: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    assets_degraded: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint("status IN ('running','completed','partial','failed')", name="status"),
        Index("ix_scanner_runs_started_at", "started_at"),
    )


class MarketSnapshot(Base):
    __tablename__ = "market_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    scanner_run_id: Mapped[int] = mapped_column(
        ForeignKey("scanner_runs.id", ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    captured_at: Mapped[datetime] = _ts(nullable=False)
    last_price: Mapped[Decimal | None] = mapped_column(Numeric)
    price_change_pct_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    high_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    low_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    volume_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    quote_volume_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    bid_price: Mapped[Decimal | None] = mapped_column(Numeric)
    ask_price: Mapped[Decimal | None] = mapped_column(Numeric)
    spread_bps: Mapped[Decimal | None] = mapped_column(Numeric)
    universe_rank: Mapped[int | None] = mapped_column(SmallInteger)
    data_status: Mapped[str] = mapped_column(String(12), nullable=False)
    timeframe_health: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        CheckConstraint("data_status IN ('ok','stale','incomplete','unavailable')", name="data_status"),
        Index("ix_market_snapshots_asset_captured", "asset_id", text("captured_at DESC")),
        Index("ix_market_snapshots_run", "scanner_run_id"),
    )


class ScannerState(Base):
    """Single row (id = 1): desired state written by the API, observed state written by the worker."""

    __tablename__ = "scanner_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    desired_state: Mapped[str] = mapped_column(String(10), nullable=False)
    desired_updated_at: Mapped[datetime] = _ts(nullable=False)
    desired_updated_by: Mapped[str | None] = mapped_column(String(64))
    observed_state: Mapped[str] = mapped_column(String(12), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = _ts()
    started_at: Mapped[datetime | None] = _ts()
    last_error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("desired_state IN ('running','stopped')", name="desired"),
        CheckConstraint(
            "observed_state IN ('starting','running','degraded','stopped','error')", name="observed"
        ),
    )


# --------------------------------------------------------------------- analysis (Phase 2 onwards)
class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    parameters: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("name", "version", name="uq_strategies_name_version"),)


class IndicatorValue(Base):
    __tablename__ = "indicator_values"

    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(3), nullable=False)
    open_time: Mapped[datetime] = _ts(nullable=False)
    indicator_set: Mapped[str] = mapped_column(String(40), nullable=False)  # e.g. "core-v1"
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    computed_at: Mapped[datetime] = _created()

    __table_args__ = (
        PrimaryKeyConstraint("asset_id", "timeframe", "open_time", "indicator_set"),
        CheckConstraint(f"timeframe IN {TIMEFRAMES_SQL}", name="timeframe"),
    )


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="RESTRICT"), nullable=False)
    scanner_run_id: Mapped[int | None] = mapped_column(ForeignKey("scanner_runs.id", ondelete="SET NULL"))
    setup_key: Mapped[str] = mapped_column(String(120), nullable=False)  # dedupe key for one setup
    direction: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY opens a long, SELL a short
    market: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'spot'"))
    side: Mapped[str] = mapped_column(String(5), nullable=False, server_default=text("'long'"))
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # "strategy": a strategy switched on by the owner; "engine": chosen by the decision engine (step 4)
    source: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'strategy'"))
    engine_version: Mapped[str | None] = mapped_column(String(20))
    entry_until: Mapped[datetime | None] = _ts()  # engine: no entry after this
    forecast: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # shown and scored
    risks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    current_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    entry_low: Mapped[Decimal | None] = mapped_column(Numeric)
    entry_high: Mapped[Decimal | None] = mapped_column(Numeric)
    stop_loss: Mapped[Decimal | None] = mapped_column(Numeric)
    tp1: Mapped[Decimal | None] = mapped_column(Numeric)
    tp2: Mapped[Decimal | None] = mapped_column(Numeric)
    tp3: Mapped[Decimal | None] = mapped_column(Numeric)
    risk_reward: Mapped[Decimal | None] = mapped_column(Numeric(8, 3))
    timeframe_confirmation: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    indicator_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    invalidation: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    data_as_of: Mapped[datetime] = _ts(nullable=False)  # close time of the newest candle used
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime] = _ts(nullable=False)
    # Phase 4: every live signal is followed like a paper trade, with the backtester's fill and exit rules.
    exit_plan: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    position: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # serialised backtest.positions.Position
    sizing: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    paper_journal_id: Mapped[int | None] = mapped_column(
        ForeignKey("trading_journal.id", ondelete="SET NULL")
    )
    ai_prediction_id: Mapped[int | None] = mapped_column(ForeignKey("ai_predictions.id", ondelete="SET NULL"))
    result_r: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    result_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    closed_at: Mapped[datetime | None] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("direction IN ('BUY','SELL','WAIT')", name="direction"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short')", name="side"),
        CheckConstraint(f"state IN {SIGNAL_STATES_SQL}", name="state"),
        CheckConstraint("source IN ('strategy','engine')", name="source"),
        CheckConstraint("score >= 0 AND score <= 100", name="score"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        Index(
            "uq_signals_open_setup",
            "asset_id",
            "strategy_id",
            "setup_key",
            unique=True,
            postgresql_where=text(f"state NOT IN {TERMINAL_SIGNAL_STATES_SQL}"),
        ),
        Index("ix_signals_state_created", "state", text("created_at DESC")),
        Index("ix_signals_asset_created", "asset_id", text("created_at DESC")),
    )


class SignalEvent(Base):
    """Append-only state-transition log (UPDATE/DELETE blocked by trigger)."""

    __tablename__ = "signal_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id", ondelete="RESTRICT"), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(16))
    to_state: Mapped[str] = mapped_column(String(16), nullable=False)
    occurred_at: Mapped[datetime] = _ts(nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # full signal at transition
    recorded_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint(f"to_state IN {SIGNAL_STATES_SQL}", name="to_state"),
        Index("ix_signal_events_signal_occurred", "signal_id", "occurred_at"),
    )


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    mode: Mapped[str] = mapped_column(String(20), nullable=False)  # historical / walk_forward / out_of_sample
    symbols: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    timeframe: Mapped[str] = mapped_column(String(3), nullable=False)
    period_start: Mapped[datetime] = _ts(nullable=False)
    period_end: Mapped[datetime] = _ts(nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    cost_model: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # fees, slippage, spread
    data_fingerprint: Mapped[str | None] = mapped_column(String(64))  # hash of the candles used
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    equity_curve: Mapped[list[Any] | None] = mapped_column(JSONB)
    # Mode-specific output: grid rows, walk-forward folds, chosen exit plan, notes, data quality.
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    progress: Mapped[str | None] = mapped_column(String(200))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    started_at: Mapped[datetime | None] = _ts()
    finished_at: Mapped[datetime | None] = _ts()

    __table_args__ = (
        CheckConstraint("status IN ('queued','running','completed','failed')", name="status"),
        Index("ix_backtest_runs_status_created", "status", "created_at"),
        CheckConstraint("period_end > period_start", name="period"),
        Index("ix_backtest_runs_strategy_created", "strategy_id", text("created_at DESC")),
    )


class BacktestTrade(Base):
    __tablename__ = "backtest_trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    backtest_run_id: Mapped[int] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), nullable=False
    )
    # Backtests can include symbols that are not (or no longer) in the scanner universe, so the symbol is
    # stored directly and the asset link is optional.
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    entry_time: Mapped[datetime] = _ts(nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    exit_time: Mapped[datetime | None] = _ts()
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric)
    quantity: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    fees: Mapped[Decimal] = mapped_column(Numeric, nullable=False, server_default=text("0"))
    slippage_cost: Mapped[Decimal] = mapped_column(Numeric, nullable=False, server_default=text("0"))
    pnl: Mapped[Decimal | None] = mapped_column(Numeric)
    r_multiple: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    exit_reason: Mapped[str | None] = mapped_column(String(20))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint("side IN ('LONG','SHORT')", name="side"),  # SHORT only in futures backtests
        CheckConstraint("quantity > 0", name="quantity"),
        Index("ix_backtest_trades_run_entry", "backtest_run_id", "entry_time"),
    )


class TradingJournal(Base):
    __tablename__ = "trading_journal"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="SET NULL"))
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id", ondelete="SET NULL"))
    # the PAPER trade of a trading mode that this real trade follows; set by the owner only
    mode_trade_id: Mapped[int | None] = mapped_column(ForeignKey("mode_trades.id", ondelete="RESTRICT"))
    is_paper: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    market: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'spot'"))
    side: Mapped[str] = mapped_column(String(5), nullable=False, server_default=text("'long'"))
    leverage: Mapped[int | None] = mapped_column(SmallInteger)  # futures only
    funding: Mapped[Decimal] = mapped_column(Numeric, nullable=False, server_default=text("0"))  # paid (+)
    entry_time: Mapped[datetime] = _ts(nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    stop_loss: Mapped[Decimal | None] = mapped_column(Numeric)
    take_profit: Mapped[Decimal | None] = mapped_column(Numeric)
    exit_time: Mapped[datetime | None] = _ts()
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric)
    fees: Mapped[Decimal] = mapped_column(Numeric, nullable=False, server_default=text("0"))
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric)
    setup: Mapped[str | None] = mapped_column(String(80))  # free label, e.g. "4H breakout retest"
    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("quantity > 0 AND entry_price > 0", name="positive"),
        CheckConstraint("exit_time IS NULL OR exit_time >= entry_time", name="exit_after_entry"),
        CheckConstraint("(exit_time IS NULL) = (exit_price IS NULL)", name="exit_complete"),
        CheckConstraint(
            "stop_loss IS NULL OR (side = 'long' AND stop_loss < entry_price) "
            "OR (side = 'short' AND stop_loss > entry_price)",
            name="stop_side",
        ),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short')", name="side"),
        CheckConstraint("side = 'long' OR market = 'futures'", name="short_futures_only"),
        CheckConstraint(
            "leverage IS NULL OR (market = 'futures' AND leverage BETWEEN 1 AND 125)", name="leverage"
        ),
        CheckConstraint("fees >= 0", name="fees"),
        CheckConstraint("mode_trade_id IS NULL OR NOT is_paper", name="mode_trade"),
        Index(
            "ix_trading_journal_mode_trade",
            "mode_trade_id",
            postgresql_where=text("mode_trade_id IS NOT NULL"),
        ),
        Index("ix_trading_journal_entry_time", text("entry_time DESC")),
        Index("ix_trading_journal_asset", "asset_id"),
        Index("ix_trading_journal_exit_time", "exit_time"),
    )


class RiskSettings(Base):
    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    trading_capital: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    risk_per_trade_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    max_open_positions: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    daily_loss_limit_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    min_risk_reward: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    max_portfolio_exposure_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    consecutive_loss_warning: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    fee_rate_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    slippage_bps: Mapped[Decimal] = mapped_column(Numeric(8, 3), nullable=False)
    # USDT-M futures: taker fee (market orders and stops), maker fee (take-profit limits), leverage cap and
    # the maintenance margin rate used for the approximate liquidation price
    futures_fee_rate_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 4), nullable=False, server_default=text("0.05")
    )
    futures_maker_fee_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 4), nullable=False, server_default=text("0.02")
    )
    max_leverage: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("3"))
    maintenance_margin_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, server_default=text("1.0")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("trading_capital >= 0", name="capital"),
        CheckConstraint("risk_per_trade_pct > 0 AND risk_per_trade_pct <= 100", name="risk_pct"),
        CheckConstraint("max_open_positions >= 1", name="positions"),
        CheckConstraint("daily_loss_limit_pct > 0 AND daily_loss_limit_pct <= 100", name="daily_loss"),
        CheckConstraint("min_risk_reward > 0", name="min_rr"),
        CheckConstraint(
            "max_portfolio_exposure_pct > 0 AND max_portfolio_exposure_pct <= 100", name="exposure"
        ),
        CheckConstraint("consecutive_loss_warning >= 1", name="loss_warning"),
        CheckConstraint("fee_rate_pct >= 0 AND slippage_bps >= 0", name="costs"),
        CheckConstraint(
            "futures_fee_rate_pct >= 0 AND futures_maker_fee_pct >= 0 AND maintenance_margin_pct >= 0 "
            "AND maintenance_margin_pct < 50",
            name="futures_costs",
        ),
        CheckConstraint("max_leverage BETWEEN 1 AND 125", name="max_leverage"),
        Index("uq_risk_settings_single_active", "is_active", unique=True, postgresql_where=text("is_active")),
    )


# ------------------------------------------------------------------------------------------- AI analyst
class AIProviderKey(Base):
    """The user's OpenAI / Anthropic API key, encrypted (see valtrixo.ai.crypto). Never sent to clients."""

    __tablename__ = "ai_provider_keys"

    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    encrypted_key: Mapped[str] = mapped_column(Text, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(8), nullable=False)  # last four characters
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("provider IN ('openai','anthropic')", name="provider"),)


class AISettings(Base):
    __tablename__ = "ai_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    active_provider: Mapped[str | None] = mapped_column(String(20))
    language: Mapped[str] = mapped_column(String(5), nullable=False, server_default=text("'id'"))
    daily_request_limit: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("30"))
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("4000"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "active_provider IS NULL OR active_provider IN ('openai','anthropic')", name="provider"
        ),
        CheckConstraint("language IN ('id','en')", name="language"),
        CheckConstraint("daily_request_limit BETWEEN 1 AND 1000", name="daily_limit"),
        CheckConstraint("max_output_tokens BETWEEN 256 AND 32000", name="max_tokens"),
    )


class AIPrediction(Base):
    """Every AI request: the answer, the rule checks it went through, and later its forward outcome."""

    __tablename__ = "ai_predictions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = _created()
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    data_as_of: Mapped[datetime | None] = _ts()  # close time of the newest 15m candle sent
    price_at_request: Mapped[Decimal | None] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    action: Mapped[str | None] = mapped_column(String(4))
    confidence: Mapped[int | None] = mapped_column(SmallInteger)
    entry: Mapped[Decimal | None] = mapped_column(Numeric)
    stop_loss: Mapped[Decimal | None] = mapped_column(Numeric)
    take_profits: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    max_hold_hours: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    summary: Mapped[str | None] = mapped_column(Text)
    reasons: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    risks: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    invalidation: Mapped[str | None] = mapped_column(Text)
    check_reasons: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    check_warnings: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    sizing: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    context_digest: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str | None] = mapped_column(String(15))
    outcome_at: Mapped[datetime | None] = _ts()
    outcome_return_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    mfe_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    mae_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))

    __table_args__ = (
        CheckConstraint("status IN ('accepted','rejected','wait','error')", name="status"),
        CheckConstraint("action IS NULL OR action IN ('BUY','WAIT')", name="action"),
        Index("ix_ai_predictions_created", text("created_at DESC")),
        Index("ix_ai_predictions_outcome_status", "outcome", "status"),
    )


class AIExplanation(Base):
    """What the AI was asked to explain and what was shown. Never read by the engine."""

    __tablename__ = "ai_explanations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = _created()
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    subject: Mapped[str] = mapped_column(String(80), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)  # of the facts it was given
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    answer: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint("status IN ('shown','rejected','error')", name="status"),
        CheckConstraint("(status = 'shown') = (answer IS NOT NULL)", name="answer"),
        Index("ix_ai_explanations_subject", "subject", "digest"),
        Index("ix_ai_explanations_created", "created_at"),
    )


# ---------------------------------------------------------------------------------- live signals (phase 4)
class LiveStrategy(Base):
    """Which strategies run on live candles, with which exit plan, and what happens on a signal."""

    __tablename__ = "live_strategies"

    strategy_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    exit_plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'spot'"))
    paper_trading: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    ai_second_opinion: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    alerts: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("market IN ('spot','futures')", name="market"),)


class FuturesSymbol(Base):
    """USDT-M perpetual contracts that are trading, with the contract's order rules and, since step 2, the
    futures universe: the most liquid contracts by 24h quote volume, chosen independently of Spot."""

    __tablename__ = "futures_symbols"

    symbol: Mapped[str] = mapped_column(String(30), primary_key=True)
    step_size: Mapped[Decimal | None] = mapped_column(Numeric)
    min_qty: Mapped[Decimal | None] = mapped_column(Numeric)
    min_notional: Mapped[Decimal | None] = mapped_column(Numeric)
    tick_size: Mapped[Decimal | None] = mapped_column(Numeric)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    base_asset: Mapped[str | None] = mapped_column(String(20))
    onboard_at: Mapped[datetime | None] = _ts()
    in_universe: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    universe_rank: Mapped[int | None] = mapped_column(SmallInteger)
    exclusion_reason: Mapped[str | None] = mapped_column(String(40))
    last_price: Mapped[Decimal | None] = mapped_column(Numeric)
    price_change_pct: Mapped[Decimal | None] = mapped_column(Numeric)
    quote_volume_24h: Mapped[Decimal | None] = mapped_column(Numeric)
    spread_bps: Mapped[Decimal | None] = mapped_column(Numeric)
    universe_updated_at: Mapped[datetime | None] = _ts()

    __table_args__ = (Index("ix_futures_symbols_universe", "in_universe", "universe_rank"),)


class FuturesCandle(Base):
    """Closed USDT-M perpetual candles (15m, 1h, 4h, 1d) from Binance Futures, for the futures universe.
    Futures signals read these and nothing from Spot."""

    __tablename__ = "futures_candles"

    symbol: Mapped[str] = mapped_column(String(30), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(3), nullable=False)
    open_time: Mapped[datetime] = _ts(nullable=False)
    close_time: Mapped[datetime] = _ts(nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    quote_volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    taker_buy_base: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    taker_buy_quote: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    stored_at: Mapped[datetime] = _created()

    __table_args__ = (
        PrimaryKeyConstraint("symbol", "timeframe", "open_time"),
        CheckConstraint("timeframe IN ('15m','1h','4h','1d')", name="timeframe"),
        CheckConstraint("low <= high AND open > 0 AND close > 0 AND low > 0", name="ohlc"),
        CheckConstraint("volume >= 0 AND quote_volume >= 0 AND trades >= 0", name="volume"),
        Index("ix_futures_candles_tf_time", "timeframe", "open_time"),
    )


class FuturesMetric(Base):
    """A snapshot of one contract: mark and index price, basis, funding rate and open interest."""

    __tablename__ = "futures_metrics"

    symbol: Mapped[str] = mapped_column(String(30), nullable=False)
    captured_at: Mapped[datetime] = _ts(nullable=False)
    mark_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    index_price: Mapped[Decimal | None] = mapped_column(Numeric)
    basis_bps: Mapped[Decimal | None] = mapped_column(Numeric)  # (mark - index) / index, in basis points
    funding_rate: Mapped[Decimal | None] = mapped_column(Numeric)  # last settled, per funding interval
    next_funding_at: Mapped[datetime | None] = _ts()
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric)  # contracts (base units)
    open_interest_usdt: Mapped[Decimal | None] = mapped_column(Numeric)

    __table_args__ = (
        PrimaryKeyConstraint("symbol", "captured_at"),
        CheckConstraint("mark_price > 0", name="mark_positive"),
        Index("ix_futures_metrics_time", "captured_at"),
    )


class AlertSettings(Base):
    """Telegram alerts. The bot token is encrypted like the AI keys and never returned by the API."""

    __tablename__ = "alert_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    telegram_token_encrypted: Mapped[str | None] = mapped_column(Text)
    telegram_token_hint: Mapped[str | None] = mapped_column(String(8))
    telegram_chat_id: Mapped[str | None] = mapped_column(String(40))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    notify_signals: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    notify_exits: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # decision engine: changed advice for held coins and open futures positions, and system warnings
    notify_decisions: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    notify_weekly: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    notify_trial: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # signal categories (valtrixo.categories), one switch each
    notify_high: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    notify_chance: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    notify_watch: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)


class SignalEngineState(Base):
    __tablename__ = "signal_engine_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    last_bar_open: Mapped[datetime | None] = _ts()  # newest 15m bar fully processed
    last_run_at: Mapped[datetime | None] = _ts()
    last_error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)


# ------------------------------------------------------------------------------------------- portfolio
ASSET_CODE_SQL = "~ '^[A-Z0-9]{1,20}$'"


class PortfolioAsset(Base):
    """A coin in the owner's Spot portfolio. ``tracked`` off stops personal HOLD/SELL advice for it; its
    transactions stay. Rows appear with the first BUY."""

    __tablename__ = "portfolio_assets"

    asset: Mapped[str] = mapped_column(String(20), primary_key=True)
    tracked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    note: Mapped[str | None] = mapped_column(Text)  # the owner's reason for holding it
    invalidation_price: Mapped[Decimal | None] = mapped_column(Numeric)  # optional, set by the owner
    tracked_changed_at: Mapped[datetime | None] = _ts()
    # what it is held for: "short" (holdings.py), "long" (longterm.py) or "keep" (not sold); None: not chosen
    purpose: Mapped[str | None] = mapped_column(String(5))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(f"asset {ASSET_CODE_SQL}", name="asset_code"),
        CheckConstraint("invalidation_price IS NULL OR invalidation_price > 0", name="invalidation_positive"),
        CheckConstraint("purpose IN ('short','long','keep')", name="purpose"),
    )


class PortfolioTransaction(Base):
    """One Spot transaction the owner recorded. Never deleted: a mistake is reversed (status ``reversed``)
    or edited, and both are written to ``portfolio_transaction_audit``. Signals never write here."""

    __tablename__ = "portfolio_transactions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    asset: Mapped[str] = mapped_column(String(20), nullable=False)  # coin for BUY/SELL, USDT for cash moves
    quantity: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric)  # USDT per unit, BUY and SELL only
    fee: Mapped[Decimal] = mapped_column(Numeric, nullable=False, server_default=text("0"))
    fee_asset: Mapped[str | None] = mapped_column(String(20))
    fee_usdt: Mapped[Decimal | None] = mapped_column(Numeric)  # the fee's USDT value
    # usdt: fee paid in USDT; coin: in the traded coin at the trade price; auto: converted from the fee coin's
    # Binance price at the trade's minute; manual: the owner's own value
    fee_usdt_source: Mapped[str | None] = mapped_column(String(8))
    executed_at: Mapped[datetime] = _ts(nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'active'"))
    reversed_at: Mapped[datetime | None] = _ts()
    reverse_reason: Mapped[str | None] = mapped_column(Text)
    # the PAPER trade a BUY follows, or the one whose position a SELL closes; set by the owner only
    mode_trade_id: Mapped[int | None] = mapped_column(ForeignKey("mode_trades.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("kind IN ('BUY','SELL','DEPOSIT','WITHDRAW')", name="kind"),
        CheckConstraint(f"asset {ASSET_CODE_SQL}", name="asset_code"),
        CheckConstraint("(kind IN ('DEPOSIT','WITHDRAW')) = (asset = 'USDT')", name="cash_is_usdt"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "(kind IN ('BUY','SELL') AND price > 0) OR (kind IN ('DEPOSIT','WITHDRAW') AND price IS NULL)",
            name="price",
        ),
        CheckConstraint("fee >= 0", name="fee_non_negative"),
        CheckConstraint("fee = 0 OR fee_asset IS NOT NULL", name="fee_asset_given"),
        CheckConstraint("fee_usdt IS NULL OR fee_usdt >= 0", name="fee_usdt_non_negative"),
        CheckConstraint(
            "fee_usdt_source IS NULL OR fee_usdt_source IN ('usdt','coin','auto','manual')",
            name="fee_usdt_source",
        ),
        CheckConstraint("status IN ('active','reversed')", name="status"),
        CheckConstraint("(status = 'reversed') = (reversed_at IS NOT NULL)", name="reversed_complete"),
        CheckConstraint("mode_trade_id IS NULL OR kind IN ('BUY','SELL')", name="mode_trade"),
        Index(
            "ix_portfolio_transactions_mode_trade",
            "mode_trade_id",
            postgresql_where=text("mode_trade_id IS NOT NULL"),
        ),
        Index("ix_portfolio_transactions_asset_time", "asset", "executed_at"),
        Index("ix_portfolio_transactions_time", "executed_at"),
    )


class PortfolioTransactionAudit(Base):
    """Every create, edit and reversal of a portfolio transaction, with the row before and after.
    Append-only (a trigger refuses UPDATE, DELETE and TRUNCATE)."""

    __tablename__ = "portfolio_transaction_audit"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    transaction_id: Mapped[int] = mapped_column(
        ForeignKey("portfolio_transactions.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("action IN ('create','edit','reverse')", name="action"),
        Index("ix_portfolio_transaction_audit_tx", "transaction_id", "at"),
    )


# -------------------------------------------------------------------------------------------- forecasts
class ForecastModel(Base):
    """Registry: one row per model, version, market and horizon, because each horizon is validated on its own.
    ``baseline`` rows are the yardstick; only an ``active`` row may be shown as a prediction with an edge."""

    __tablename__ = "forecast_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(40), nullable=False)
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    horizon: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    features: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    data_from: Mapped[datetime | None] = _ts()  # training period, for trained models
    data_to: Mapped[datetime | None] = _ts()
    validation: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)
    )  # out-of-sample results before activation
    created_at: Mapped[datetime] = _created()
    activated_at: Mapped[datetime | None] = _ts()

    __table_args__ = (
        UniqueConstraint("key", "version", "market", "horizon", name="uq_forecast_models_identity"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("horizon IN ('1H','4H','24H','3D','7D')", name="horizon"),
        CheckConstraint("status IN ('baseline','candidate','active','retired')", name="status"),
        Index(
            "uq_forecast_models_one_active",
            "market",
            "horizon",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )


class Forecast(Base):
    """One forecast: what was predicted, from which price, and later what happened. The prediction never
    changes after it is stored and a scored row never changes again (trigger); rows are never deleted."""

    __tablename__ = "forecasts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model_id: Mapped[int] = mapped_column(
        ForeignKey("forecast_models.id", ondelete="RESTRICT"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(30), nullable=False)
    reference_at: Mapped[datetime] = _ts(nullable=False)  # close of the last candle used
    target_at: Mapped[datetime] = _ts(nullable=False)
    valid_until: Mapped[datetime] = _ts(nullable=False)  # a newer forecast replaces it by then
    issued_at: Mapped[datetime] = _created()
    reference_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    q10: Mapped[float] = mapped_column(Float, nullable=False)  # log returns
    q50: Mapped[float] = mapped_column(Float, nullable=False)
    q90: Mapped[float] = mapped_column(Float, nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    uncertainty: Mapped[str] = mapped_column(String(6), nullable=False)
    regime: Mapped[str | None] = mapped_column(String(10))
    evidence: Mapped[list[Any] | None] = mapped_column(
        JSONB(none_as_null=True)
    )  # on the random-walk row only, to save space
    chance_up: Mapped[float | None] = mapped_column(Float)  # models that say higher or lower only
    # outcome, filled once
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'open'"))
    scored_at: Mapped[datetime | None] = _ts()
    actual_price: Mapped[Decimal | None] = mapped_column(Numeric)
    actual_return: Mapped[float | None] = mapped_column(Float)
    in_range: Mapped[bool | None] = mapped_column(Boolean)
    direction_correct: Mapped[bool | None] = mapped_column(Boolean)
    pinball: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        UniqueConstraint("symbol", "model_id", "reference_at", name="uq_forecasts_symbol_model_reference"),
        CheckConstraint("reference_price > 0", name="reference_positive"),
        CheckConstraint("q10 <= q50 AND q50 <= q90", name="quantile_order"),
        CheckConstraint("target_at > reference_at AND issued_at >= reference_at", name="time_order"),
        CheckConstraint("direction IN ('BULLISH','BEARISH','NEUTRAL')", name="direction"),
        CheckConstraint("uncertainty IN ('low','normal','high')", name="uncertainty"),
        CheckConstraint("status IN ('open','scored','no_data')", name="status"),
        CheckConstraint("chance_up > 0 AND chance_up < 1", name="chance_up"),
        CheckConstraint(
            "(status = 'scored') = (actual_price IS NOT NULL AND actual_return IS NOT NULL "
            "AND in_range IS NOT NULL AND pinball IS NOT NULL)",
            name="scored_complete",
        ),
        Index("ix_forecasts_open", "target_at", postgresql_where=text("status = 'open'")),
        Index("ix_forecasts_reference", "reference_at"),
    )


# ----------------------------------------------------------------------------------- decision engine (step 4)
class CoinDay(Base):
    """Fundamentals of one coin on one day, from Coin Metrics (``market/onchain.py``). Measures it does not
    have for a coin are empty."""

    __tablename__ = "coin_days"

    asset: Mapped[str] = mapped_column(String(20), nullable=False)
    day: Mapped[datetime] = _ts(nullable=False)
    price: Mapped[float | None] = mapped_column(Float)  # to check that it is the same coin as on Binance
    market_cap: Mapped[float | None] = mapped_column(Float)
    mvrv: Mapped[float | None] = mapped_column(Float)  # price over what holders paid on average
    active_addresses: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (PrimaryKeyConstraint("asset", "day"),)


class CoinSource(Base):
    """Coins whose fundamentals were asked for, so that one Coin Metrics does not have is not asked for a year
    of history again and again."""

    __tablename__ = "coin_sources"

    asset: Mapped[str] = mapped_column(String(20), primary_key=True)
    asked_at: Mapped[datetime] = _ts(nullable=False)


class SetupRecord(Base):
    """How the setups of one strategy did in history, by the decision engine's rules and after costs. Only a
    strategy whose record is not a loss may produce signals. ``strategy_key`` 'engine' holds the walk-forward
    test of the engine itself. A row per evaluation; the newest one counts."""

    __tablename__ = "setup_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_key: Mapped[str] = mapped_column(String(40), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(20), nullable=False)
    tier: Mapped[str] = mapped_column(String(10), nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    weeks: Mapped[int] = mapped_column(Integer, nullable=False)  # distinct weeks with a trade
    mean_r: Mapped[float | None] = mapped_column(Float)
    low_r: Mapped[float | None] = mapped_column(Float)  # lower 95% bound, weeks as the unit
    win_rate: Mapped[float | None] = mapped_column(Float)
    profit_factor: Mapped[float | None] = mapped_column(Float)
    data_from: Mapped[datetime] = _ts(nullable=False)
    data_to: Mapped[datetime] = _ts(nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short','both')", name="side"),
        CheckConstraint("tier IN ('proven','trial','losing','unmeasured','report')", name="tier"),
        Index("ix_setup_records_newest", "market", "strategy_key", text("id DESC")),
    )


class StrategyPermit(Base):
    """How one strategy did in one kind of market (``decision.permits``): six rows per strategy and run, of
    which the newest count. ``period`` ``older`` holds July 2020 to November 2023, measured once. Written by
    ``decision.regimes`` only; read by the page and by the signal categories."""

    __tablename__ = "strategy_permits"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[str] = mapped_column(String(12), nullable=False)
    period: Mapped[str] = mapped_column(String(6), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    strategy_key: Mapped[str] = mapped_column(String(40), nullable=False)  # a strategy, or mode:<key>
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    regime: Mapped[str] = mapped_column(String(8), nullable=False)
    verdict: Mapped[str] = mapped_column(String(9), nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    weeks: Mapped[int] = mapped_column(Integer, nullable=False)
    mean_r: Mapped[float | None] = mapped_column(Float)
    low_r: Mapped[float | None] = mapped_column(Float)  # lower 95% bound, weeks as the unit
    win_rate: Mapped[float | None] = mapped_column(Float)
    profit_factor: Mapped[float | None] = mapped_column(Float)
    random_r: Mapped[float | None] = mapped_column(Float)  # average of random entries in the same regime
    checks: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    data_from: Mapped[datetime] = _ts(nullable=False)
    data_to: Mapped[datetime] = _ts(nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("period IN ('recent','older')", name="period"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short','both')", name="side"),
        CheckConstraint(
            "(kind = 'trend' AND regime IN ('bullish','bearish','sideways')) OR "
            "(kind = 'volatility' AND regime IN ('high','normal','low'))",
            name="regime",
        ),
        CheckConstraint("verdict IN ('passed','candidate','failed','few')", name="verdict"),
        Index(
            "ix_strategy_permits_newest",
            "period",
            "market",
            "strategy_key",
            "kind",
            "regime",
            text("id DESC"),
        ),
    )


class AssetDecision(Base):
    """The current decision per market and subject: a pair (BUY, LONG, SHORT or WAIT), a held Spot coin
    (HOLD, PARTIAL_SELL, FULL_SELL) or an open futures position from the journal (HOLD or CLOSE)."""

    __tablename__ = "asset_decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    ref_id: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))  # journal id
    decision: Mapped[str] = mapped_column(String(12), nullable=False)
    since: Mapped[datetime] = _ts(nullable=False)  # when this decision began
    price: Mapped[Decimal | None] = mapped_column(Numeric)
    score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="SET NULL"))
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    risks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    engine_version: Mapped[str] = mapped_column(String(20), nullable=False)
    data_as_of: Mapped[datetime] = _ts(nullable=False)  # close of the newest candle used

    __table_args__ = (
        UniqueConstraint("market", "symbol", "kind", "ref_id", name="uq_asset_decisions_subject"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint(f"kind IN {DECISION_KINDS_SQL}", name="kind"),
        CheckConstraint(f"decision IN {DECISIONS_SQL}", name="decision"),
    )


class DecisionEvent(Base):
    """Every change of a decision. Append-only (trigger). ``to_decision`` is null when the subject is gone,
    for example a coin that was sold."""

    __tablename__ = "decision_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    ref_id: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    from_decision: Mapped[str | None] = mapped_column(String(12))
    to_decision: Mapped[str | None] = mapped_column(String(12))
    occurred_at: Mapped[datetime] = _ts(nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric)
    signal_id: Mapped[int | None] = mapped_column(BigInteger)  # no foreign key: history outlives the signal
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    engine_version: Mapped[str] = mapped_column(String(20), nullable=False)
    recorded_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint(f"kind IN {DECISION_KINDS_SQL}", name="kind"),
        CheckConstraint(f"to_decision IS NULL OR to_decision IN {DECISIONS_SQL}", name="to_decision"),
        Index("ix_decision_events_symbol", "market", "symbol", text("id DESC")),
    )


class ModeTrade(Base):
    """A PAPER trade of a trading mode (``decision.modes``), apart from the decision engine's signals. No
    order is ever placed. Signals for which the mode's paper account had no room are kept, not ``taken``."""

    __tablename__ = "mode_trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    mode: Mapped[str] = mapped_column(String(30), nullable=False)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    taken: Mapped[bool] = mapped_column(nullable=False)
    signal_at: Mapped[datetime] = _ts(nullable=False)  # close of the daily candle it was decided on
    first_at: Mapped[datetime] = _ts(nullable=False)  # first candle it may enter on
    order_until: Mapped[datetime | None] = _ts()  # it starts as an order at ``price`` that waits until then
    price: Mapped[float] = mapped_column(Float, nullable=False)  # at the signal; the order's level
    atr: Mapped[float] = mapped_column(Float, nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)  # of the paper account's starting money
    share: Mapped[float] = mapped_column(Float, nullable=False)  # of what the account was worth
    stop_distance: Mapped[float] = mapped_column(Float, nullable=False)
    stop: Mapped[float | None] = mapped_column(Float)  # where it is now
    targets: Mapped[list[float]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    hits: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    potential: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    entry_at: Mapped[datetime | None] = _ts()
    entry_price: Mapped[float | None] = mapped_column(Float)
    exit_at: Mapped[datetime | None] = _ts()
    exit_price: Mapped[float | None] = mapped_column(Float)
    exit_reason: Mapped[str | None] = mapped_column(String(12))
    result: Mapped[float | None] = mapped_column(Float)  # share of the position, after costs; so far if open
    marks: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short')", name="side"),
        CheckConstraint("state IN ('waiting','open','closed','missed')", name="state"),
        UniqueConstraint("mode", "symbol", "signal_at", name="uq_mode_trades_signal"),
        Index("ix_mode_trades_running", "mode", postgresql_where="state IN ('waiting','open')"),
    )

    @property
    def only_order(self) -> bool:
        """An order that has not been hit, or never was: there is no trade yet."""
        return self.order_until is not None and self.entry_at is None


class ModeState(Base):
    """What a mode last decided on: the newest day it looked at and whether the market allowed buying."""

    __tablename__ = "mode_state"

    mode: Mapped[str] = mapped_column(String(30), primary_key=True)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = _ts(nullable=False)  # of the PAPER test with this version
    day: Mapped[datetime] = _ts(nullable=False)  # close of the newest daily candle decided on
    strong: Mapped[bool | None] = mapped_column()  # BTC above its 200-day average
    distance_pct: Mapped[float | None] = mapped_column(Float)
    since: Mapped[datetime | None] = _ts()
    note: Mapped[str | None] = mapped_column(Text)
    listed_at: Mapped[datetime | None] = _ts()  # the morning of its newest list of orders
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class NotificationLog(Base):
    """Messages of the decision engine. The unique fingerprint keeps the same message from going out twice;
    a row is written in the same transaction as the change it reports and sent afterwards."""

    __tablename__ = "notification_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    market: Mapped[str | None] = mapped_column(String(8))
    symbol: Mapped[str | None] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    sent_at: Mapped[datetime | None] = _ts()

    __table_args__ = (
        CheckConstraint(
            "kind IN ('signal','exit','decision','health','weekly','trial','high','chance','watch')",
            name="kind",
        ),
        CheckConstraint("status IN ('queued','sent','failed','muted')", name="status"),
        Index("ix_notification_log_queued", "id", postgresql_where="status = 'queued'"),
    )


# ------------------------------------------------------------------------------------ opportunity tracking
class Opportunity(Base):
    """A setup that an existing strategy found, whether or not it became a signal, followed to its end with
    the exits and costs of the history test (``valtrixo.opportunity``). Written by the tracker only; nothing
    that decides on signals or PAPER trades reads it."""

    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    strategy: Mapped[str] = mapped_column(String(30), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(4), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # which exits: plan, weeks or trend
    detector: Mapped[str] = mapped_column(String(12), nullable=False)  # version of the tracker
    signal_at: Mapped[datetime] = _ts(nullable=False)  # close of the candle it was decided on
    detected_at: Mapped[datetime] = _ts(nullable=False)
    late: Mapped[bool] = mapped_column(nullable=False)  # found long after: prices of that moment are gone
    complete: Mapped[bool] = mapped_column(nullable=False)  # false: only the strategy's own BTC rule failed
    price: Mapped[float] = mapped_column(Float, nullable=False)
    atr: Mapped[float] = mapped_column(Float, nullable=False)
    structure_stop: Mapped[float | None] = mapped_column(Float)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    verdict: Mapped[str] = mapped_column(String(8), nullable=False)
    reasons: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    refs: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    score: Mapped[float | None] = mapped_column(Float)  # of engine v1.0, when it judged the setup
    regime_at: Mapped[datetime | None] = _ts()
    regime_trend: Mapped[str | None] = mapped_column(String(8))
    regime_volatility: Mapped[str | None] = mapped_column(String(8))
    costs: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # as they were when it was found
    market_exit: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_at: Mapped[datetime | None] = _ts()
    entry_ref: Mapped[float | None] = mapped_column(Float)  # the market price, before spread and slippage
    entry_price: Mapped[float | None] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)  # where it is now
    stop_distance: Mapped[float | None] = mapped_column(Float)
    targets: Mapped[list[float]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    hits: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    ended_at: Mapped[datetime | None] = _ts()
    exit_price: Mapped[float | None] = mapped_column(Float)
    exit_reason: Mapped[str | None] = mapped_column(String(12))
    result: Mapped[float | None] = mapped_column(Float)  # share of the position, after every cost
    result_r: Mapped[float | None] = mapped_column(Float)  # the same in units of what a stop loses
    funding: Mapped[float | None] = mapped_column(Float)  # paid, as a share of the position; in ``result``
    best: Mapped[float | None] = mapped_column(Float)  # furthest in favour of the trade, before costs
    worst: Mapped[float | None] = mapped_column(Float)
    followed_to: Mapped[datetime | None] = _ts()  # close of the newest candle looked at
    waits_for: Mapped[str | None] = mapped_column(String(10))  # funding or candles that are not there yet
    repeats: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_seen_at: Mapped[datetime] = _ts(nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("market", "symbol", "side", "strategy", "signal_at", name="uq_opportunities_setup"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short')", name="side"),
        CheckConstraint("market = 'futures' OR side = 'long'", name="spot_is_long"),
        CheckConstraint("kind IN ('plan','weeks','trend')", name="kind"),
        CheckConstraint("verdict IN ('issued','rejected')", name="verdict"),
        CheckConstraint("state IN ('waiting','open','closed','missed')", name="state"),
        CheckConstraint("(state IN ('closed','missed')) = (ended_at IS NOT NULL)", name="ended"),
        Index(
            "ix_opportunities_running",
            "market",
            "symbol",
            postgresql_where=text("state IN ('waiting','open')"),
        ),
        Index("ix_opportunities_signal_at", text("signal_at DESC"), text("id DESC")),
        Index("ix_opportunities_strategy", "strategy", text("signal_at DESC")),
    )


class OpportunityEvent(Base):
    """What happened to an opportunity, one line per stage. Append-only (trigger)."""

    __tablename__ = "opportunity_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="RESTRICT"), nullable=False
    )
    stage: Mapped[str] = mapped_column(String(12), nullable=False)
    occurred_at: Mapped[datetime] = _ts(nullable=False)  # the candle's time, not when it was noticed
    price: Mapped[float | None] = mapped_column(Float)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    recorded_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("opportunity_id", "stage", name="uq_opportunity_events_stage"),)


class MarketRegime(Base):
    """What kind of market it was after one daily close of BTC. Written once per day and never changed."""

    __tablename__ = "market_regimes"

    market: Mapped[str] = mapped_column(String(8), nullable=False)
    closes_at: Mapped[datetime] = _ts(nullable=False)  # when that day ended: known from then on
    version: Mapped[str] = mapped_column(String(12), nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    ema20: Mapped[float] = mapped_column(Float, nullable=False)
    ema50: Mapped[float] = mapped_column(Float, nullable=False)
    sma200: Mapped[float | None] = mapped_column(Float)
    volatility_14d: Mapped[float] = mapped_column(Float, nullable=False)
    volatility_ratio: Mapped[float] = mapped_column(Float, nullable=False)  # to its median of 180 days
    trend: Mapped[str] = mapped_column(String(8), nullable=False)
    volatility: Mapped[str] = mapped_column(String(8), nullable=False)
    unstable: Mapped[bool] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        PrimaryKeyConstraint("market", "closes_at"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("trend IN ('bullish','bearish','sideways')", name="trend"),
        CheckConstraint("volatility IN ('high','normal','low')", name="volatility"),
    )


class OpportunityState(Base):
    """How far the tracker has looked: ``worker`` for the process, ``spot:BTCUSDT`` for a pair."""

    __tablename__ = "opportunity_state"

    key: Mapped[str] = mapped_column(String(48), primary_key=True)
    at: Mapped[datetime | None] = _ts()
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


# -------------------------------------------------------------------------------------- signal categories
class OpportunityCategory(Base):
    """The category of one recorded opportunity and why (``valtrixo.categories``), and what the owner was told
    of it. Written by the category step only. The opportunity itself is never changed by it."""

    __tablename__ = "opportunity_categories"

    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="RESTRICT"), primary_key=True, autoincrement=False
    )
    version: Mapped[str] = mapped_column(String(12), nullable=False)  # of the rules
    category: Mapped[str] = mapped_column(String(12), nullable=False)  # when it was found; never changed
    current: Mapped[str] = mapped_column(String(12), nullable=False)  # as the market and the test are now
    key: Mapped[str | None] = mapped_column(String(40))  # of its evidence in ``strategy_permits``
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    reasons: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    sizing: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    risk: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # the Risk Engine's word
    quiet: Mapped[str | None] = mapped_column(String(8))  # why no message of its own: paper, signal or coin
    told_as: Mapped[str | None] = mapped_column(String(160))  # fingerprint of the message that told it
    last_event_id: Mapped[int | None] = mapped_column(BigInteger)  # of what the owner was told since
    following: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    judged_at: Mapped[datetime] = _ts(nullable=False)
    changed_at: Mapped[datetime | None] = _ts()  # when ``current`` last became another one
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("category IN ('high','opportunity','rejected')", name="category"),
        CheckConstraint("current IN ('high','opportunity','rejected')", name="current"),
        CheckConstraint("told_as IS NOT NULL OR NOT following", name="following"),
        Index("ix_opportunity_categories_following", "opportunity_id", postgresql_where=text("following")),
        Index("ix_opportunity_categories_judged_at", text("judged_at DESC")),
    )


class WatchlistItem(Base):
    """A setup that lacked one thing at 07:00 or 19:00 WIB: the price was close to its trigger."""

    __tablename__ = "watchlist_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listed_at: Mapped[datetime] = _ts(nullable=False)  # close of the candles it was seen on
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    strategy: Mapped[str] = mapped_column(String(30), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(4), nullable=False)
    condition: Mapped[str] = mapped_column(String(20), nullable=False)  # the one that is not met yet
    level: Mapped[float] = mapped_column(Float, nullable=False)  # the price at which it would be
    price: Mapped[float] = mapped_column(Float, nullable=False)
    distance_atr: Mapped[float] = mapped_column(Float, nullable=False)
    key: Mapped[str] = mapped_column(String(40), nullable=False)  # of its evidence
    told: Mapped[bool] = mapped_column(nullable=False)  # false: nothing new since the list before

    __table_args__ = (
        UniqueConstraint("listed_at", "market", "symbol", "side", "strategy", name="uq_watchlist_items_seen"),
        CheckConstraint("market IN ('spot','futures')", name="market"),
        CheckConstraint("side IN ('long','short')", name="side"),
    )


class CategoryState(Base):
    """How far the category step has come. One row."""

    __tablename__ = "category_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    started_at: Mapped[datetime] = _ts(nullable=False)  # nothing from before is judged
    at: Mapped[datetime | None] = _ts()  # the tracker's cycle that was handled last
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)
