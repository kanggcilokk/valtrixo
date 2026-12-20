"""live signals: paper tracking columns on signals, live strategy settings, Telegram alerts, engine state

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column(
        "signals", sa.Column("exit_plan", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False)
    )
    op.add_column("signals", sa.Column("position", JSONB, nullable=True))
    op.add_column("signals", sa.Column("sizing", JSONB, nullable=True))
    op.add_column("signals", sa.Column("paper_journal_id", sa.BigInteger(), nullable=True))
    op.add_column("signals", sa.Column("ai_prediction_id", sa.BigInteger(), nullable=True))
    op.add_column("signals", sa.Column("result_r", sa.Numeric(precision=10, scale=4), nullable=True))
    op.add_column("signals", sa.Column("result_pct", sa.Numeric(precision=10, scale=4), nullable=True))
    op.add_column("signals", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        op.f("fk_signals_paper_journal_id_trading_journal"),
        "signals",
        "trading_journal",
        ["paper_journal_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_signals_ai_prediction_id_ai_predictions"),
        "signals",
        "ai_predictions",
        ["ai_prediction_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "live_strategies",
        sa.Column("strategy_key", sa.String(length=40), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("exit_plan", JSONB, nullable=False),
        sa.Column("paper_trading", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("ai_second_opinion", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("alerts", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("strategy_key", name=op.f("pk_live_strategies")),
    )
    op.create_table(
        "alert_settings",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("telegram_token_encrypted", sa.Text(), nullable=True),
        sa.Column("telegram_token_hint", sa.String(length=8), nullable=True),
        sa.Column("telegram_chat_id", sa.String(length=40), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("notify_signals", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("notify_exits", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_alert_settings_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_settings")),
    )
    op.execute("INSERT INTO alert_settings (id) VALUES (1)")
    op.create_table(
        "signal_engine_state",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("last_bar_open", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("details", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_signal_engine_state_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signal_engine_state")),
    )
    op.execute("INSERT INTO signal_engine_state (id) VALUES (1)")


def downgrade() -> None:
    op.drop_table("signal_engine_state")
    op.drop_table("alert_settings")
    op.drop_table("live_strategies")
    op.drop_constraint(op.f("fk_signals_ai_prediction_id_ai_predictions"), "signals", type_="foreignkey")
    op.drop_constraint(op.f("fk_signals_paper_journal_id_trading_journal"), "signals", type_="foreignkey")
    for col in (
        "closed_at",
        "result_pct",
        "result_r",
        "ai_prediction_id",
        "paper_journal_id",
        "sizing",
        "position",
        "exit_plan",
    ):
        op.drop_column("signals", col)
