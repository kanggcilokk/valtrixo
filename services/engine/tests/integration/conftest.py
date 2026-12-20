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
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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


@pytest.fixture
async def sessions(migrated_db: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(Settings(DATABASE_URL=migrated_db))
    async with engine.begin() as conn:
        # signal_events is append-only (TRUNCATE is blocked by trigger); market tests never write to it.
        await conn.execute(text("DELETE FROM market_snapshots"))
        await conn.execute(text("DELETE FROM scanner_runs"))
        await conn.execute(text("DELETE FROM market_candles_forming"))
        await conn.execute(text("DELETE FROM market_candles"))
        await conn.execute(text("DELETE FROM assets"))
        await conn.execute(
            text(
                "UPDATE scanner_state SET desired_state='running', observed_state='stopped', "
                "heartbeat_at=NULL"
            )
        )
    yield session_factory(engine)
    await engine.dispose()
