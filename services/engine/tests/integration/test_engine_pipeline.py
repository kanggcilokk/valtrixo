"""End-to-end market-data pipeline: universe -> backfill -> live WS candles -> gap fill -> aggregation
-> native reconciliation -> PostgreSQL -> scanner snapshots. Runs against a local fake Binance and a real
PostgreSQL database."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from websockets.asyncio.server import serve

from tests.integration.fake_binance import Clock, FakeBinance, gen_1m, native
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, MINUTE_MS, Timeframe, datetime_to_ms
from valtrixo.db import repositories as repo
from valtrixo.db.models import Asset, MarketCandle, MarketSnapshot, ScannerRun
from valtrixo.market.binance_rest import BinanceRestClient
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.market.validation import validate_series
from valtrixo.scanner.engine import MarketDataEngine

pytestmark = pytest.mark.integration

T_START = datetime_to_ms(datetime(2026, 1, 5, 10, 7, 30, tzinfo=UTC))  # Monday 10:07:30 UTC
H10 = datetime_to_ms(datetime(2026, 1, 5, 10, 0, tzinfo=UTC))
M = MINUTE_MS


async def wait_until(pred: Callable[[], bool], limit_s: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit_s
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


@pytest.fixture
async def stack(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[MarketDataEngine, FakeBinance, Clock]]:
    clock = Clock(T_START)
    fake = FakeBinance(
        clock,
        listings={
            "BTCUSDT": T_START - 3000 * DAY_MS,
            "ETHUSDT": T_START - 2500 * DAY_MS,
            "USDCUSDT": T_START - 2000 * DAY_MS,
            "NEWUSDT": T_START - 10 * DAY_MS,
        },
    )
    async with serve(fake.ws_handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        settings = Settings(
            DATABASE_URL="unused",
            BINANCE_WS_BASE_URL=f"ws://127.0.0.1:{port}",
            TIMEFRAMES="1m,5m,15m",
            BACKFILL_CANDLES=120,
            UNIVERSE_SIZE=10,
            UNIVERSE_MIN_QUOTE_VOLUME=1_000_000,
            UNIVERSE_MIN_HISTORY_DAYS=200,
            RECONCILE_DELAY_SECONDS=0,
        )
        rest = BinanceRestClient(
            "https://fake.binance", WeightLimiter(3000), transport=fake.transport(), clock_ms=clock
        )
        engine = MarketDataEngine(settings, sessions, rest, worker_id="test-worker", clock_ms=clock)
        await engine.bootstrap()
        try:
            yield engine, fake, clock
        finally:
            await engine.stop()
            await rest.aclose()


async def db_candles(sessions: async_sessionmaker[AsyncSession], symbol: str, tf: Timeframe) -> list:  # type: ignore[type-arg]
    async with sessions() as s:
        return await repo.get_closed_candles(s, symbol, tf, limit=10_000)


async def test_full_pipeline(
    stack: tuple[MarketDataEngine, FakeBinance, Clock], sessions: async_sessionmaker[AsyncSession]
) -> None:
    engine, fake, clock = stack

    # --- universe -------------------------------------------------------------------------------
    assert engine.symbols == ["BTCUSDT", "ETHUSDT"]
    async with sessions() as s:
        reasons = dict((await s.execute(select(Asset.symbol, Asset.exclusion_reason))).all())
    assert reasons["USDCUSDT"] == "stablecoin_pair"
    assert reasons["NEWUSDT"] == "insufficient_history"
    assert fake.ws_paths == ["/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m"]

    # --- backfill: 120 closed candles per timeframe, newest = last closed at 10:07:30 -------------
    btc_1m = await db_candles(sessions, "BTCUSDT", Timeframe.M1)
    assert len(btc_1m) == 120 and btc_1m[-1].open_time == H10 + 6 * M
    btc_5m = await db_candles(sessions, "BTCUSDT", Timeframe.M5)
    assert btc_5m[-1].open_time == H10  # 10:05 bucket is still forming
    assert (await db_candles(sessions, "BTCUSDT", Timeframe.M15))[-1].open_time == H10 - 15 * M

    # --- live closed candle + forming candle + duplicate ------------------------------------------
    clock.now = H10 + 8 * M + 1_000
    for sym in ("BTCUSDT", "ETHUSDT"):
        await fake.push(gen_1m(sym, H10 + 7 * M))
    await fake.push(replace(gen_1m("BTCUSDT", H10 + 8 * M), is_closed=False))
    await fake.push(gen_1m("BTCUSDT", H10 + 7 * M))  # duplicate
    await wait_until(lambda: engine.counters.closed_1m == 2 and engine.counters.duplicates == 1)

    # --- missed 10:08 close: filled from REST, then 10:09 closes the 10:05 five-minute bucket ------
    clock.now = H10 + 10 * M + 2_000
    for sym in ("BTCUSDT", "ETHUSDT"):
        await fake.push(gen_1m(sym, H10 + 9 * M))
    await wait_until(lambda: engine.counters.closed_1m == 6)
    assert engine.counters.gaps_detected == 2 and engine.counters.gap_minutes_filled == 2
    assert engine.counters.aggregated_closed == 2  # one 5m candle per symbol

    await engine.flush()
    assert await engine.process_reconciliations(force=True) == 2
    await engine.flush()
    assert engine.counters.reconciled == 2 and engine.counters.reconcile_mismatches == 0

    btc_1m = await db_candles(sessions, "BTCUSDT", Timeframe.M1)
    report = validate_series(btc_1m, "BTCUSDT", Timeframe.M1, clock.now, btc_1m[0].open_time, H10 + 9 * M)
    assert report.ok and len(report.valid) == 123
    async with sessions() as s:
        row = (
            await s.execute(
                select(MarketCandle)
                .join(Asset)
                .where(
                    Asset.symbol == "BTCUSDT",
                    MarketCandle.timeframe == "5m",
                    MarketCandle.open_time == datetime(2026, 1, 5, 10, 5, tzinfo=UTC),
                )
            )
        ).scalar_one()
    expected = native("BTCUSDT", Timeframe.M5, H10 + 5 * M)
    assert row.source == "rest"
    assert (row.open, row.high, row.low, row.close, row.volume, row.trades) == (
        expected.open,
        expected.high,
        expected.low,
        expected.close,
        expected.volume,
        expected.trades,
    )
    async with sessions() as s:
        forming = await repo.get_forming(s, "BTCUSDT", Timeframe.M1)
    assert forming is not None and forming.open_time == datetime(2026, 1, 5, 10, 8, tzinfo=UTC)

    # --- scanner pass -----------------------------------------------------------------------------
    run_id = await engine.run_scan_once()
    async with sessions() as s:
        run = await s.get(ScannerRun, run_id)
        snaps = list(
            (await s.execute(select(MarketSnapshot).where(MarketSnapshot.scanner_run_id == run_id))).scalars()
        )
    assert run is not None and run.status == "completed" and run.universe == ["BTCUSDT", "ETHUSDT"]
    assert run.assets_scanned == 2 and run.assets_ok == 2
    assert {s.data_status for s in snaps} == {"ok"}
    assert all(s.timeframe_health["1m"]["last_closed_open_time"] == H10 + 9 * M for s in snaps)

    # --- reconciliation catches a value that differs from Binance's native kline ------------------
    fake.overrides[("ETHUSDT", "5m", H10 + 10 * M)] = {"trades": 1}
    clock.now = H10 + 15 * M + 2_000
    for k in range(10, 15):
        await fake.push(gen_1m("ETHUSDT", H10 + k * M))
    await wait_until(lambda: engine.counters.closed_1m == 11)
    assert engine.counters.aggregated_closed == 4  # ETH 5m@10:10 and the complete 15m@10:00
    await engine.process_reconciliations(force=True)
    await engine.flush()
    assert engine.counters.reconcile_mismatches == 1
    eth_5m = await db_candles(sessions, "ETHUSDT", Timeframe.M5)
    assert eth_5m[-1].open_time == H10 + 10 * M and eth_5m[-1].trades == 1  # native value stored
    eth_15m = await db_candles(sessions, "ETHUSDT", Timeframe.M15)
    assert eth_15m[-1].open_time == H10 and eth_15m[-1].trades == native("ETHUSDT", Timeframe.M15, H10).trades

    # --- staleness: BTC received nothing after 10:09 ----------------------------------------------
    clock.now = H10 + 20 * M
    run_id = await engine.run_scan_once()
    async with sessions() as s:
        status = dict(
            (
                await s.execute(
                    text(
                        "SELECT a.symbol, ms.data_status FROM market_snapshots ms "
                        "JOIN assets a ON a.id = ms.asset_id "
                        "WHERE ms.scanner_run_id = :r"
                    ),
                    {"r": run_id},
                )
            ).all()
        )
    assert status == {"BTCUSDT": "stale", "ETHUSDT": "stale"}


async def test_rejects_invalid_live_candle(
    stack: tuple[MarketDataEngine, FakeBinance, Clock],
) -> None:
    engine, fake, clock = stack
    clock.now = H10 + 8 * M + 1_000
    bad = replace(
        gen_1m("BTCUSDT", H10 + 7 * M), high=gen_1m("BTCUSDT", H10 + 7 * M).low
    )  # high < open/close
    await fake.push(bad)
    await wait_until(lambda: engine.counters.rejected == 1)
    assert engine.counters.closed_1m == 0
