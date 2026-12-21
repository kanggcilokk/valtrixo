"""portfolio: owner-recorded Spot transactions with audit history, tracked assets

  * portfolio_assets: coins in the Spot portfolio; tracking off stops personal HOLD/SELL advice;
  * portfolio_transactions: BUY, SELL, DEPOSIT and WITHDRAW recorded by the owner, never deleted (reversed);
  * portfolio_transaction_audit: create, edit and reverse with the row before and after; append-only.

Downgrade drops the three tables and their data: migrate.sh takes a backup first.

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
        "portfolio_assets",
        sa.Column("asset", sa.String(length=20), nullable=False),
        sa.Column("tracked", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("invalidation_price", sa.Numeric(), nullable=True),
        sa.Column("tracked_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("asset ~ '^[A-Z0-9]{1,20}$'", name=op.f("ck_portfolio_assets_asset_code")),
        sa.CheckConstraint(
            "invalidation_price IS NULL OR invalidation_price > 0",
            name=op.f("ck_portfolio_assets_invalidation_positive"),
        ),
        sa.PrimaryKeyConstraint("asset", name=op.f("pk_portfolio_assets")),
    )
    op.create_table(
        "portfolio_transactions",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("asset", sa.String(length=20), nullable=False),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("price", sa.Numeric(), nullable=True),
        sa.Column("fee", sa.Numeric(), server_default=sa.text("0"), nullable=False),
        sa.Column("fee_asset", sa.String(length=20), nullable=True),
        sa.Column("fee_usdt", sa.Numeric(), nullable=True),
        sa.Column("fee_usdt_source", sa.String(length=8), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=10), server_default=sa.text("'active'"), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverse_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(kind IN ('BUY','SELL') AND price > 0) OR (kind IN ('DEPOSIT','WITHDRAW') AND price IS NULL)",
            name=op.f("ck_portfolio_transactions_price"),
        ),
        sa.CheckConstraint(
            "(kind IN ('DEPOSIT','WITHDRAW')) = (asset = 'USDT')",
            name=op.f("ck_portfolio_transactions_cash_is_usdt"),
        ),
        sa.CheckConstraint(
            "(status = 'reversed') = (reversed_at IS NOT NULL)",
            name=op.f("ck_portfolio_transactions_reversed_complete"),
        ),
        sa.CheckConstraint("asset ~ '^[A-Z0-9]{1,20}$'", name=op.f("ck_portfolio_transactions_asset_code")),
        sa.CheckConstraint(
            "fee_usdt_source IS NULL OR fee_usdt_source IN ('usdt','coin','auto','manual')",
            name=op.f("ck_portfolio_transactions_fee_usdt_source"),
        ),
        sa.CheckConstraint(
            "kind IN ('BUY','SELL','DEPOSIT','WITHDRAW')", name=op.f("ck_portfolio_transactions_kind")
        ),
        sa.CheckConstraint("status IN ('active','reversed')", name=op.f("ck_portfolio_transactions_status")),
        sa.CheckConstraint(
            "fee = 0 OR fee_asset IS NOT NULL", name=op.f("ck_portfolio_transactions_fee_asset_given")
        ),
        sa.CheckConstraint("fee >= 0", name=op.f("ck_portfolio_transactions_fee_non_negative")),
        sa.CheckConstraint(
            "fee_usdt IS NULL OR fee_usdt >= 0", name=op.f("ck_portfolio_transactions_fee_usdt_non_negative")
        ),
        sa.CheckConstraint("quantity > 0", name=op.f("ck_portfolio_transactions_quantity_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portfolio_transactions")),
    )
    op.create_index(
        "ix_portfolio_transactions_asset_time",
        "portfolio_transactions",
        ["asset", "executed_at"],
        unique=False,
    )
    op.create_index("ix_portfolio_transactions_time", "portfolio_transactions", ["executed_at"], unique=False)
    op.create_table(
        "portfolio_transaction_audit",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("transaction_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(length=10), nullable=False),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "action IN ('create','edit','reverse')", name=op.f("ck_portfolio_transaction_audit_action")
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["portfolio_transactions.id"],
            name=op.f("fk_portfolio_transaction_audit_transaction_id_portfolio_transactions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portfolio_transaction_audit")),
    )
    op.create_index(
        "ix_portfolio_transaction_audit_tx",
        "portfolio_transaction_audit",
        ["transaction_id", "at"],
        unique=False,
    )
    op.execute(
        """
        CREATE FUNCTION portfolio_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'portfolio_transaction_audit is append-only: % is not allowed', TG_OP;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_portfolio_audit_append_only BEFORE UPDATE OR DELETE ON portfolio_transaction_audit "
        "FOR EACH ROW EXECUTE FUNCTION portfolio_audit_append_only();"
    )
    op.execute(
        "CREATE TRIGGER trg_portfolio_audit_no_truncate BEFORE TRUNCATE ON portfolio_transaction_audit "
        "FOR EACH STATEMENT EXECUTE FUNCTION portfolio_audit_append_only();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_portfolio_audit_no_truncate ON portfolio_transaction_audit")
    op.execute("DROP TRIGGER IF EXISTS trg_portfolio_audit_append_only ON portfolio_transaction_audit")
    op.execute("DROP FUNCTION IF EXISTS portfolio_audit_append_only()")
    op.drop_index("ix_portfolio_transaction_audit_tx", table_name="portfolio_transaction_audit")
    op.drop_table("portfolio_transaction_audit")
    op.drop_index("ix_portfolio_transactions_time", table_name="portfolio_transactions")
    op.drop_index("ix_portfolio_transactions_asset_time", table_name="portfolio_transactions")
    op.drop_table("portfolio_transactions")
    op.drop_table("portfolio_assets")
