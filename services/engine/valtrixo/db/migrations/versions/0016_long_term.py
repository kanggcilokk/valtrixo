"""Coins held for the long term

``portfolio_assets.purpose`` says what a coin is held for: short, long or keep. Empty for the coins there are, which
keep the advice they had until the owner chooses. ``coin_days`` holds one row of fundamentals per coin and day,
``coin_sources`` which coins were asked for. Nothing existing changes. Downgrade drops the column and both tables: the
choices are lost, the fundamentals are downloaded again.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("portfolio_assets", sa.Column("purpose", sa.String(length=5), nullable=True))
    op.create_check_constraint(
        op.f("ck_portfolio_assets_purpose"), "portfolio_assets", "purpose IN ('short','long','keep')"
    )
    op.create_table(
        "coin_days",
        sa.Column("asset", sa.String(length=20), nullable=False),
        sa.Column("day", sa.DateTime(timezone=True), nullable=False),
        sa.Column("price", sa.Float(), nullable=True),
        sa.Column("market_cap", sa.Float(), nullable=True),
        sa.Column("mvrv", sa.Float(), nullable=True),
        sa.Column("active_addresses", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("asset", "day", name=op.f("pk_coin_days")),
    )
    op.create_table(
        "coin_sources",
        sa.Column("asset", sa.String(length=20), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("asset", name=op.f("pk_coin_sources")),
    )


def downgrade() -> None:
    op.drop_table("coin_sources")
    op.drop_table("coin_days")
    op.drop_constraint(op.f("ck_portfolio_assets_purpose"), "portfolio_assets", type_="check")
    op.drop_column("portfolio_assets", "purpose")
