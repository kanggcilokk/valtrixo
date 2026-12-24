"""Buy orders placed in the morning

``mode_trades.order_until`` is set for a PAPER trade that starts as an order waiting at its level, and says when the
order ends; ``mode_state.listed_at`` is the morning of a mode's newest list of orders. Both are empty for existing
rows. Downgrade marks orders that are still waiting as missed, because the older version would follow them as an
ordinary signal, and drops both columns.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mode_trades", sa.Column("order_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mode_state", sa.Column("listed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("UPDATE mode_trades SET state = 'missed' WHERE order_until IS NOT NULL AND state = 'waiting'")
    op.drop_column("mode_state", "listed_at")
    op.drop_column("mode_trades", "order_until")
