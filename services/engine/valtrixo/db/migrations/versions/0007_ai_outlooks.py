"""ai outlooks: the AI's bullish / bearish / sideways read of a chart, and what the price did afterwards

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_outlooks",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=True),
        sa.Column("timeframe", sa.String(length=4), nullable=False),
        sa.Column("horizon_hours", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("data_as_of", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price_at_request", sa.Numeric(), nullable=True),
        sa.Column("band_pct", sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column("status", sa.String(length=5), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=True),
        sa.Column("confidence", sa.SmallInteger(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column(
            "reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "risks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "support_levels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "resistance_levels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("invalidation_price", sa.Numeric(), nullable=True),
        sa.Column("invalidation", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("context_digest", sa.String(length=64), nullable=True),
        sa.Column("outcome", sa.String(length=8), nullable=True),
        sa.Column("correct", sa.Boolean(), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome_return_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("max_up_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("max_down_pct", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.CheckConstraint(
            "direction IS NULL OR direction IN ('bullish','bearish','sideways')",
            name=op.f("ck_ai_outlooks_direction"),
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('open','up','down','flat','no_data')",
            name=op.f("ck_ai_outlooks_outcome"),
        ),
        sa.CheckConstraint("status IN ('ok','error')", name=op.f("ck_ai_outlooks_status")),
        sa.CheckConstraint("timeframe IN ('15m','1h','4h','1d')", name=op.f("ck_ai_outlooks_timeframe")),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_ai_outlooks_asset_id_assets"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_outlooks")),
    )
    op.create_index(
        "ix_ai_outlooks_created", "ai_outlooks", [sa.literal_column("created_at DESC")], unique=False
    )
    op.create_index("ix_ai_outlooks_outcome", "ai_outlooks", ["outcome"], unique=False)
    op.create_index(
        "ix_ai_outlooks_symbol_created",
        "ai_outlooks",
        ["symbol", sa.literal_column("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ai_outlooks_symbol_created", table_name="ai_outlooks")
    op.drop_index("ix_ai_outlooks_outcome", table_name="ai_outlooks")
    op.drop_index("ix_ai_outlooks_created", table_name="ai_outlooks")
    op.drop_table("ai_outlooks")
