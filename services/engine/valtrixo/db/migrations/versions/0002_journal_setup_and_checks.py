"""journal: setup label, exit completeness, long-only stop, non-negative fees, exit-time index

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("trading_journal", sa.Column("setup", sa.String(length=80), nullable=True))
    op.create_check_constraint(
        op.f("ck_trading_journal_exit_complete"),
        "trading_journal",
        "(exit_time IS NULL) = (exit_price IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_trading_journal_stop_below_entry"),
        "trading_journal",
        "stop_loss IS NULL OR stop_loss < entry_price",
    )
    op.create_check_constraint(op.f("ck_trading_journal_fees"), "trading_journal", "fees >= 0")
    op.create_index("ix_trading_journal_exit_time", "trading_journal", ["exit_time"])


def downgrade() -> None:
    op.drop_index("ix_trading_journal_exit_time", table_name="trading_journal")
    op.drop_constraint(op.f("ck_trading_journal_fees"), "trading_journal", type_="check")
    op.drop_constraint(op.f("ck_trading_journal_stop_below_entry"), "trading_journal", type_="check")
    op.drop_constraint(op.f("ck_trading_journal_exit_complete"), "trading_journal", type_="check")
    op.drop_column("trading_journal", "setup")
