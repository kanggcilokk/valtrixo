"""forecasts: model registry, issued forecasts and their outcomes

  * forecast_models: one row per model, version, market and horizon; at most one active per market and horizon;
  * forecasts: quantiles of the return from a reference price, and later what happened. A trigger refuses to
    change a stored prediction, to change a scored row, and to delete.

Additive: no existing table changes. Downgrade drops both tables with their data: migrate.sh takes a backup
first.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "forecast_models",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("version", sa.String(length=40), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("horizon", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "features",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("data_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("validation", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("horizon IN ('1H','4H','24H','3D','7D')", name=op.f("ck_forecast_models_horizon")),
        sa.CheckConstraint("market IN ('spot','futures')", name=op.f("ck_forecast_models_market")),
        sa.CheckConstraint(
            "status IN ('baseline','candidate','active','retired')", name=op.f("ck_forecast_models_status")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_models")),
        sa.UniqueConstraint("key", "version", "market", "horizon", name="uq_forecast_models_identity"),
    )
    op.create_index(
        "uq_forecast_models_one_active",
        "forecast_models",
        ["market", "horizon"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "forecasts",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=30), nullable=False),
        sa.Column("reference_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("reference_price", sa.Numeric(), nullable=False),
        sa.Column("q10", sa.Float(), nullable=False),
        sa.Column("q50", sa.Float(), nullable=False),
        sa.Column("q90", sa.Float(), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("uncertainty", sa.String(length=6), nullable=False),
        sa.Column("regime", sa.String(length=10), nullable=True),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.String(length=8), server_default=sa.text("'open'"), nullable=False),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actual_price", sa.Numeric(), nullable=True),
        sa.Column("actual_return", sa.Float(), nullable=True),
        sa.Column("in_range", sa.Boolean(), nullable=True),
        sa.Column("direction_correct", sa.Boolean(), nullable=True),
        sa.Column("pinball", sa.Float(), nullable=True),
        sa.CheckConstraint(
            "(status = 'scored') = (actual_price IS NOT NULL AND actual_return IS NOT NULL AND in_range IS NOT NULL AND pinball IS NOT NULL)",
            name=op.f("ck_forecasts_scored_complete"),
        ),
        sa.CheckConstraint(
            "direction IN ('BULLISH','BEARISH','NEUTRAL')", name=op.f("ck_forecasts_direction")
        ),
        sa.CheckConstraint("status IN ('open','scored','no_data')", name=op.f("ck_forecasts_status")),
        sa.CheckConstraint("uncertainty IN ('low','normal','high')", name=op.f("ck_forecasts_uncertainty")),
        sa.CheckConstraint("q10 <= q50 AND q50 <= q90", name=op.f("ck_forecasts_quantile_order")),
        sa.CheckConstraint("reference_price > 0", name=op.f("ck_forecasts_reference_positive")),
        sa.CheckConstraint(
            "target_at > reference_at AND issued_at >= reference_at", name=op.f("ck_forecasts_time_order")
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["forecast_models.id"],
            name=op.f("fk_forecasts_model_id_forecast_models"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecasts")),
        sa.UniqueConstraint("symbol", "model_id", "reference_at", name="uq_forecasts_symbol_model_reference"),
    )
    op.create_index(
        "ix_forecasts_open",
        "forecasts",
        ["target_at"],
        unique=False,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index("ix_forecasts_reference", "forecasts", ["reference_at"], unique=False)
    op.execute(
        """
        CREATE FUNCTION forecasts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP <> 'UPDATE' THEN
            RAISE EXCEPTION 'forecasts are kept: % is not allowed', TG_OP;
          END IF;
          IF OLD.status <> 'open' THEN
            RAISE EXCEPTION 'forecast % is closed and cannot change', OLD.id;
          END IF;
          IF (NEW.id, NEW.model_id, NEW.symbol, NEW.reference_at, NEW.target_at, NEW.valid_until, NEW.issued_at,
              NEW.reference_price, NEW.q10, NEW.q50, NEW.q90, NEW.direction, NEW.uncertainty, NEW.regime,
              NEW.evidence)
             IS DISTINCT FROM
             (OLD.id, OLD.model_id, OLD.symbol, OLD.reference_at, OLD.target_at, OLD.valid_until, OLD.issued_at,
              OLD.reference_price, OLD.q10, OLD.q50, OLD.q90, OLD.direction, OLD.uncertainty, OLD.regime,
              OLD.evidence) THEN
            RAISE EXCEPTION 'the prediction of forecast % cannot change', OLD.id;
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_forecasts_guard BEFORE UPDATE OR DELETE ON forecasts "
        "FOR EACH ROW EXECUTE FUNCTION forecasts_guard();"
    )
    op.execute(
        "CREATE TRIGGER trg_forecasts_no_truncate BEFORE TRUNCATE ON forecasts "
        "FOR EACH STATEMENT EXECUTE FUNCTION forecasts_guard();"
    )


def downgrade() -> None:
    op.drop_index("ix_forecasts_reference", table_name="forecasts")
    op.drop_index("ix_forecasts_open", table_name="forecasts", postgresql_where=sa.text("status = 'open'"))
    op.drop_table("forecasts")
    op.drop_index(
        "uq_forecast_models_one_active",
        table_name="forecast_models",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("forecast_models")
    op.execute("DROP FUNCTION IF EXISTS forecasts_guard()")
