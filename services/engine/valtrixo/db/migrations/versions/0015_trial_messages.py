"""Messages of the trial without the market filter

Adds a switch for them to ``alert_settings`` (on by default) and lets ``notification_log`` keep messages of the kind
"trial". Nothing existing changes. Downgrade files the messages that were sent under "decision" and drops the switch;
the trial's trades stay in ``mode_trades``, where the previous release does not look at them.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _allow(kinds: str) -> None:
    name = op.f("ck_notification_log_kind")
    op.drop_constraint(name, "notification_log", type_="check")
    op.create_check_constraint(name, "notification_log", f"kind IN ({kinds})")


def upgrade() -> None:
    op.add_column(
        "alert_settings",
        sa.Column("notify_trial", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    _allow("'signal','exit','decision','health','weekly','trial'")


def downgrade() -> None:
    op.execute("UPDATE notification_log SET kind = 'decision' WHERE kind = 'trial'")
    _allow("'signal','exit','decision','health','weekly'")
    op.drop_column("alert_settings", "notify_trial")
