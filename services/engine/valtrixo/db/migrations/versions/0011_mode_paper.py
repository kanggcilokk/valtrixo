"""PAPER trades of the trading modes: mode_trades and mode_state

Two new tables; nothing that exists is changed. Downgrade drops both, and with them the PAPER results of the
modes. The decision engine's signals and the journal are not touched either way.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _list(name: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=sa.text("'[]'::jsonb"),
        nullable=False,
    )


def _time(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column:
    default = sa.text("now()") if now else None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "mode_trades",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("mode", sa.String(length=30), nullable=False),
        sa.Column("version", sa.String(length=20), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=5), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("taken", sa.Boolean(), nullable=False),
        _time("signal_at"),
        _time("first_at"),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("atr", sa.Float(), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("share", sa.Float(), nullable=False),
        sa.Column("stop_distance", sa.Float(), nullable=False),
        sa.Column("stop", sa.Float(), nullable=True),
        _list("targets"),
        _list("hits"),
        sa.Column("potential", postgresql.JSONB(astext_type=sa.Text(), none_as_null=True), nullable=True),
        _time("entry_at", nullable=True),
        sa.Column("entry_price", sa.Float(), nullable=True),
        _time("exit_at", nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("exit_reason", sa.String(length=12), nullable=True),
        sa.Column("result", sa.Float(), nullable=True),
        _list("marks"),
        _time("created_at", now=True),
        _time("updated_at", now=True),
        sa.CheckConstraint("market IN ('spot','futures')", name=op.f("ck_mode_trades_market")),
        sa.CheckConstraint("side IN ('long','short')", name=op.f("ck_mode_trades_side")),
        sa.CheckConstraint(
            "state IN ('waiting','open','closed','missed')", name=op.f("ck_mode_trades_state")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mode_trades")),
        sa.UniqueConstraint("mode", "symbol", "signal_at", name="uq_mode_trades_signal"),
    )
    op.create_index(
        "ix_mode_trades_running",
        "mode_trades",
        ["mode"],
        postgresql_where=sa.text("state IN ('waiting','open')"),
    )
    op.create_table(
        "mode_state",
        sa.Column("mode", sa.String(length=30), nullable=False),
        sa.Column("version", sa.String(length=20), nullable=False),
        _time("started_at"),
        _time("day"),
        sa.Column("strong", sa.Boolean(), nullable=True),
        sa.Column("distance_pct", sa.Float(), nullable=True),
        _time("since", nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _time("updated_at", now=True),
        sa.PrimaryKeyConstraint("mode", name=op.f("pk_mode_state")),
    )


def downgrade() -> None:
    op.drop_table("mode_state")
    op.drop_index("ix_mode_trades_running", table_name="mode_trades")
    op.drop_table("mode_trades")
