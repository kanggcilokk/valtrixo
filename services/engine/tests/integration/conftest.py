"""Integration fixtures: a real PostgreSQL database migrated with Alembic.

Set TEST_DATABASE_URL to point at a disposable database (default: local valtrixo_test). Tests that need
the database are skipped when it is unreachable.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings
from valtrixo.db.session import create_engine, session_factory

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://valtrixo:valtrixo@localhost:5432/valtrixo_test"
)
ENGINE_ROOT = Path(__file__).resolve().parents[2]


def _db_reachable() -> bool:
    async def probe() -> bool:
        engine = create_engine(Settings(DATABASE_URL=TEST_DATABASE_URL))
        try:
            async with engine.connect() as conn:
                await conn.execute(text("select 1"))
            return True
        except Exception:
            return False
        finally:
            await engine.dispose()

    return asyncio.run(probe())


@pytest.fixture(scope="session")
def migrated_db() -> str:
    if not _db_reachable():
        pytest.skip(f"PostgreSQL not reachable at {TEST_DATABASE_URL}")
    cfg = Config(str(ENGINE_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    return TEST_DATABASE_URL


async def clean(engine: AsyncEngine) -> None:
    """An empty database, as every test starts with."""
    async with engine.begin() as conn:
        # signal_events is append-only: its triggers are switched off only for this cleanup.
        await conn.execute(text("ALTER TABLE signal_events DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM signal_events"))
        await conn.execute(text("ALTER TABLE signal_events ENABLE TRIGGER USER"))
        await conn.execute(text("ALTER TABLE portfolio_transaction_audit DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM portfolio_transaction_audit"))
        await conn.execute(text("ALTER TABLE portfolio_transaction_audit ENABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM portfolio_transactions"))
        await conn.execute(text("DELETE FROM portfolio_assets"))
        await conn.execute(text("DELETE FROM trading_journal"))
        await conn.execute(text("ALTER TABLE decision_events DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM decision_events"))
        await conn.execute(text("ALTER TABLE decision_events ENABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM asset_decisions"))
        await conn.execute(text("DELETE FROM notification_log"))
        await conn.execute(text("DELETE FROM setup_records"))
        await conn.execute(text("DELETE FROM coin_days"))
        await conn.execute(text("DELETE FROM coin_sources"))
        await conn.execute(text("DELETE FROM signals"))
        await conn.execute(text("DELETE FROM live_strategies"))
        await conn.execute(text("DELETE FROM futures_symbols"))
        await conn.execute(
            text(
                "UPDATE alert_settings SET telegram_token_encrypted=NULL, telegram_token_hint=NULL, "
                "telegram_chat_id=NULL, enabled=false, notify_signals=true, notify_exits=true, "
                "notify_decisions=true, notify_weekly=true, notify_trial=true, notify_high=true, "
                "notify_chance=true, notify_watch=true"
            )
        )
        await conn.execute(
            text(
                "UPDATE signal_engine_state SET last_bar_open=NULL, last_run_at=NULL, last_error=NULL, "
                "details='{}'::jsonb"
            )
        )
        await conn.execute(text("DELETE FROM market_snapshots"))
        await conn.execute(text("DELETE FROM scanner_runs"))
        await conn.execute(text("DELETE FROM market_candles_forming"))
        await conn.execute(text("DELETE FROM trading_journal"))
        await conn.execute(text("DELETE FROM backtest_runs"))
        await conn.execute(text("DELETE FROM ai_predictions"))
        await conn.execute(text("DELETE FROM ai_provider_keys"))
        await conn.execute(
            text(
                "UPDATE risk_settings SET trading_capital=0, risk_per_trade_pct=1, max_open_positions=3, "
                "daily_loss_limit_pct=3, min_risk_reward=2, max_portfolio_exposure_pct=50, "
                "consecutive_loss_warning=3, fee_rate_pct=0.1, slippage_bps=5 WHERE is_active"
            )
        )
        await conn.execute(
            text("UPDATE ai_settings SET active_provider=NULL, language='id', daily_request_limit=30")
        )
        await conn.execute(text("DELETE FROM strategies WHERE id NOT IN (SELECT strategy_id FROM signals)"))
        await conn.execute(text("TRUNCATE market_candles"))  # DELETE would leave bloat that skews size checks
        await conn.execute(text("TRUNCATE futures_candles, futures_metrics"))
        await conn.execute(text("DELETE FROM opportunity_categories"))
        await conn.execute(text("DELETE FROM watchlist_items"))
        await conn.execute(text("DELETE FROM category_state"))
        await conn.execute(text("ALTER TABLE opportunity_events DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM opportunity_events"))
        await conn.execute(text("ALTER TABLE opportunity_events ENABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM opportunities"))
        await conn.execute(text("DELETE FROM market_regimes"))
        await conn.execute(text("DELETE FROM opportunity_state"))
        await conn.execute(text("DELETE FROM strategy_permits"))
        await conn.execute(text("DELETE FROM mode_trades"))  # transactions and trades may point at them
        await conn.execute(text("DELETE FROM mode_state"))
        await conn.execute(text("ALTER TABLE forecasts DISABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM forecasts"))
        await conn.execute(text("ALTER TABLE forecasts ENABLE TRIGGER USER"))
        await conn.execute(text("DELETE FROM forecast_models"))
        await conn.execute(text("DELETE FROM assets"))
        await conn.execute(
            text(
                "UPDATE scanner_state SET desired_state='running', observed_state='stopped', "
                "heartbeat_at=NULL"
            )
        )


@pytest.fixture
async def sessions(migrated_db: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(Settings(DATABASE_URL=migrated_db))
    await clean(engine)
    yield session_factory(engine)
    await engine.dispose()
