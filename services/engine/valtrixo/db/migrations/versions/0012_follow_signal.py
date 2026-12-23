"""Which signal a portfolio transaction or a journal trade follows

One optional column on ``portfolio_transactions`` and on ``trading_journal``, pointing at the PAPER trade
(``mode_trades``). Existing rows keep NULL, which means what it meant before: no signal. Downgrade drops both
columns; the transactions and trades themselves stay, only their link to a signal is lost.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("portfolio_transactions", "trading_journal")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("mode_trade_id", sa.BigInteger(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_mode_trade_id_mode_trades"),
            table,
            "mode_trades",
            ["mode_trade_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.create_index(
            f"ix_{table}_mode_trade",
            table,
            ["mode_trade_id"],
            postgresql_where=sa.text("mode_trade_id IS NOT NULL"),
        )
    op.create_check_constraint(
        op.f("ck_portfolio_transactions_mode_trade"),
        "portfolio_transactions",
        "mode_trade_id IS NULL OR kind IN ('BUY','SELL')",
    )
    op.create_check_constraint(
        op.f("ck_trading_journal_mode_trade"),
        "trading_journal",
        "mode_trade_id IS NULL OR NOT is_paper",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_trading_journal_mode_trade"), "trading_journal", type_="check")
    op.drop_constraint(op.f("ck_portfolio_transactions_mode_trade"), "portfolio_transactions", type_="check")
    for table in reversed(TABLES):
        op.drop_index(f"ix_{table}_mode_trade", table_name=table)
        op.drop_constraint(op.f(f"fk_{table}_mode_trade_id_mode_trades"), table, type_="foreignkey")
        op.drop_column(table, "mode_trade_id")
