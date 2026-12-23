"""The weekly recap

Adds a switch for it to ``alert_settings`` (on by default) and lets ``notification_log`` keep messages of the kind
"weekly". Nothing existing changes. Downgrade files the recaps that were sent under "decision" and drops the switch.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _allow(kinds: str) -> None:
    name = op.f("ck_notification_log_kind")
    op.drop_constraint(name, "notification_log", type_="check")
    op.create_check_constraint(name, "notification_log", f"kind IN ({kinds})")


def upgrade() -> None:
    op.add_column(
        "alert_settings",
        sa.Column("notify_weekly", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    _allow("'signal','exit','decision','health','weekly'")


def downgrade() -> None:
    op.execute("UPDATE notification_log SET kind = 'decision' WHERE kind = 'weekly'")
    _allow("'signal','exit','decision','health'")
    op.drop_column("alert_settings", "notify_weekly")
