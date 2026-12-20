"""backtests: job progress and report columns, queue index, symbol on trades with an optional asset link

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "backtest_runs", sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.add_column("backtest_runs", sa.Column("progress", sa.String(length=200), nullable=True))
    op.add_column("backtest_runs", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_backtest_runs_status_created", "backtest_runs", ["status", "created_at"])

    op.add_column("backtest_trades", sa.Column("symbol", sa.String(length=20), nullable=True))
    op.execute(
        "UPDATE backtest_trades t SET symbol = a.symbol FROM assets a WHERE a.id = t.asset_id AND t.symbol IS NULL"
    )
    op.alter_column("backtest_trades", "symbol", nullable=False)
    op.alter_column("backtest_trades", "asset_id", nullable=True)
    op.drop_constraint(op.f("fk_backtest_trades_asset_id_assets"), "backtest_trades", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_backtest_trades_asset_id_assets"),
        "backtest_trades",
        "assets",
        ["asset_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_backtest_trades_asset_id_assets"), "backtest_trades", type_="foreignkey")
    op.execute("DELETE FROM backtest_trades WHERE asset_id IS NULL")
    op.create_foreign_key(
        op.f("fk_backtest_trades_asset_id_assets"),
        "backtest_trades",
        "assets",
        ["asset_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.alter_column("backtest_trades", "asset_id", nullable=False)
    op.drop_column("backtest_trades", "symbol")
    op.drop_index("ix_backtest_runs_status_created", table_name="backtest_runs")
    op.drop_column("backtest_runs", "started_at")
    op.drop_column("backtest_runs", "progress")
    op.drop_column("backtest_runs", "report")
