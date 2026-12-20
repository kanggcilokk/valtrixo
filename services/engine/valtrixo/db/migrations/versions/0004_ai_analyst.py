"""AI analyst: encrypted provider keys, settings and the prediction log

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "ai_provider_keys",
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("encrypted_key", sa.Text(), nullable=False),
        sa.Column("key_hint", sa.String(length=8), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider IN ('openai','anthropic')", name=op.f("ck_ai_provider_keys_provider")),
        sa.PrimaryKeyConstraint("provider", name=op.f("pk_ai_provider_keys")),
    )
    op.create_table(
        "ai_settings",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("active_provider", sa.String(length=20), nullable=True),
        sa.Column("language", sa.String(length=5), server_default=sa.text("'id'"), nullable=False),
        sa.Column("daily_request_limit", sa.Integer(), server_default=sa.text("30"), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), server_default=sa.text("4000"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_ai_settings_singleton")),
        sa.CheckConstraint(
            "active_provider IS NULL OR active_provider IN ('openai','anthropic')",
            name=op.f("ck_ai_settings_provider"),
        ),
        sa.CheckConstraint("language IN ('id','en')", name=op.f("ck_ai_settings_language")),
        sa.CheckConstraint("daily_request_limit BETWEEN 1 AND 1000", name=op.f("ck_ai_settings_daily_limit")),
        sa.CheckConstraint("max_output_tokens BETWEEN 256 AND 32000", name=op.f("ck_ai_settings_max_tokens")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_settings")),
    )
    op.execute("INSERT INTO ai_settings (id) VALUES (1)")
    op.create_table(
        "ai_predictions",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=True),
        sa.Column("data_as_of", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price_at_request", sa.Numeric(), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("action", sa.String(length=4), nullable=True),
        sa.Column("confidence", sa.SmallInteger(), nullable=True),
        sa.Column("entry", sa.Numeric(), nullable=True),
        sa.Column("stop_loss", sa.Numeric(), nullable=True),
        sa.Column("take_profits", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("max_hold_hours", sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("reasons", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("risks", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("invalidation", sa.Text(), nullable=True),
        sa.Column("check_reasons", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("check_warnings", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("sizing", JSONB, nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("context_digest", sa.String(length=64), nullable=True),
        sa.Column("outcome", sa.String(length=15), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome_return_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("mfe_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("mae_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.CheckConstraint(
            "status IN ('accepted','rejected','wait','error')", name=op.f("ck_ai_predictions_status")
        ),
        sa.CheckConstraint(
            "action IS NULL OR action IN ('BUY','WAIT')", name=op.f("ck_ai_predictions_action")
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_ai_predictions_asset_id_assets"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_predictions")),
    )
    op.create_index("ix_ai_predictions_created", "ai_predictions", [sa.literal_column("created_at DESC")])
    op.create_index("ix_ai_predictions_outcome_status", "ai_predictions", ["outcome", "status"])


def downgrade() -> None:
    op.drop_index("ix_ai_predictions_outcome_status", table_name="ai_predictions")
    op.drop_index("ix_ai_predictions_created", table_name="ai_predictions")
    op.drop_table("ai_predictions")
    op.drop_table("ai_settings")
    op.drop_table("ai_provider_keys")
