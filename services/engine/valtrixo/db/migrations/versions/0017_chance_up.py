"""Higher or lower

``forecasts.chance_up`` holds the chance of ending above the reference price, from the models that say higher
or lower (``forecast/side.py``). It is empty for every other forecast, the existing ones included. Like the
rest of a prediction it cannot be changed afterwards. Downgrade drops the column: those chances are lost, but
the direction named and the outcome stay.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = (
    "id, model_id, symbol, reference_at, target_at, valid_until, issued_at, reference_price, q10, q50, q90, "
    "direction, uncertainty, regime, evidence"
)


def _guard(columns: str) -> str:
    """The trigger function of migration 0009, for these columns."""
    names = columns.split(", ")
    new, old = (", ".join(f"{side}.{c}" for c in names) for side in ("NEW", "OLD"))
    return f"""
        CREATE OR REPLACE FUNCTION forecasts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP <> 'UPDATE' THEN
            RAISE EXCEPTION 'forecasts are kept: % is not allowed', TG_OP;
          END IF;
          IF OLD.status <> 'open' THEN
            RAISE EXCEPTION 'forecast % is closed and cannot change', OLD.id;
          END IF;
          IF ({new}) IS DISTINCT FROM ({old}) THEN
            RAISE EXCEPTION 'the prediction of forecast % cannot change', OLD.id;
          END IF;
          RETURN NEW;
        END $$;
        """


def upgrade() -> None:
    op.add_column("forecasts", sa.Column("chance_up", sa.Float(), nullable=True))
    op.create_check_constraint(op.f("ck_forecasts_chance_up"), "forecasts", "chance_up > 0 AND chance_up < 1")
    op.execute(_guard(f"{BEFORE}, chance_up"))


def downgrade() -> None:
    op.execute(_guard(BEFORE))
    op.drop_constraint(op.f("ck_forecasts_chance_up"), "forecasts", type_="check")
    op.drop_column("forecasts", "chance_up")
