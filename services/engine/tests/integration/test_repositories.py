from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import T0, D, candle
from valtrixo.core.models import CandleSource, SymbolInfo
from valtrixo.core.timeframes import Timeframe
from valtrixo.db import repositories as repo

pytestmark = pytest.mark.integration
M = 60_000
BTC = SymbolInfo("BTCUSDT", "BTC", "USDT", "TRADING", True, D("0.01"), D("0.00001"), D("0.00001"), D(5), 8, 8)


async def setup_asset(sessions: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with sessions() as s, s.begin():
        return await repo.upsert_assets(s, [BTC])


async def test_upsert_is_idempotent_and_native_beats_aggregated(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    ids = await setup_asset(sessions)
    five = candle(T0, tf=Timeframe.M5, source=CandleSource.AGGREGATED)
    async with sessions() as s, s.begin():
        assert await repo.upsert_closed_candles(s, [five], ids) == 1
        assert await repo.upsert_closed_candles(s, [five], ids) == 0  # identical: no write
        native = replace(five, trades=99, source=CandleSource.REST)
        assert await repo.upsert_closed_candles(s, [native], ids) == 1  # native replaces aggregated
        assert await repo.upsert_closed_candles(s, [replace(five, trades=7)], ids) == 0  # never the reverse
    async with sessions() as s:
        stored = await repo.get_closed_candles(s, "BTCUSDT", Timeframe.M5)
    assert len(stored) == 1 and stored[0].trades == 99 and stored[0].source is CandleSource.REST
    assert stored[0].open == D(100) and stored[0].close_time == T0 + 5 * M - 1


async def test_forming_candles_never_enter_closed_table(sessions: async_sessionmaker[AsyncSession]) -> None:
    ids = await setup_asset(sessions)
    async with sessions() as s, s.begin():
        with pytest.raises(ValueError, match="forming"):
            await repo.upsert_closed_candles(s, [candle(T0, closed=False)], ids)


async def test_forming_upsert_never_moves_backwards(sessions: async_sessionmaker[AsyncSession]) -> None:
    ids = await setup_asset(sessions)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    newer = candle(T0 + M, c="101", closed=False)
    older = candle(T0, c="99", closed=False)
    async with sessions() as s, s.begin():
        await repo.upsert_forming(s, [(newer, False)], ids, now)
        await repo.upsert_forming(s, [(older, False)], ids, now)
    async with sessions() as s:
        row = await repo.get_forming(s, "BTCUSDT", Timeframe.M1)
    assert row is not None and row.close == D(101)


async def test_database_rejects_inconsistent_ohlc(sessions: async_sessionmaker[AsyncSession]) -> None:
    ids = await setup_asset(sessions)
    bad = replace(candle(T0), low=D(200))  # low > high
    with pytest.raises(IntegrityError):
        async with sessions() as s, s.begin():
            await repo.upsert_closed_candles(s, [bad], ids)


async def test_retention_respects_per_timeframe_windows(sessions: async_sessionmaker[AsyncSession]) -> None:
    ids = await setup_asset(sessions)
    now = datetime.fromtimestamp((T0 + 10 * 86_400_000) / 1000, tz=UTC)
    rows = [candle(T0), candle(T0 + 9 * 86_400_000), candle(T0, tf=Timeframe.D1)]
    async with sessions() as s, s.begin():
        await repo.upsert_closed_candles(s, rows, ids)
        deleted = await repo.apply_retention(s, {"1m": 7, "1d": 0}, now)
    assert deleted["candles_1m"] == 1 and "candles_1d" not in deleted
    async with sessions() as s:
        assert len(await repo.get_closed_candles(s, "BTCUSDT", Timeframe.M1)) == 1
        assert len(await repo.get_closed_candles(s, "BTCUSDT", Timeframe.D1)) == 1


async def test_scanner_desired_state_roundtrip(sessions: async_sessionmaker[AsyncSession]) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    async with sessions() as s, s.begin():
        state = await repo.set_desired_state(s, "stopped", "admin", now)
    assert state.desired_state == "stopped" and state.desired_updated_by == "admin"
    async with sessions() as s, s.begin():
        with pytest.raises(ValueError):
            await repo.set_desired_state(s, "paused", "admin", now)


async def test_signal_events_are_append_only_and_open_setups_unique(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Runs inside one transaction that is rolled back, because append-only rows cannot be cleaned up."""
    ids = await setup_asset(sessions)
    aid = ids["BTCUSDT"]
    insert_signal = text(
        "INSERT INTO signals (asset_id, strategy_id, setup_key, direction, state, score, score_breakdown, "
        "current_price, timeframe_confirmation, indicator_snapshot, explanation, invalidation, data_as_of, "
        "expires_at) VALUES (:a, :s, 'k1', 'BUY', :state, 80, '{}', 100, '{}', '{}', 'x', '{}', now(), "
        "now() + interval '1 hour') RETURNING id"
    )
    async with sessions() as s:
        outer = await s.begin()
        try:
            sid = (
                await s.execute(
                    text("INSERT INTO strategies (name, version) VALUES ('test', '0.0.1') RETURNING id")
                )
            ).scalar_one()
            sig = (await s.execute(insert_signal, {"a": aid, "s": sid, "state": "ACTIVE"})).scalar_one()
            await s.execute(
                text(
                    "INSERT INTO signal_events "
                    "(signal_id, from_state, to_state, occurred_at, reason, snapshot) "
                    "VALUES (:g, 'CANDIDATE', 'ACTIVE', now(), 'test', '{}')"
                ),
                {"g": sig},
            )

            with pytest.raises(IntegrityError):  # a second open signal for the same setup is rejected
                async with s.begin_nested():
                    await s.execute(insert_signal, {"a": aid, "s": sid, "state": "CANDIDATE"})
            with pytest.raises(DBAPIError, match="append-only"):
                async with s.begin_nested():
                    await s.execute(text("UPDATE signal_events SET reason = 'edited'"))
            with pytest.raises(DBAPIError, match="append-only"):
                async with s.begin_nested():
                    await s.execute(text("DELETE FROM signal_events"))

            await s.execute(text("UPDATE signals SET state = 'EXPIRED' WHERE id = :g"), {"g": sig})
            await s.execute(insert_signal, {"a": aid, "s": sid, "state": "CANDIDATE"})  # allowed once closed
        finally:
            await outer.rollback()


async def test_measure_candle_row_size(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Measures on-disk size for DATABASE_SCHEMA.md capacity planning (not an assertion on exact bytes)."""
    ids = await setup_asset(sessions)
    rows = [
        candle(
            T0 + i * M,
            o="64123.45",
            h="64200.01",
            low="64010.5",
            c="64150.99",
            v="12.34567",
            qv="791234.56789",
            tbb="6.1",
            tbq="391111.2",
        )
        for i in range(20_000)
    ]
    async with sessions() as s, s.begin():
        await repo.upsert_closed_candles(s, rows, ids)
        await s.execute(text("ANALYZE market_candles"))
        total = (await s.execute(text("SELECT pg_total_relation_size('market_candles')"))).scalar_one()
    per_row = total / len(rows)
    print(f"\nmarket_candles bytes/row incl. indexes: {per_row:.0f}")
    assert 50 < per_row < 600
    _ = timedelta  # keep import used for readability of retention math elsewhere
