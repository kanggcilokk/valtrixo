"""The opportunity tracker on PostgreSQL, next to the live engine: everything it finds is followed to its end,
it says why, and nothing that existed before it changes, also when it fails."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fake_futures import FakeFutures
from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.conftest import ENGINE_ROOT
from tests.integration.test_ai_api import READ, SECRET, to_candles
from tests.integration.test_decisions import contract, info
from tests.synthetic import trending_15m
from valtrixo.ai.crypto import KeyBox
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    FuturesSymbol,
    MarketRegime,
    ModeTrade,
    Opportunity,
    OpportunityEvent,
    OpportunityState,
    RiskSettings,
    SetupRecord,
    Signal,
)
from valtrixo.db.session import create_engine
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.market.binance_rest import BinanceRestClient
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.opportunity import detect, service
from valtrixo.opportunity.service import OpportunityTracker
from valtrixo.opportunity.source import BinanceSource
from valtrixo.opportunity.verify import report, verify
from valtrixo.opportunity.worker import run
from valtrixo.paper.live import SignalEngine
from valtrixo.signals.bars import Bars, aggregate

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
KEEP = {Timeframe.M15: 620, Timeframe.H1: 420, Timeframe.H4: 320, Timeframe.D1: 300}
OURS = {"opportunities", "opportunity_events", "market_regimes", "opportunity_state"}
R = {"Authorization": f"Bearer {READ}"}
DAYS = 275
# every column, index, constraint, trigger and function there is
SCHEMA = """
SELECT 'column', table_name, column_name, data_type, is_nullable, coalesce(column_default, '')
  FROM information_schema.columns WHERE table_schema = 'public'
UNION ALL SELECT 'index', tablename, indexname, indexdef, '', '' FROM pg_indexes WHERE schemaname = 'public'
UNION ALL SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid), '', ''
  FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND conrelid <> 0
UNION ALL SELECT 'trigger', tgrelid::regclass::text, tgname, pg_get_triggerdef(oid), '', ''
  FROM pg_trigger WHERE NOT tgisinternal
UNION ALL SELECT 'function', '', proname, prosrc, '', ''
  FROM pg_proc WHERE pronamespace = 'public'::regnamespace
"""


class World:
    """Three coins on both markets, the live engine and the tracker, on one clock."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], url: str) -> None:
        self.sessions, self.url = sessions, url
        self.start = now_ms() // DAY_MS * DAY_MS - 12 * DAY_MS  # midnight
        self.now = self.start + 5 * MINUTE_MS
        self.bars: dict[str, dict[Timeframe, Bars]] = {}
        for i, symbol in enumerate(COINS):
            m15 = trending_15m(
                DAYS * 96,
                start=self.start - (DAYS - 12) * DAY_MS,
                seed=21 + i,
                drift=-0.0001 if symbol == "SOLUSDT" else 0.00005,  # one of them falls
                wave=0.06,
                noise=0.006,
                period=1500 + 400 * i,
            )
            m15 = Bars(m15.timeframe, m15.open_time, m15.open, m15.high, m15.low, m15.close, m15.volume * 1e4)
            self.bars[symbol] = {tf: m15 if tf is Timeframe.M15 else aggregate(m15, tf) for tf in KEEP}
        self.stored: dict[tuple[str, Timeframe], int] = {}
        self.telegram, self.futures = FakeTelegram(), FakeFutures()
        self.futures.contracts = {
            s: {"step": "0.001", "min_qty": "0.001", "min_notional": "5", "tick": "0.01"} for s in COINS
        }
        self.settings = Settings(
            DATABASE_URL=url,
            DECISION_ENGINE_ENABLED=True,
            DECISION_MIN_SCORE=30,
            AI_KEY_ENCRYPTION_SECRET=SECRET,
            OPPORTUNITIES_ENABLED=True,
            UNIVERSE_MIN_QUOTE_VOLUME=1,
        )
        self.engine = SignalEngine(
            self.settings,
            sessions,
            telegram=self.telegram.client(),
            futures=self.futures.client(),
            clock=lambda: self.now,
        )
        self.spot_requests: list[httpx.Request] = []
        self.db = create_engine(self.settings)
        self.tracker = self.new_tracker()

    def new_tracker(self) -> OpportunityTracker:
        spot = BinanceRestClient(
            "http://spot", WeightLimiter(1000), max_retries=0, transport=httpx.MockTransport(self._spot)
        )
        futures = self.futures.client()
        source = BinanceSource(self.settings, spot=spot, futures=futures, clock=lambda: self.now)
        return OpportunityTracker(self.settings, self.db, source=source, clock=lambda: self.now)

    def _spot(self, request: httpx.Request) -> httpx.Response:
        self.spot_requests.append(request)
        q = request.url.params
        b = self.bars[q["symbol"]][Timeframe(q["interval"])]
        a, z = np.searchsorted(b.open_time, [int(q["startTime"]), int(q["endTime"]) + 1])
        rows = [
            [int(b.open_time[i]), *(str(x[i]) for x in (b.open, b.high, b.low, b.close, b.volume))]
            for i in range(a, min(z, a + 1000))
        ]
        return httpx.Response(200, json=rows)

    async def feed(self, until: int, only: tuple[str, ...] = COINS) -> None:
        """Candles that have closed by ``until``, on both markets."""
        for symbol in only:
            rows = []
            for tf, b in self.bars[symbol].items():
                j = int(np.searchsorted(b.close_time, until))
                i = self.stored.get((symbol, tf), max(0, j - KEEP[tf]))
                part = Bars(tf, *(x[i:j] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))
                rows += to_candles(symbol, part)
                self.stored[symbol, tf] = max(i, j)
            async with self.sessions() as s, s.begin():
                await repo.upsert_closed_candles(s, rows, await repo.asset_ids(s))
                await frepo.upsert_candles(s, rows)

    async def begin(self) -> dict[str, Any] | None:
        """The first cycle, without the engine."""
        self.now = self.start + 26 * MINUTE_MS
        return await self.tracker.tick()

    async def hours(
        self, n: int = 1, *, engine: bool = True, track: bool = True, every: int = 1, find: bool = True
    ) -> list[dict[str, Any]]:
        """``n`` hours in steps of ``every``: the candles, the engine's step, then the tracker's cycle.
        Without ``find`` nothing new comes from the short-term strategies: only what runs goes on, faster."""
        if not find:
            with pytest.MonkeyPatch.context() as m:
                m.setattr(detect, "plan_setups", lambda *_a: [])
                return await self.hours(n, engine=engine, track=track, every=every)
        out = []
        for _ in range(n // every):
            hour = self.now // HOUR_MS * HOUR_MS + every * HOUR_MS
            await self.feed(hour)
            if engine:
                self.now = hour + 40_000
                self.futures.marks = {s: self.price(s, hour) for s in COINS}
                summary = await self.engine.process(hour - BAR)
                assert not [m for m in summary.get("modes", {}).values() if "error" in m], summary
            self.now = hour + (5 if engine else 26) * MINUTE_MS  # it waits for the engine
            if track:
                got = await self.tracker.tick()
                assert got is not None and got["failed"] == {}, got
                out.append(got)
        return out

    def price(self, symbol: str, at: int) -> float:
        b = self.bars[symbol][Timeframe.M15]
        return float(b.close[int(np.searchsorted(b.open_time, at - BAR))])

    async def rows(self, model: Any, *order: Any) -> list[Any]:
        async with self.sessions() as s:
            return list((await s.execute(select(model).order_by(*order))).scalars())

    async def opportunities(self) -> list[Opportunity]:
        return await self.rows(Opportunity, Opportunity.signal_at, Opportunity.id)

    async def record(self, key: str, market: str, tier: str, **details: Any) -> None:
        version = mo.MODES_VERSION if key.startswith("mode:") else dr.ENGINE_VERSION
        async with self.sessions() as s, s.begin():
            s.add(
                SetupRecord(
                    strategy_key=key,
                    market=market,
                    side="long",
                    engine_version=version,
                    tier=tier,
                    trades=100,
                    weeks=50,
                    mean_r=0.3,
                    low_r=0.1,
                    data_from=ms_to_datetime(self.start - 1000 * DAY_MS),
                    data_to=ms_to_datetime(self.start),
                    details=details,
                    created_at=ms_to_datetime(self.start - DAY_MS),
                )
            )

    async def everything_else(self) -> dict[str, str]:
        """A fingerprint of every table that existed before the tracker."""
        async with self.sessions() as s:
            q = "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
            names = [n for n in (await s.execute(text(q))).scalars() if n not in OURS]
            out = {}
            for n in names:
                q = f"SELECT coalesce(md5(string_agg(t::text, '|' ORDER BY t::text)), '') FROM {n} t"  # noqa: S608
                out[n] = (await s.execute(text(q))).scalar_one()
        return out


@pytest.fixture
async def world(sessions: async_sessionmaker[AsyncSession], migrated_db: str) -> AsyncIterator[World]:
    w = World(sessions, migrated_db)
    async with sessions() as s, s.begin():
        await repo.upsert_assets(s, [info(x) for x in COINS])
        for rank, symbol in enumerate(COINS, 1):
            await s.execute(
                update(Asset).where(Asset.symbol == symbol).values(in_universe=True, universe_rank=rank)
            )
            s.add(contract(symbol, rank))
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.telegram_token_encrypted = KeyBox(SECRET).encrypt("telegram", TOKEN)
        cfg.telegram_chat_id, cfg.enabled = "42", True
        await s.execute(update(RiskSettings).values(min_risk_reward=1, max_open_positions=20))
    for market in ("spot", "futures"):
        for key in dr.sources(market):
            good = "candle" if market == "spot" else "mean_reversion_short"  # not the same on both markets
            await w.record(key, market, "proven" if key == good else "losing")
    passed: dict[str, Any] = {"verdict": "paper", "checks": [], "win_rate": 0.4, "average_pct": 2.0}
    passed["account"] = {"yearly_pct": 14.0, "max_drawdown_pct": 26.0}
    await w.record("mode:spot_weeks", "spot", "report", mode="spot_weeks", **passed)
    await w.record("mode:futures_trend", "futures", "report", mode="futures_trend", **passed)
    await w.feed(w.start)
    yield w
    await w.db.dispose()


def ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


# ----------------------------------------------------------------------------------------- the whole way
async def test_everything_found_is_followed_to_its_end_with_the_reason_it_was_refused(world: World) -> None:
    first = await world.begin()  # the first cycle only takes its place: nothing is made up for before
    assert first is not None and await world.opportunities() == []
    assert await world.tracker.tick() is None  # done with this hour
    assert len(await world.rows(MarketRegime)) > 100

    await world.hours(48)
    rows = await world.opportunities()
    issued, rejected = ([r for r in rows if r.verdict == v] for v in ("issued", "rejected"))
    assert len(rows) > 15 and issued and rejected
    assert {r.market for r in rows} == {"spot", "futures"} and {r.side for r in rows} == {"long", "short"}
    assert all(r.reasons and all(x["by"] and x["code"] and x["text"] for x in r.reasons) for r in rejected)
    assert all(r.refs for r in issued) and not any(r.refs for r in rejected)
    assert all(r.regime_trend and not r.late for r in rows)
    codes = {(x["by"], x["code"]) for r in rejected for x in r.reasons}
    assert {("engine", "record_losing"), ("strategy", "btc_against"), ("engine", "not_measured")} <= codes

    # every signal and PAPER trade of the live engine is there, once, as an issued one
    signals, trades = await world.rows(Signal), await world.rows(ModeTrade)
    known = [(x["kind"], x["id"]) for r in issued for x in r.refs]
    assert len(known) == len(set(known))
    since = world.start  # what was decided at the very first close came before the tracker
    want = {("signal", s.id) for s in signals if ms(s.data_as_of) > since}
    want |= {("mode_trade", t.id) for t in trades if t.taken and ms(t.signal_at) > since}
    assert want and want == set(known)

    # one at a time per strategy, pair and side; what came meanwhile is counted on it
    lanes: dict[tuple[str, ...], list[Opportunity]] = {}
    for r in rows:
        if r.complete and r.verdict == "rejected":
            lanes.setdefault((r.market, r.symbol, r.side, r.strategy), []).append(r)
    for lane in lanes.values():
        for a, b in itertools.pairwise(lane):
            assert a.ended_at is not None and a.ended_at <= b.signal_at
    assert sum(r.repeats for r in rows) > 0

    await world.hours(24 * 8, engine=False, every=24, find=False)
    rows = [
        r for r in await world.opportunities() if r.kind == "plan" and ms(r.signal_at) < since + 50 * HOUR_MS
    ]
    assert len(rows) > 15 and {r.state for r in rows} <= {"closed", "missed"}  # nothing is left hanging
    for r in rows:
        assert r.ended_at is not None and r.waits_for is None
        assert (r.result is None) == (r.result_r is None) == (r.state == "missed")
        assert (r.funding is not None) == (r.state == "closed" and r.market == "futures")
    events = await world.rows(OpportunityEvent, OpportunityEvent.id)
    per: dict[int, list[str]] = {}
    for e in sorted(events, key=lambda e: (e.occurred_at, e.id)):
        per.setdefault(e.opportunity_id, []).append(e.stage)
    for r in rows:
        assert per[r.id][0] == "found" and per[r.id][-1] == r.state
        assert ("entry" in per[r.id]) == (r.state == "closed") and [
            h for h in per[r.id] if h in r.hits
        ] == r.hits
    assert world.tracker.source.paused_until == 0


async def test_results_are_those_of_the_history_test_and_of_paper(world: World) -> None:
    await world.begin()
    await world.hours(24, engine=False)
    await world.hours(24 * 9, engine=False, every=24, find=False)
    async with world.sessions() as s:
        risk = (
            await s.execute(text("SELECT fee_rate_pct, slippage_bps FROM risk_settings WHERE is_active"))
        ).one()
    costs = rec.costs_for("spot", float(risk[0]), None, float(risk[1]))
    checked = 0
    for r in await world.opportunities():
        if r.market != "spot" or r.kind != "plan" or ms(r.signal_at) > world.start + 25 * HOUR_MS:
            continue
        b = world.bars[r.symbol][Timeframe.M15]
        i = int(np.searchsorted(b.open_time, ms(r.signal_at) - BAR))
        structure = r.structure_stop if r.structure_stop is not None else float("nan")
        old = rec.simulate(b, i, r.strategy, 1, r.atr, structure, costs, None)
        if old is None:
            assert r.state == "missed"
            continue
        assert (ms(r.entry_at), ms(r.ended_at)) == (old.entry_ms, old.exit_ms)
        # the database holds prices with six decimals
        assert r.result == pytest.approx(old.result, abs=1e-6) and r.result_r == pytest.approx(
            old.r, abs=1e-4
        )
        checked += 1
    assert checked > 5


async def test_an_issued_long_term_buy_ends_as_its_paper_trade(world: World) -> None:
    await world.begin()
    world.engine.decisions = None
    await world.hours(24 * 10, every=12, find=False)  # the daily modes decide at midnight only
    trades = {(t.mode, t.symbol, t.signal_at): t for t in await world.rows(ModeTrade) if t.taken}
    seen = 0
    for r in await world.opportunities():
        if r.verdict != "issued" or r.kind == "plan":
            continue
        mode = "spot_weeks" if r.kind == "weeks" else "futures_trend"
        t = trades[mode, r.symbol, r.signal_at]
        assert (r.state, r.entry_at, r.ended_at, r.exit_reason) == (
            t.state,
            t.entry_at,
            t.exit_at,
            t.exit_reason,
        )
        if t.state == "closed":
            assert r.result == pytest.approx(t.result, abs=1e-9)
        seen += 1
    assert seen >= 1


async def test_one_cycle_after_a_day_away_finds_the_same(world: World) -> None:
    """Hour by hour, or one cycle after the tracker was off for a day: the same opportunities and results."""

    def facts(rows: list[Opportunity]) -> list[tuple[Any, ...]]:
        # what depended on the moment itself (spread, forecast, portfolio) may differ, so reasons are left out
        return [
            (
                r.market,
                r.symbol,
                r.side,
                r.strategy,
                r.signal_at,
                r.complete,
                r.verdict,
                r.price,
                r.atr,
                r.state,
                r.entry_at,
                r.ended_at,
                r.exit_reason,
                r.result,
                r.result_r,
                r.repeats,
                r.last_seen_at,
            )
            for r in rows
        ]

    await world.begin()
    await world.hours(26)
    by_hour = facts(await world.opportunities())
    async with world.sessions() as s, s.begin():
        await s.execute(text("ALTER TABLE opportunity_events DISABLE TRIGGER USER"))
        await s.execute(text("DELETE FROM opportunity_events"))
        await s.execute(text("ALTER TABLE opportunity_events ENABLE TRIGGER USER"))
        await s.execute(text("DELETE FROM opportunities"))
        await s.execute(update(OpportunityState).values(at=ms_to_datetime(world.start)))
    got = await world.new_tracker().tick()
    assert got is not None and got["failed"] == {} and got.get("skipped") is None
    rows = await world.opportunities()
    assert facts(rows) == by_hour and len(rows) > 10
    assert {r.late for r in rows} == {True, False}


# ---------------------------------------------------------------------------------- nothing else changes
async def test_nothing_that_existed_before_changes(world: World) -> None:
    await world.begin()
    for _ in range(10):
        await world.hours(1, track=False)
        before, sent = await world.everything_else(), len(world.telegram.sent)
        got = await world.tracker.tick()
        assert got is not None and got["failed"] == {}
        assert await world.everything_else() == before and len(world.telegram.sent) == sent
    assert len(await world.opportunities()) > 5


async def test_a_failing_tracker_reaches_nothing_and_catches_up(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.begin()
    before = await world.everything_else()
    await world.hours(3, track=False)

    real = detect.plan_setups

    def broken(own: Any, btc: Any, market: str, symbol: str, at: int) -> Any:
        if symbol == "SOLUSDT":
            raise RuntimeError("rusak")
        return real(own, btc, market, symbol, at)

    before = await world.everything_else()
    with monkeypatch.context() as m:
        m.setattr(detect, "plan_setups", broken)
        got = await world.tracker.tick()
    assert got is not None and set(got["failed"]) == {"spot:SOLUSDT", "futures:SOLUSDT"}
    states = {s.key: s for s in await world.rows(OpportunityState)}
    assert ms(states["spot:SOLUSDT"].at) == world.start < ms(states["spot:ETHUSDT"].at)

    with monkeypatch.context() as m:

        async def dead(*_a: Any, **_k: Any) -> None:
            raise RuntimeError("mati")

        m.setattr(OpportunityTracker, "_load", dead)
        world.now += HOUR_MS
        with pytest.raises(RuntimeError):
            await world.tracker.cycle(world.tracker.target())
        world.now -= HOUR_MS
    assert await world.everything_else() == before

    await world.hours(1)  # the engine goes on, and the tracker looks at what it missed
    states = {s.key: s for s in await world.rows(OpportunityState)}
    assert states["spot:SOLUSDT"].at == states["spot:ETHUSDT"].at


async def test_reading_cannot_write(world: World) -> None:
    async with world.tracker.sessions():  # the ordinary way stays open for its own tables
        pass
    with pytest.raises(DBAPIError, match="read-only transaction"):
        async with world.tracker.reading() as s:
            await s.execute(text("UPDATE assets SET universe_rank = 9"))


async def test_two_trackers_do_not_work_at_once(world: World) -> None:
    async with world.db.connect() as c, c.begin():
        await c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": service.LOCK})
        assert await world.begin() is None
    assert await world.begin() is not None


async def test_the_switch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    stop = asyncio.Event()
    off = world.settings.model_copy(update={"opportunities_enabled": False})
    assert await run(off, stop, world.tracker) == 0 and await world.rows(OpportunityState) == []

    calls = []

    async def tick(self: OpportunityTracker) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database gone")  # tried again after a pause, not a crash
        stop.set()

    monkeypatch.setattr(OpportunityTracker, "tick", tick)
    monkeypatch.setattr("valtrixo.opportunity.worker.POLL_S", 0.01)
    assert await run(world.settings, stop, world.new_tracker()) == 0 and len(calls) == 2


def test_the_migration_can_run_twice_and_leaves_nothing_behind(migrated_db: str) -> None:
    config = Config(str(ENGINE_ROOT / "alembic.ini"))
    config.attributes["database_url"] = migrated_db

    async def schema() -> set[tuple[str, ...]]:
        db = create_engine(Settings(DATABASE_URL=migrated_db))
        async with db.connect() as c:
            rows = (await c.execute(text(SCHEMA))).all()
        await db.dispose()
        return {tuple(str(x) for x in r) for r in rows}

    whole = asyncio.run(schema())
    ours = {x for x in whole if x[1] in OURS or "opportunity" in x[2]}
    assert {x[1] for x in ours} >= OURS
    command.stamp(config, "0018")  # as if it had stopped halfway: the tables are there already
    command.upgrade(config, "head")
    assert asyncio.run(schema()) == whole
    command.downgrade(config, "0018")
    assert asyncio.run(schema()) == whole - ours  # what was there before is exactly as it was
    command.upgrade(config, "head")
    assert asyncio.run(schema()) == whole


async def test_without_the_migration_it_stops(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("valtrixo.opportunity.worker.TABLES", ("opportunities", "not_there"))
    assert await run(world.settings, asyncio.Event(), world.new_tracker()) == 2


# ------------------------------------------------------------------------------------------ late and lost
async def test_it_waits_for_the_main_worker_but_not_for_ever(world: World) -> None:
    await world.begin()
    await world.feed(world.start + HOUR_MS)
    world.now = world.start + HOUR_MS + 6 * MINUTE_MS
    assert await world.tracker.due() is None  # the engine has not looked at this hour yet
    world.now = world.start + HOUR_MS + 26 * MINUTE_MS
    assert await world.tracker.due() == world.start + HOUR_MS


async def test_a_signal_that_the_engine_made_late_is_linked_after_all(world: World) -> None:
    """The tracker went on without the engine, which then decided on the same close after it."""
    await world.begin()
    for _ in range(12):
        await world.hours(1, engine=False)  # looks at the hour first
        hour = world.now // HOUR_MS * HOUR_MS
        world.now = hour + 2 * MINUTE_MS  # the engine takes no candle that is too old
        world.futures.marks = {s: world.price(s, hour) for s in COINS}
        await world.engine.process(hour - BAR)
    await world.hours(1)
    rows = await world.opportunities()
    signals = [s for s in await world.rows(Signal) if ms(s.data_as_of) > world.start]
    trades = [t for t in await world.rows(ModeTrade) if t.taken and ms(t.signal_at) > world.start]
    known = [(x["kind"], x["id"]) for r in rows for x in r.refs]
    assert signals and sorted(known) == sorted(
        [("signal", s.id) for s in signals] + [("mode_trade", t.id) for t in trades]
    )
    stages = {e.opportunity_id: e for e in await world.rows(OpportunityEvent) if e.stage == "linked"}
    linked = [r for r in rows if r.id in stages]
    assert linked and all(r.verdict == "issued" and r.refs for r in linked)
    assert all(stages[r.id].occurred_at > r.signal_at for r in linked)
    assert not [
        r for r in rows if r.verdict == "issued" and any(x["code"] == "not_issued" for x in r.reasons)
    ]


async def test_funding_that_is_not_there_yet_keeps_an_opportunity_open(world: World) -> None:
    await world.begin()
    world.futures.refuse = 429
    await world.hours(30, engine=False)
    rows = [r for r in await world.opportunities() if r.waits_for == "funding"]
    assert rows and all(r.state in ("waiting", "open") and r.market == "futures" for r in rows)
    asked = world.futures.requests.count("/fapi/v1/fundingRate")
    assert asked <= 30  # left alone for an hour after a 429, however many are waiting
    assert not [r for r in await world.opportunities() if r.market == "futures" and r.state == "closed"]
    world.futures.refuse = None
    await world.hours(2, engine=False)
    done = {r.id: r for r in await world.opportunities()}
    assert all(done[r.id].state == "closed" and done[r.id].funding is not None for r in rows)
    late = [
        e
        for e in await world.rows(OpportunityEvent)
        if e.stage == "closed" and e.opportunity_id == rows[0].id
    ]
    assert late[0].occurred_at == done[rows[0].id].ended_at < late[0].recorded_at  # the candle's time counts


async def test_a_coin_that_leaves_the_universe_is_followed_with_candles_from_binance(world: World) -> None:
    await world.begin()
    await world.hours(20, engine=False)
    mine = [
        r for r in await world.opportunities() if (r.market, r.symbol, r.kind) == ("spot", "SOLUSDT", "plan")
    ]
    running = [r for r in mine if r.state in ("waiting", "open")]
    assert running
    async with world.sessions() as s, s.begin():
        sol = Asset.symbol == "SOLUSDT"
        await s.execute(update(Asset).where(sol).values(in_universe=False, universe_rank=None))
    left = world.now
    with pytest.MonkeyPatch.context() as m:
        m.setattr(detect, "plan_setups", lambda *_a: [])  # only what runs goes on
        for _ in range(8 * 2):  # no candles of SOL any more
            world.now += 12 * HOUR_MS
            await world.feed(world.now, ("BTCUSDT", "ETHUSDT"))
            got = await world.tracker.tick()
            assert got is not None and got["failed"] == {}
    done = {r.id: r for r in await world.opportunities()}
    for r in running:
        assert done[r.id].state in ("closed", "missed") and done[r.id].exit_reason != "gone"
    assert world.spot_requests and all(q.url.params["symbol"] == "SOLUSDT" for q in world.spot_requests)
    looked = {x.key: ms(x.at) for x in await world.rows(OpportunityState)}
    assert looked["spot:SOLUSDT"] <= left < looked["spot:ETHUSDT"]  # and it is no longer looked at
    async with world.sessions() as s:
        q = "SELECT count(*) FROM market_candles c JOIN assets a ON a.id = c.asset_id"
        q += " WHERE a.symbol = 'SOLUSDT' AND c.open_time > :t"
        stored = (await s.execute(text(q), {"t": ms_to_datetime(left)})).scalar_one()
    assert stored == 0  # nothing was written to the shared candles


async def test_candles_that_are_late_are_waited_for_and_then_given_up(world: World) -> None:
    await world.begin()
    eth = ("BTCUSDT", "SOLUSDT")
    for h in range(1, 9):
        await world.feed(world.start + h * HOUR_MS, eth)  # nothing of ETH
        world.now = world.start + h * HOUR_MS + 30 * MINUTE_MS
        await world.tracker.tick()
    states = {s.key: s for s in await world.rows(OpportunityState)}
    assert states["spot:BTCUSDT"].at == ms_to_datetime(world.start + 8 * HOUR_MS)
    behind = states["spot:ETHUSDT"]
    assert world.start < ms(behind.at) <= world.start + 3 * HOUR_MS  # six hours of patience
    skipped = behind.details["skipped"]
    assert skipped == (ms(behind.at) - world.start) // BAR
    await world.feed(world.start + 9 * HOUR_MS)  # they come after all
    world.now = world.start + 9 * HOUR_MS + 30 * MINUTE_MS
    await world.tracker.tick()
    states = {s.key: s for s in await world.rows(OpportunityState)}
    assert states["spot:ETHUSDT"].at == states["spot:BTCUSDT"].at
    assert states["spot:ETHUSDT"].details["skipped"] == skipped


async def test_a_new_contract_is_looked_at_from_the_next_close(world: World) -> None:
    async with world.sessions() as s, s.begin():
        out = FuturesSymbol.symbol == "SOLUSDT"
        await s.execute(update(FuturesSymbol).where(out).values(in_universe=False, universe_rank=None))
    await world.begin()
    await world.hours(5, engine=False)
    joined = world.now // HOUR_MS * HOUR_MS
    async with world.sessions() as s, s.begin():
        await s.execute(update(FuturesSymbol).where(out).values(in_universe=True, universe_rank=3))
    await world.hours(10, engine=False)
    mine = [r for r in await world.opportunities() if (r.market, r.symbol) == ("futures", "SOLUSDT")]
    assert mine and all(ms(r.signal_at) > joined for r in mine)


# ------------------------------------------------------------------------------------------ check and read
async def test_the_check_agrees_and_notices_when_something_was_changed(world: World) -> None:
    head, checks = await verify(world.tracker)
    assert checks == [] and "belum pernah" in head[0]
    await world.begin()
    await world.hours(25)
    await world.hours(24 * 2, engine=False, every=24)
    head, checks = await verify(world.tracker, days=8, sample=40)
    said = report(head, checks)
    assert all(c.ok for c in checks), said
    looked = {c.name.split(" ")[0]: c.looked for c in checks}
    assert min(looked["Regime"], looked["Tiap"], looked["Tidak"], looked["Semua"]) > 0 and "BEDA" not in said
    assert "ditolak)" in said and "WIB" in said

    done = [r for r in await world.opportunities() if r.state == "closed" and r.kind == "plan"]
    issued = next(r for r in await world.opportunities() if r.verdict == "issued")
    async with world.sessions() as s, s.begin():
        o = Opportunity
        await s.execute(update(o).where(o.id == done[0].id).values(result=done[0].result + 0.01))
        await s.execute(update(o).where(o.id == done[1].id).values(atr=done[1].atr * 1.01))
        await s.execute(update(o).where(o.id == issued.id).values(refs=[]))
        newest = max(r.closes_at for r in await world.rows(MarketRegime))
        await s.execute(
            update(MarketRegime).where(MarketRegime.closes_at == newest).values(trend="sideways", close=1)
        )
    _, checks = await verify(world.tracker, days=8, sample=3)
    wrong = {c.name.split(" ")[0]: c.wrong for c in checks if not c.ok}
    assert set(wrong) >= {"Regime", "Tiap", "Hasil", "Semua"}
    assert any(f"#{done[0].id} " in x for x in wrong["Hasil"]) and any(
        f"#{done[1].id} " in x for x in wrong["Tiap"]
    )


def reasons_of(r: Opportunity) -> set[tuple[str, str]]:
    return {(x["by"], x["code"]) for x in r.reasons}


async def test_the_api_reads_what_was_written(world: World) -> None:
    await world.begin()
    await world.hours(20)
    await world.hours(48, engine=False, every=12, find=False)
    app = create_app(Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32), world.sessions)
    rows = await world.opportunities()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as c:
        assert (await c.get("/api/opportunities")).status_code == 401
        seen: list[int] = []
        cursor = None
        while True:  # page by page, none twice and none left out
            q = {"limit": 7} | ({"before": cursor} if cursor else {})
            page = (await c.get("/api/opportunities", params=q, headers=R)).json()
            seen += [x["id"] for x in page["items"]]
            cursor = page["next"]
            if cursor is None:
                break
        assert seen == [r.id for r in reversed(rows)]
        assert (await c.get("/api/opportunities?before=x", headers=R)).status_code == 422
        only = (await c.get("/api/opportunities?verdict=rejected&market=futures&limit=200", headers=R)).json()
        assert {(x["verdict"], x["market"]) for x in only["items"]} == {("rejected", "futures")}
        assert all(x["reasons"][0]["text"] and x["strategy_name"] != x["strategy"] for x in only["items"])

        done = next(r for r in rows if r.state == "closed")
        one = (await c.get(f"/api/opportunities/{done.id}", headers=R)).json()
        assert (one["stages"][0]["stage"], one["stages"][-1]["stage"]) == ("found", "closed")
        assert one["result"] == done.result and one["costs"]["fee"] > 0 and one["facts"]
        assert (await c.get("/api/opportunities/999999999", headers=R)).status_code == 404

        s = (await c.get("/api/opportunities/summary", headers=R)).json()
        assert s["tracker"]["running"] is True and s["tracker"]["looked_until"]
        assert sum(x["found"] for x in s["strategies"]) == len(rows)
        refused = [r for r in rows if r.verdict == "rejected"]
        for x in s["reasons"]:
            code = (x["by"], x["code"])
            mine = [r for r in refused if r.market == x["market"] and code in reasons_of(r)]
            ended = [r.result for r in mine if r.state == "closed"]
            assert (x["found"], x["closed"]) == (len(mine), len(ended))
            assert x["alone"] == sum(len(r.reasons) == 1 for r in mine)
            assert x["mean_result"] == (pytest.approx(sum(ended) / len(ended)) if ended else None)
        regimes = (await c.get("/api/regime?market=futures&days=60", headers=R)).json()
        assert len(regimes) > 40 and regimes[0]["closes_at"] < regimes[-1]["closes_at"]
