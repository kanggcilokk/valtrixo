"""initial schema: market data, scanner, signals, backtesting, journal and risk tables

Hand-reviewed after autogeneration. Adds, beyond the ORM metadata:
  * an append-only guard on signal_events (UPDATE/DELETE raise an error);
  * the scanner_state singleton row;
  * the default risk profile from the technical brief (1% risk, 3 positions, 3% daily loss,
    1:2 minimum R:R, 50% max exposure, warning after 3 consecutive losses).

Revision ID: 0001
Revises:
Create Date: 2026-12-20 00:07:34.315360+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "assets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("base_asset", sa.String(length=20), nullable=False),
        sa.Column("quote_asset", sa.String(length=20), nullable=False),
        sa.Column("exchange_status", sa.String(length=20), nullable=False),
        sa.Column("is_spot_trading_allowed", sa.Boolean(), nullable=False),
        sa.Column("tick_size", sa.Numeric(), nullable=True),
        sa.Column("step_size", sa.Numeric(), nullable=True),
        sa.Column("min_qty", sa.Numeric(), nullable=True),
        sa.Column("min_notional", sa.Numeric(), nullable=True),
        sa.Column("base_asset_precision", sa.SmallInteger(), nullable=False),
        sa.Column("quote_asset_precision", sa.SmallInteger(), nullable=False),
        sa.Column("listed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("in_universe", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("universe_rank", sa.SmallInteger(), nullable=True),
        sa.Column("exclusion_reason", sa.String(length=40), nullable=True),
        sa.Column(
            "first_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assets")),
        sa.UniqueConstraint("symbol", name=op.f("uq_assets_symbol")),
    )
    op.create_index("ix_assets_in_universe_rank", "assets", ["in_universe", "universe_rank"], unique=False)
    op.create_table(
        "risk_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile", sa.String(length=40), nullable=False),
        sa.Column("trading_capital", sa.Numeric(precision=20, scale=2), nullable=False),
        sa.Column("risk_per_trade_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("max_open_positions", sa.SmallInteger(), nullable=False),
        sa.Column("daily_loss_limit_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("min_risk_reward", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("max_portfolio_exposure_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("consecutive_loss_warning", sa.SmallInteger(), nullable=False),
        sa.Column("fee_rate_pct", sa.Numeric(precision=6, scale=4), nullable=False),
        sa.Column("slippage_bps", sa.Numeric(precision=8, scale=3), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("consecutive_loss_warning >= 1", name=op.f("ck_risk_settings_loss_warning")),
        sa.CheckConstraint(
            "daily_loss_limit_pct > 0 AND daily_loss_limit_pct <= 100",
            name=op.f("ck_risk_settings_daily_loss"),
        ),
        sa.CheckConstraint("fee_rate_pct >= 0 AND slippage_bps >= 0", name=op.f("ck_risk_settings_costs")),
        sa.CheckConstraint("max_open_positions >= 1", name=op.f("ck_risk_settings_positions")),
        sa.CheckConstraint(
            "max_portfolio_exposure_pct > 0 AND max_portfolio_exposure_pct <= 100",
            name=op.f("ck_risk_settings_exposure"),
        ),
        sa.CheckConstraint("min_risk_reward > 0", name=op.f("ck_risk_settings_min_rr")),
        sa.CheckConstraint(
            "risk_per_trade_pct > 0 AND risk_per_trade_pct <= 100", name=op.f("ck_risk_settings_risk_pct")
        ),
        sa.CheckConstraint("trading_capital >= 0", name=op.f("ck_risk_settings_capital")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_settings")),
        sa.UniqueConstraint("profile", name=op.f("uq_risk_settings_profile")),
    )
    op.create_index(
        "uq_risk_settings_single_active",
        "risk_settings",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )
    op.create_table(
        "scanner_runs",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("worker_id", sa.String(length=64), nullable=False),
        sa.Column("universe", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("assets_scanned", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("assets_ok", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("assets_degraded", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('running','completed','partial','failed')", name=op.f("ck_scanner_runs_status")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scanner_runs")),
    )
    op.create_index("ix_scanner_runs_started_at", "scanner_runs", ["started_at"], unique=False)
    op.create_table(
        "scanner_state",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("desired_state", sa.String(length=10), nullable=False),
        sa.Column("desired_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("desired_updated_by", sa.String(length=64), nullable=True),
        sa.Column("observed_state", sa.String(length=12), nullable=False),
        sa.Column("worker_id", sa.String(length=64), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint("desired_state IN ('running','stopped')", name=op.f("ck_scanner_state_desired")),
        sa.CheckConstraint(
            "observed_state IN ('starting','running','degraded','stopped','error')",
            name=op.f("ck_scanner_state_observed"),
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_scanner_state_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scanner_state")),
    )
    op.create_table(
        "strategies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("version", sa.String(length=20), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "parameters",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_strategies")),
        sa.UniqueConstraint("name", "version", name="uq_strategies_name_version"),
    )
    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("strategy_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("mode", sa.String(length=20), nullable=False),
        sa.Column("symbols", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("timeframe", sa.String(length=3), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("parameters", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cost_model", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("data_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("equity_curve", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','completed','failed')", name=op.f("ck_backtest_runs_status")
        ),
        sa.CheckConstraint("period_end > period_start", name=op.f("ck_backtest_runs_period")),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.id"],
            name=op.f("fk_backtest_runs_strategy_id_strategies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_backtest_runs")),
    )
    op.create_index(
        "ix_backtest_runs_strategy_created",
        "backtest_runs",
        ["strategy_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_table(
        "indicator_values",
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.String(length=3), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("indicator_set", sa.String(length=40), nullable=False),
        sa.Column("values", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "timeframe IN ('1m','5m','15m','30m','1h','4h','1d','1w')",
            name=op.f("ck_indicator_values_timeframe"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_indicator_values_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint(
            "asset_id", "timeframe", "open_time", "indicator_set", name=op.f("pk_indicator_values")
        ),
    )
    op.create_table(
        "market_candles",
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.String(length=3), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("close_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.Numeric(), nullable=False),
        sa.Column("quote_volume", sa.Numeric(), nullable=False),
        sa.Column("trades", sa.Integer(), nullable=False),
        sa.Column("taker_buy_base", sa.Numeric(), nullable=False),
        sa.Column("taker_buy_quote", sa.Numeric(), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('rest','ws','aggregated')", name=op.f("ck_market_candles_source")),
        sa.CheckConstraint(
            "timeframe IN ('1m','5m','15m','30m','1h','4h','1d','1w')",
            name=op.f("ck_market_candles_timeframe"),
        ),
        sa.CheckConstraint("low <= high AND low > 0", name=op.f("ck_market_candles_ohlc")),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_market_candles_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("asset_id", "timeframe", "open_time", name=op.f("pk_market_candles")),
    )
    op.create_index(
        "ix_market_candles_open_time_brin",
        "market_candles",
        ["open_time"],
        unique=False,
        postgresql_using="brin",
    )
    op.create_table(
        "market_candles_forming",
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.String(length=3), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.Numeric(), nullable=False),
        sa.Column("quote_volume", sa.Numeric(), nullable=False),
        sa.Column("trades", sa.Integer(), nullable=False),
        sa.Column("is_partial", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "timeframe IN ('1m','5m','15m','30m','1h','4h','1d','1w')",
            name=op.f("ck_market_candles_forming_timeframe"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_market_candles_forming_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", "timeframe", name=op.f("pk_market_candles_forming")),
    )
    op.create_table(
        "market_snapshots",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("scanner_run_id", sa.BigInteger(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_price", sa.Numeric(), nullable=True),
        sa.Column("price_change_pct_24h", sa.Numeric(), nullable=True),
        sa.Column("high_24h", sa.Numeric(), nullable=True),
        sa.Column("low_24h", sa.Numeric(), nullable=True),
        sa.Column("volume_24h", sa.Numeric(), nullable=True),
        sa.Column("quote_volume_24h", sa.Numeric(), nullable=True),
        sa.Column("bid_price", sa.Numeric(), nullable=True),
        sa.Column("ask_price", sa.Numeric(), nullable=True),
        sa.Column("spread_bps", sa.Numeric(), nullable=True),
        sa.Column("universe_rank", sa.SmallInteger(), nullable=True),
        sa.Column("data_status", sa.String(length=12), nullable=False),
        sa.Column("timeframe_health", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "data_status IN ('ok','stale','incomplete','unavailable')",
            name=op.f("ck_market_snapshots_data_status"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_market_snapshots_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["scanner_run_id"],
            ["scanner_runs.id"],
            name=op.f("fk_market_snapshots_scanner_run_id_scanner_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_snapshots")),
    )
    op.create_index(
        "ix_market_snapshots_asset_captured",
        "market_snapshots",
        ["asset_id", sa.literal_column("captured_at DESC")],
        unique=False,
    )
    op.create_index("ix_market_snapshots_run", "market_snapshots", ["scanner_run_id"], unique=False)
    op.create_table(
        "signals",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("strategy_id", sa.Integer(), nullable=False),
        sa.Column("scanner_run_id", sa.BigInteger(), nullable=True),
        sa.Column("setup_key", sa.String(length=120), nullable=False),
        sa.Column("direction", sa.String(length=4), nullable=False),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("score", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("score_breakdown", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("current_price", sa.Numeric(), nullable=False),
        sa.Column("entry_low", sa.Numeric(), nullable=True),
        sa.Column("entry_high", sa.Numeric(), nullable=True),
        sa.Column("stop_loss", sa.Numeric(), nullable=True),
        sa.Column("tp1", sa.Numeric(), nullable=True),
        sa.Column("tp2", sa.Numeric(), nullable=True),
        sa.Column("tp3", sa.Numeric(), nullable=True),
        sa.Column("risk_reward", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("timeframe_confirmation", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("indicator_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("invalidation", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("data_as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("direction IN ('BUY','SELL','WAIT')", name=op.f("ck_signals_direction")),
        sa.CheckConstraint(
            "state IN ('WAIT','CANDIDATE','ACTIVE','TRIGGERED','TP1','TP2','TP3','COMPLETED','STOPPED','EXPIRED')",
            name=op.f("ck_signals_state"),
        ),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_signals_expiry")),
        sa.CheckConstraint("score >= 0 AND score <= 100", name=op.f("ck_signals_score")),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_signals_asset_id_assets"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["scanner_run_id"],
            ["scanner_runs.id"],
            name=op.f("fk_signals_scanner_run_id_scanner_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.id"],
            name=op.f("fk_signals_strategy_id_strategies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signals")),
    )
    op.create_index(
        "ix_signals_asset_created",
        "signals",
        ["asset_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_signals_state_created", "signals", ["state", sa.literal_column("created_at DESC")], unique=False
    )
    op.create_index(
        "uq_signals_open_setup",
        "signals",
        ["asset_id", "strategy_id", "setup_key"],
        unique=True,
        postgresql_where=sa.text("state NOT IN ('COMPLETED','STOPPED','EXPIRED')"),
    )
    op.create_table(
        "backtest_trades",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("backtest_run_id", sa.BigInteger(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Numeric(), nullable=False),
        sa.Column("exit_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Numeric(), nullable=True),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("fees", sa.Numeric(), server_default=sa.text("0"), nullable=False),
        sa.Column("slippage_cost", sa.Numeric(), server_default=sa.text("0"), nullable=False),
        sa.Column("pnl", sa.Numeric(), nullable=True),
        sa.Column("r_multiple", sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column("exit_reason", sa.String(length=20), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint("side IN ('LONG')", name=op.f("ck_backtest_trades_side")),
        sa.CheckConstraint("quantity > 0", name=op.f("ck_backtest_trades_quantity")),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_backtest_trades_asset_id_assets"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["backtest_run_id"],
            ["backtest_runs.id"],
            name=op.f("fk_backtest_trades_backtest_run_id_backtest_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_backtest_trades")),
    )
    op.create_index(
        "ix_backtest_trades_run_entry", "backtest_trades", ["backtest_run_id", "entry_time"], unique=False
    )
    op.create_table(
        "signal_events",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("from_state", sa.String(length=10), nullable=True),
        sa.Column("to_state", sa.String(length=10), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("price", sa.Numeric(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "to_state IN ('WAIT','CANDIDATE','ACTIVE','TRIGGERED','TP1','TP2','TP3','COMPLETED','STOPPED','EXPIRED')",
            name=op.f("ck_signal_events_to_state"),
        ),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name=op.f("fk_signal_events_signal_id_signals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signal_events")),
    )
    op.create_index(
        "ix_signal_events_signal_occurred", "signal_events", ["signal_id", "occurred_at"], unique=False
    )
    op.create_table(
        "trading_journal",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=True),
        sa.Column("strategy_id", sa.Integer(), nullable=True),
        sa.Column("is_paper", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Numeric(), nullable=False),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("stop_loss", sa.Numeric(), nullable=True),
        sa.Column("take_profit", sa.Numeric(), nullable=True),
        sa.Column("exit_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Numeric(), nullable=True),
        sa.Column("fees", sa.Numeric(), server_default=sa.text("0"), nullable=False),
        sa.Column("realized_pnl", sa.Numeric(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "exit_time IS NULL OR exit_time >= entry_time", name=op.f("ck_trading_journal_exit_after_entry")
        ),
        sa.CheckConstraint("quantity > 0 AND entry_price > 0", name=op.f("ck_trading_journal_positive")),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_trading_journal_asset_id_assets"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name=op.f("fk_trading_journal_signal_id_signals"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.id"],
            name=op.f("fk_trading_journal_strategy_id_strategies"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trading_journal")),
    )
    op.create_index(
        "ix_trading_journal_entry_time",
        "trading_journal",
        [sa.literal_column("entry_time DESC")],
        unique=False,
    )

    op.execute(
        """
        CREATE FUNCTION signal_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'signal_events is append-only: % is not allowed', TG_OP;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_signal_events_append_only BEFORE UPDATE OR DELETE ON signal_events "
        "FOR EACH ROW EXECUTE FUNCTION signal_events_append_only();"
    )
    op.execute(
        "CREATE TRIGGER trg_signal_events_no_truncate BEFORE TRUNCATE ON signal_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION signal_events_append_only();"
    )
    op.create_index("ix_trading_journal_asset", "trading_journal", ["asset_id"])
    op.execute(
        "INSERT INTO scanner_state (id, desired_state, desired_updated_at, desired_updated_by, observed_state) "
        "VALUES (1, 'running', now(), 'migration', 'stopped')"
    )
    op.execute(
        "INSERT INTO risk_settings (profile, trading_capital, risk_per_trade_pct, max_open_positions, "
        "daily_loss_limit_pct, min_risk_reward, max_portfolio_exposure_pct, consecutive_loss_warning, "
        "fee_rate_pct, slippage_bps, is_active) "
        "VALUES ('default', 0, 1.0, 3, 3.0, 2.0, 50.0, 3, 0.1, 5.0, true)"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_signal_events_no_truncate ON signal_events")
    op.execute("DROP TRIGGER IF EXISTS trg_signal_events_append_only ON signal_events")
    op.execute("DROP FUNCTION IF EXISTS signal_events_append_only()")
    op.drop_index("ix_trading_journal_asset", table_name="trading_journal")
    op.drop_index("ix_trading_journal_entry_time", table_name="trading_journal")
    op.drop_table("trading_journal")
    op.drop_index("ix_signal_events_signal_occurred", table_name="signal_events")
    op.drop_table("signal_events")
    op.drop_index("ix_backtest_trades_run_entry", table_name="backtest_trades")
    op.drop_table("backtest_trades")
    op.drop_index(
        "uq_signals_open_setup",
        table_name="signals",
        postgresql_where=sa.text("state NOT IN ('COMPLETED','STOPPED','EXPIRED')"),
    )
    op.drop_index("ix_signals_state_created", table_name="signals")
    op.drop_index("ix_signals_asset_created", table_name="signals")
    op.drop_table("signals")
    op.drop_index("ix_market_snapshots_run", table_name="market_snapshots")
    op.drop_index("ix_market_snapshots_asset_captured", table_name="market_snapshots")
    op.drop_table("market_snapshots")
    op.drop_table("market_candles_forming")
    op.drop_index("ix_market_candles_open_time_brin", table_name="market_candles", postgresql_using="brin")
    op.drop_table("market_candles")
    op.drop_table("indicator_values")
    op.drop_index("ix_backtest_runs_strategy_created", table_name="backtest_runs")
    op.drop_table("backtest_runs")
    op.drop_table("strategies")
    op.drop_table("scanner_state")
    op.drop_index("ix_scanner_runs_started_at", table_name="scanner_runs")
    op.drop_table("scanner_runs")
    op.drop_index(
        "uq_risk_settings_single_active", table_name="risk_settings", postgresql_where=sa.text("is_active")
    )
    op.drop_table("risk_settings")
    op.drop_index("ix_assets_in_universe_rank", table_name="assets")
    op.drop_table("assets")
