"""What the AI explained

One new table, ``ai_explanations``: every request to explain a decision, with the answer that was shown or why it
was refused. Nothing existing changes. Downgrade drops the table with its texts; no decision depends on them.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_explanations",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("subject", sa.String(80), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("answer", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint("status IN ('shown','rejected','error')", name=op.f("ck_ai_explanations_status")),
        sa.CheckConstraint(
            "(status = 'shown') = (answer IS NOT NULL)", name=op.f("ck_ai_explanations_answer")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_explanations")),
    )
    op.create_index("ix_ai_explanations_subject", "ai_explanations", ["subject", "digest"])
    op.create_index("ix_ai_explanations_created", "ai_explanations", ["created_at"])


def downgrade() -> None:
    op.drop_table("ai_explanations")
