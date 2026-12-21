"""futures data: own universe, candles and metrics

  * futures_symbols gains the futures universe: rank, 24h volume, spread, listing date, exclusion reason;
  * futures_candles: closed 15m, 1h, 4h and 1d USDT-M perpetual candles (futures signals read only these);
  * futures_metrics: mark and index price, basis, funding rate and open interest snapshots.

Additive: no existing column changes. Downgrade drops the two tables (data re-downloaded from Binance) and
the new futures_symbols columns.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "futures_candles",
        sa.Column("symbol", sa.String(length=30), nullable=False),
        sa.Column("timeframe", sa.String(length=3), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("close_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.Numeric(), nullable=False),
        sa.Column("quote_volume", sa.Numeric(), nullable=False),
        sa.Column("trades", sa.Integer(), nullable=False),
        sa.Column("taker_buy_base", sa.Numeric(), nullable=False),
        sa.Column("taker_buy_quote", sa.Numeric(), nullable=False),
        sa.Column("stored_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("timeframe IN ('15m','1h','4h','1d')", name=op.f("ck_futures_candles_timeframe")),
        sa.CheckConstraint(
            "low <= high AND open > 0 AND close > 0 AND low > 0", name=op.f("ck_futures_candles_ohlc")
        ),
        sa.CheckConstraint(
            "volume >= 0 AND quote_volume >= 0 AND trades >= 0", name=op.f("ck_futures_candles_volume")
        ),
        sa.PrimaryKeyConstraint("symbol", "timeframe", "open_time", name=op.f("pk_futures_candles")),
    )
    op.create_index("ix_futures_candles_tf_time", "futures_candles", ["timeframe", "open_time"], unique=False)
    op.create_table(
        "futures_metrics",
        sa.Column("symbol", sa.String(length=30), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mark_price", sa.Numeric(), nullable=False),
        sa.Column("index_price", sa.Numeric(), nullable=True),
        sa.Column("basis_bps", sa.Numeric(), nullable=True),
        sa.Column("funding_rate", sa.Numeric(), nullable=True),
        sa.Column("next_funding_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("open_interest", sa.Numeric(), nullable=True),
        sa.Column("open_interest_usdt", sa.Numeric(), nullable=True),
        sa.CheckConstraint("mark_price > 0", name=op.f("ck_futures_metrics_mark_positive")),
        sa.PrimaryKeyConstraint("symbol", "captured_at", name=op.f("pk_futures_metrics")),
    )
    op.create_index("ix_futures_metrics_time", "futures_metrics", ["captured_at"], unique=False)
    op.add_column("futures_symbols", sa.Column("base_asset", sa.String(length=20), nullable=True))
    op.add_column("futures_symbols", sa.Column("onboard_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "futures_symbols",
        sa.Column("in_universe", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("futures_symbols", sa.Column("universe_rank", sa.SmallInteger(), nullable=True))
    op.add_column("futures_symbols", sa.Column("exclusion_reason", sa.String(length=40), nullable=True))
    op.add_column("futures_symbols", sa.Column("last_price", sa.Numeric(), nullable=True))
    op.add_column("futures_symbols", sa.Column("price_change_pct", sa.Numeric(), nullable=True))
    op.add_column("futures_symbols", sa.Column("quote_volume_24h", sa.Numeric(), nullable=True))
    op.add_column("futures_symbols", sa.Column("spread_bps", sa.Numeric(), nullable=True))
    op.add_column(
        "futures_symbols", sa.Column("universe_updated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_futures_symbols_universe", "futures_symbols", ["in_universe", "universe_rank"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_futures_symbols_universe", table_name="futures_symbols")
    op.drop_column("futures_symbols", "universe_updated_at")
    op.drop_column("futures_symbols", "spread_bps")
    op.drop_column("futures_symbols", "quote_volume_24h")
    op.drop_column("futures_symbols", "price_change_pct")
    op.drop_column("futures_symbols", "last_price")
    op.drop_column("futures_symbols", "exclusion_reason")
    op.drop_column("futures_symbols", "universe_rank")
    op.drop_column("futures_symbols", "in_universe")
    op.drop_column("futures_symbols", "onboard_at")
    op.drop_column("futures_symbols", "base_asset")
    op.drop_index("ix_futures_metrics_time", table_name="futures_metrics")
    op.drop_table("futures_metrics")
    op.drop_index("ix_futures_candles_tf_time", table_name="futures_candles")
    op.drop_table("futures_candles")
