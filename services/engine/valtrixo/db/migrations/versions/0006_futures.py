"""futures: long and short signals, leverage and funding in the journal, futures risk settings, contracts

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # journal: market, side, leverage, funding; the stop must sit on the losing side of the entry
    op.add_column(
        "trading_journal", sa.Column("market", sa.String(8), server_default=sa.text("'spot'"), nullable=False)
    )
    op.add_column(
        "trading_journal", sa.Column("side", sa.String(5), server_default=sa.text("'long'"), nullable=False)
    )
    op.add_column("trading_journal", sa.Column("leverage", sa.SmallInteger(), nullable=True))
    op.add_column(
        "trading_journal", sa.Column("funding", sa.Numeric(), server_default=sa.text("0"), nullable=False)
    )
    op.drop_constraint(op.f("ck_trading_journal_stop_below_entry"), "trading_journal", type_="check")
    op.create_check_constraint(
        op.f("ck_trading_journal_stop_side"),
        "trading_journal",
        "stop_loss IS NULL OR (side = 'long' AND stop_loss < entry_price) "
        "OR (side = 'short' AND stop_loss > entry_price)",
    )
    op.create_check_constraint(
        op.f("ck_trading_journal_market"), "trading_journal", "market IN ('spot','futures')"
    )
    op.create_check_constraint(op.f("ck_trading_journal_side"), "trading_journal", "side IN ('long','short')")
    op.create_check_constraint(
        op.f("ck_trading_journal_short_futures_only"),
        "trading_journal",
        "side = 'long' OR market = 'futures'",
    )
    op.create_check_constraint(
        op.f("ck_trading_journal_leverage"),
        "trading_journal",
        "leverage IS NULL OR (market = 'futures' AND leverage BETWEEN 1 AND 125)",
    )

    # risk settings for futures
    op.add_column(
        "risk_settings",
        sa.Column("futures_fee_rate_pct", sa.Numeric(6, 4), server_default=sa.text("0.05"), nullable=False),
    )
    op.add_column(
        "risk_settings",
        sa.Column("futures_maker_fee_pct", sa.Numeric(6, 4), server_default=sa.text("0.02"), nullable=False),
    )
    op.add_column(
        "risk_settings",
        sa.Column("max_leverage", sa.SmallInteger(), server_default=sa.text("3"), nullable=False),
    )
    op.add_column(
        "risk_settings",
        sa.Column("maintenance_margin_pct", sa.Numeric(6, 3), server_default=sa.text("1.0"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_risk_settings_futures_costs"),
        "risk_settings",
        "futures_fee_rate_pct >= 0 AND futures_maker_fee_pct >= 0 AND maintenance_margin_pct >= 0 "
        "AND maintenance_margin_pct < 50",
    )
    op.create_check_constraint(
        op.f("ck_risk_settings_max_leverage"), "risk_settings", "max_leverage BETWEEN 1 AND 125"
    )

    # signals and live strategies: market and side
    op.add_column(
        "signals", sa.Column("market", sa.String(8), server_default=sa.text("'spot'"), nullable=False)
    )
    op.add_column(
        "signals", sa.Column("side", sa.String(5), server_default=sa.text("'long'"), nullable=False)
    )
    op.create_check_constraint(op.f("ck_signals_market"), "signals", "market IN ('spot','futures')")
    op.create_check_constraint(op.f("ck_signals_side"), "signals", "side IN ('long','short')")
    op.add_column(
        "live_strategies", sa.Column("market", sa.String(8), server_default=sa.text("'spot'"), nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_live_strategies_market"), "live_strategies", "market IN ('spot','futures')"
    )

    # backtest trades can be short (futures backtests)
    op.alter_column("backtest_trades", "side", type_=sa.String(5), existing_nullable=False)
    op.drop_constraint(op.f("ck_backtest_trades_side"), "backtest_trades", type_="check")
    op.create_check_constraint(op.f("ck_backtest_trades_side"), "backtest_trades", "side IN ('LONG','SHORT')")

    op.create_table(
        "futures_symbols",
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("step_size", sa.Numeric(), nullable=True),
        sa.Column("min_qty", sa.Numeric(), nullable=True),
        sa.Column("min_notional", sa.Numeric(), nullable=True),
        sa.Column("tick_size", sa.Numeric(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("symbol", name=op.f("pk_futures_symbols")),
    )


def downgrade() -> None:
    op.drop_table("futures_symbols")
    op.execute("DELETE FROM backtest_trades WHERE side = 'SHORT'")
    op.drop_constraint(op.f("ck_backtest_trades_side"), "backtest_trades", type_="check")
    op.alter_column("backtest_trades", "side", type_=sa.String(4), existing_nullable=False)
    op.create_check_constraint(op.f("ck_backtest_trades_side"), "backtest_trades", "side IN ('LONG')")
    op.drop_constraint(op.f("ck_live_strategies_market"), "live_strategies", type_="check")
    op.drop_column("live_strategies", "market")
    op.drop_constraint(op.f("ck_signals_side"), "signals", type_="check")
    op.drop_constraint(op.f("ck_signals_market"), "signals", type_="check")
    op.drop_column("signals", "side")
    op.drop_column("signals", "market")
    op.drop_constraint(op.f("ck_risk_settings_max_leverage"), "risk_settings", type_="check")
    op.drop_constraint(op.f("ck_risk_settings_futures_costs"), "risk_settings", type_="check")
    for col in ("maintenance_margin_pct", "max_leverage", "futures_maker_fee_pct", "futures_fee_rate_pct"):
        op.drop_column("risk_settings", col)
    # Short journal trades cannot exist in the old schema; they are removed on downgrade.
    op.execute("DELETE FROM trading_journal WHERE side = 'short'")
    for name in ("leverage", "short_futures_only", "side", "market", "stop_side"):
        op.drop_constraint(op.f(f"ck_trading_journal_{name}"), "trading_journal", type_="check")
    op.create_check_constraint(
        op.f("ck_trading_journal_stop_below_entry"),
        "trading_journal",
        "stop_loss IS NULL OR stop_loss < entry_price",
    )
    for col in ("funding", "leverage", "side", "market"):
        op.drop_column("trading_journal", col)
