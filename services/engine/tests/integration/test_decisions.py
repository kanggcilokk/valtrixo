"""The live decision engine on PostgreSQL: paper signals that wait for an entry zone, advice on held coins and
futures positions, and messages that go out once."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from itertools import pairwise
from typing import Any

import httpx
import numpy as np
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D
from tests.fake_futures import FakeFutures
from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.test_ai_api import READ, SECRET, WRITE, to_candles
from tests.synthetic import trending_15m
from valtrixo.ai.crypto import KeyBox
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.models import SymbolInfo
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    AssetDecision,
    DecisionEvent,
    FuturesSymbol,
    ModeTrade,
    NotificationLog,
    PortfolioTransaction,
    SetupRecord,
    Signal,
    SignalEngineState,
    SignalEvent,
    TradingJournal,
)
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision.service import setup_parts
from valtrixo.paper.live import CANDLES, SignalEngine
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import F64, STRATEGIES, Strategy, StrategySpec

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds
TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
KEYS = ("test_up", "test_down")
R, W = {"Authorization": f"Bearer {READ}"}, {"Authorization": f"Bearer {WRITE}"}


class FiresAt(Strategy):
    """A setup on the 15m candles in ``targets`` (closing a full hour), given as open times, on every pair."""

    def __init__(self, key: str, side: str) -> None:
        self.spec = StrategySpec(  # type: ignore[misc]
            key=key,
            name=f"Test {side}",
            version="1",
            description="fires on chosen candles",
            rules=("on the chosen candles",),
            params={},
            entry_timeframe=Timeframe.H1,
            default_preset="trend",
            side=side,
        )
        self.targets: set[int] = set()

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        f["t"] = (bars.open_time + HOUR_MS - BAR).astype(np.float64)

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        return {"chosen": np.isin(f["t"], [float(t) for t in self.targets])}


def join(a: Bars, rows: Sequence[tuple[float, float, float, float]]) -> Bars:
    x = np.array(rows, dtype=np.float64)
    t = int(a.open_time[-1]) + BAR * np.arange(1, len(rows) + 1, dtype=np.int64)
    return Bars(
        a.timeframe,
        np.concatenate([a.open_time, t]),
        np.concatenate([a.open, x[:, 0]]),
        np.concatenate([a.high, x[:, 1]]),
        np.concatenate([a.low, x[:, 2]]),
        np.concatenate([a.close, x[:, 3]]),
        np.concatenate([a.volume, np.full(len(rows), 1000.0)]),
    )


class World:
    """Coins with the same candles on Spot and futures. The newest stored candle closes on a full hour."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], last: int) -> None:
        self.sessions = sessions
        self.last = last
        self.now = last + BAR + 40_000
        self.telegram = FakeTelegram()
        self.futures = FakeFutures()
        self.bars: dict[str, Bars] = {}
        self.up, self.down = FiresAt("test_up", "long"), FiresAt("test_down", "short")
        self.engine = self.build()

    def build(self, **settings: Any) -> SignalEngine:
        options = {
            "DECISION_ENGINE_ENABLED": True,
            "OLD_ENGINE_MESSAGES_ENABLED": True,
            "DECISION_MIN_SCORE": 40,
            "AI_KEY_ENCRYPTION_SECRET": SECRET,
        }
        e = SignalEngine(
            Settings(**(options | settings)),
            self.sessions,
            telegram=self.telegram.client(),
            futures=self.futures.client(),
            clock=lambda: self.now,
        )
        e.recap = None  # its tests are elsewhere
        return e

    def price(self, symbol: str = "ETHUSDT") -> float:
        return float(self.bars[symbol].close[-1])

    async def store(self, symbol: str, since: int = 0, *, spot: bool = True, futures: bool = True) -> None:
        async with self.sessions() as s, s.begin():
            ids = await repo.asset_ids(s)
            for tf in TFS:
                b = self.bars[symbol] if tf is Timeframe.M15 else aggregate(self.bars[symbol], tf)
                # only what the engine reads, to keep the tests quick
                k = max(int(np.searchsorted(b.close_time, since, side="left")), len(b) - CANDLES[tf] - 5)
                b = Bars(tf, *(x[k:] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))
                if spot and symbol in ids:
                    await repo.upsert_closed_candles(s, to_candles(symbol, b), ids)
                if futures:
                    await frepo.upsert_candles(s, to_candles(symbol, b))

    async def step(
        self, moves: dict[str, tuple[float, float, float, float]] | None = None, **kw: Any
    ) -> dict:
        """One more closed 15m candle per coin (relative to its last close, or flat), processed."""
        before = self.last + BAR
        for symbol, b in self.bars.items():
            p = float(b.close[-1])
            o, h, lo, c = (moves or {}).get(symbol, (1.0, 1.0002, 0.9998, 1.0))
            self.bars[symbol] = join(b, [(p * o, p * h, p * lo, p * c)])
            await self.store(symbol, before, **kw)
        self.last += BAR
        self.now = self.last + BAR + 40_000
        self.futures.marks = {k: self.price(k) for k in self.bars}
        return await self.engine.process(self.last)

    async def to_the_hour(self) -> None:
        """Flat candles until the next processed one closes on a full hour."""
        while (self.last + 2 * BAR) % HOUR_MS:
            await self.step()

    async def records(self, tier: str = "proven", market: str = "spot", **changes: Any) -> None:
        async with self.sessions() as s, s.begin():
            for key in (k for k in KEYS if market == "futures" or k == "test_up"):
                s.add(
                    SetupRecord(
                        **{
                            "strategy_key": key,
                            "market": market,
                            "side": STRATEGIES[key].spec.side,
                            "engine_version": dr.ENGINE_VERSION,
                            "tier": tier,
                            "trades": 120,
                            "weeks": 60,
                            "mean_r": 0.2 if tier != "losing" else -0.2,
                            "low_r": 0.05,
                            "data_from": ms_to_datetime(self.now - 730 * DAY_MS),
                            "data_to": ms_to_datetime(self.now),
                        }
                        | changes
                    )
                )

    async def rows(self, model: Any) -> list[Any]:
        async with self.sessions() as s:
            return list((await s.execute(select(model).order_by(model.id))).scalars())

    async def decision(self, market: str, symbol: str, kind: str = "pair") -> AssetDecision | None:
        return next(
            (
                d
                for d in await self.rows(AssetDecision)
                if (d.market, d.symbol, d.kind) == (market, symbol, kind)
            ),
            None,
        )


def info(symbol: str) -> SymbolInfo:
    small = D("0.0001")
    base = symbol.removesuffix("USDT")
    return SymbolInfo(symbol, base, "USDT", "TRADING", True, D("0.01"), small, small, D(5), 8, 8)


@pytest.fixture
async def world(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, request: Any
) -> AsyncIterator[World]:
    last = now_ms() // HOUR_MS * HOUR_MS - 3 * HOUR_MS - BAR
    if (hour := getattr(request, "param", None)) is not None:  # this many hours after 00, 06, 12 or 18 UTC
        last = (now_ms() // (6 * HOUR_MS) - 2) * 6 * HOUR_MS + hour * HOUR_MS - BAR
    w = World(sessions, last)
    n = 8000
    for i, symbol in enumerate(("ETHUSDT", "BTCUSDT")):
        w.bars[symbol] = trending_15m(n, start=last - (n - 1) * BAR, seed=11 + i, drift=0.0001, wave=0.005)
    w.futures.contracts = {
        s: {"step": "0.001", "min_qty": "0.001", "min_notional": "5", "tick": "0.01"} for s in w.bars
    }
    async with sessions() as s, s.begin():
        await repo.upsert_assets(s, [info(x) for x in w.bars])
        for rank, symbol in enumerate(w.bars, 1):
            await s.execute(
                update(Asset).where(Asset.symbol == symbol).values(in_universe=True, universe_rank=rank)
            )
            s.add(contract(symbol, rank))
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.telegram_token_encrypted = KeyBox(SECRET).encrypt("telegram", TOKEN)
        cfg.telegram_chat_id, cfg.enabled = "42", True
    for symbol in w.bars:
        await w.store(symbol)
    w.futures.marks = {k: w.price(k) for k in w.bars}
    monkeypatch.setitem(STRATEGIES, "test_up", w.up)
    monkeypatch.setitem(STRATEGIES, "test_down", w.down)
    monkeypatch.setattr(dr, "SOURCES", KEYS)
    yield w


def contract(symbol: str, rank: int | None, **kw: Any) -> FuturesSymbol:
    values = {
        "symbol": symbol,
        "step_size": D("0.001"),
        "min_qty": D("0.001"),
        "min_notional": D(5),
        "tick_size": D("0.01"),
        "in_universe": rank is not None,
        "universe_rank": rank,
        "quote_volume_24h": D(300_000_000),
        "spread_bps": D(1),
    }
    return FuturesSymbol(**(values | kw))


# ----------------------------------------------------------------------------------------- new signals
async def test_nothing_is_signalled_before_the_records_exist(world: World) -> None:
    world.up.targets = {world.last}
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 0 and await world.rows(Signal) == []
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "WAIT" and "Rekam jejak" in " ".join(d.reasons)
    assert world.telegram.texts() == []


async def test_a_losing_strategy_and_a_low_score_stay_wait_with_the_reason(world: World) -> None:
    world.up.targets = {world.last}
    await world.records("losing")
    await world.engine.process(world.last)
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "WAIT" and "rugi di histori" in d.reasons[0]
    assert d.details["best"]["strategy"] == "test_up" and d.score is not None

    await world.records("proven")
    world.engine = world.build(DECISION_MIN_SCORE=99)
    await world.engine.process(world.last)
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "WAIT" and any("minimal 99" in r for r in d.reasons)
    assert await world.rows(Signal) == []


async def test_records_of_another_version_or_too_old_do_not_count(world: World) -> None:
    world.up.targets = {world.last}
    await world.records("proven", engine_version="0.9")
    await world.records("proven", created_at=ms_to_datetime(world.now) - timedelta(days=31))
    await world.engine.process(world.last)
    assert await world.rows(Signal) == []


async def test_a_signal_waits_for_its_zone_fills_and_completes_like_the_record_says(world: World) -> None:
    bar = world.last
    world.up.targets = {bar}
    await world.records()
    async with world.sessions() as s, s.begin():  # only ETH is ranked: one signal
        await s.execute(update(Asset).where(Asset.symbol == "BTCUSDT").values(universe_rank=None))
    summary = await world.engine.process(bar)
    assert summary["new_signals"] == 1
    (sig,) = await world.rows(Signal)
    price = world.price()
    assert sig.state == "PENDING_ENTRY" and sig.source == "engine" and sig.engine_version == dr.ENGINE_VERSION
    assert sig.setup_key == f"engine:test_up:ETHUSDT:{bar}" and sig.market == "spot" and sig.side == "long"
    atr = sig.indicator_snapshot["atr"]
    assert float(sig.entry_low) == pytest.approx(price - 0.5 * atr) and price < float(sig.entry_high)
    assert float(sig.stop_loss) == pytest.approx(price * 1.0006 - 2 * atr, rel=1e-6)
    assert sig.entry_until == ms_to_datetime(bar + 17 * BAR) and float(sig.risk_reward) > 2
    assert sum(p["points"] for p in sig.score_breakdown["parts"]) == pytest.approx(float(sig.score), abs=0.3)
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "BUY" and d.signal_id == sig.id
    (message,) = world.telegram.texts()
    for words in (
        "🟢 <b>BUY ETH</b> (PAPER)",
        "Entry  ",
        "Stop  ",
        "TP1",
        "bukan peluang menang",
        "120 trade",
    ):
        assert words in message

    # the same candle again: nothing new, nothing sent
    again = await world.engine.process(bar)
    assert again["new_signals"] == 0 and len(await world.rows(Signal)) == 1
    assert len(world.telegram.texts()) == 1

    # above the zone: it is not chased
    gap = float(sig.entry_high) / price + 0.004
    await world.step({"ETHUSDT": (gap, gap + 0.002, gap - 0.002, gap)})
    (sig,) = await world.rows(Signal)
    assert sig.state == "PENDING_ENTRY" and sig.paper_journal_id is None
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "BUY"

    # back in the zone: filled at the open, in the paper journal; the pair is not a BUY any more
    back = 1 / gap
    await world.step({"ETHUSDT": (back, back + 0.0005, back - 0.0005, back)})
    (sig,) = await world.rows(Signal)
    assert sig.state == "TRIGGERED"
    (trade,) = await world.rows(TradingJournal)
    assert trade.is_paper and trade.signal_id == sig.id and "engine" in trade.tags
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "WAIT" and "jangan dikejar" in d.reasons[0]
    entry = sig.position["entry_price"]

    # through both targets, then down to the trailing stop
    tp2 = float(sig.tp2)
    p = world.price()
    await world.step({"ETHUSDT": (1.0, tp2 / p * 1.002, 0.9999, tp2 / p)})
    p = world.price()
    await world.step({"ETHUSDT": (1.0, 1.001, entry / p, entry / p * 1.001)})
    (sig,) = await world.rows(Signal)
    assert sig.state == "COMPLETED" and float(sig.result_r) > 1
    states = [e.to_state for e in await world.rows(SignalEvent)]
    assert states == ["PENDING_ENTRY", "TRIGGERED", "TP1", "TP2", "COMPLETED"]
    texts = world.telegram.texts()
    assert [("masuk di" in t, "ditutup" in t) for t in texts[1:]].count((True, False)) == 1
    assert "ditutup, hasil" in texts[-1] and all("PAPER" in t for t in texts)

    # the record's simulation of the same candles gives the same trade
    b = world.bars["ETHUSDT"]
    i = int(np.searchsorted(b.open_time, bar))
    got = rec.simulate(b, i, "test_up", 1, atr, math.nan, rec.costs_for("spot", 0.1, None, 5), None)
    assert got is not None and got.entry_ms == int(trade.entry_time.timestamp() * 1000)
    assert got.r == pytest.approx(float(sig.result_r), rel=0.01)
    assert got.result * 100 == pytest.approx(float(sig.result_pct), rel=0.01)


async def test_no_entry_when_the_stop_is_touched_first_or_time_runs_out(world: World) -> None:
    world.up.targets = {world.last}
    await world.records()
    await world.engine.process(world.last)
    eth, btc = sorted(await world.rows(Signal), key=lambda s: s.setup_key, reverse=True)
    assert "ETHUSDT" in eth.setup_key and "BTCUSDT" in btc.setup_key
    crash = float(eth.stop_loss) / world.price() * 0.995
    up = float(btc.entry_high) / world.price("BTCUSDT") + 0.003
    await world.step(
        {"ETHUSDT": (crash, crash, crash - 0.01, crash), "BTCUSDT": (up, up + 0.001, up - 0.001, up)}
    )
    state = {s.setup_key.split(":")[2]: s for s in await world.rows(Signal)}
    assert state["ETHUSDT"].state == "INVALIDATED" and state["ETHUSDT"].closed_at is not None
    assert state["BTCUSDT"].state == "PENDING_ENTRY"
    for _ in range(16):
        await world.step()
    state = {s.setup_key.split(":")[2]: s for s in await world.rows(Signal)}
    assert state["BTCUSDT"].state == "EXPIRED" and await world.rows(TradingJournal) == []
    texts = world.telegram.texts()
    assert sum("menyentuh stop sebelum entry" in t for t in texts) == 1
    assert sum("tidak masuk zona entry" in t for t in texts) == 1
    assert len(texts) == 4  # two signals, two endings


async def test_open_paper_positions_are_limited_and_the_best_score_goes_first(world: World) -> None:
    world.up.targets = {world.last}
    await world.records()
    async with world.sessions() as s, s.begin():
        await trepo.update_risk_settings(s, {"max_open_positions": 1})
    await world.engine.process(world.last)
    (sig,) = await world.rows(Signal)
    chosen = sig.setup_key.split(":")[2]
    other = "BTCUSDT" if chosen == "ETHUSDT" else "ETHUSDT"
    a, b = await world.decision("spot", chosen), await world.decision("spot", other)
    assert a is not None and b is not None and a.score >= b.score
    assert a.decision == "BUY" and b.decision == "WAIT" and "sudah penuh" in b.reasons[-1]


@pytest.mark.parametrize("world", range(6), indirect=True)  # whatever the time of day
async def test_a_pair_with_late_data_keeps_its_decision_and_gets_no_signal(world: World) -> None:
    await world.records()
    await world.engine.process(world.last)
    first = await world.decision("spot", "ETHUSDT")
    assert first is not None and "Tidak ada setup" in first.reasons[0]
    await world.to_the_hour()
    world.up.targets = {world.last + BAR}
    summary = await world.step(spot=False)
    assert set(summary["decisions"]["spot"]["stale"]) == {"ETHUSDT", "BTCUSDT"}
    assert not [s for s in await world.rows(Signal) if s.market == "spot"]
    same = await world.decision("spot", "ETHUSDT")
    assert same is not None and same.data_as_of == first.data_as_of
    assert world.telegram.texts() == []  # one late hour is not worth a message
    for _ in range(8):
        await world.step(spot=False)
    health = [t for t in world.telegram.texts() if "telat" in t]
    assert len(health) == 1 and "Data Spot" in health[0]


@pytest.mark.parametrize(
    "world", [4], indirect=True
)  # the first warning comes just before 6-hour blocks change
async def test_a_warning_about_late_data_is_repeated_after_six_hours(world: World) -> None:
    await world.records()
    await world.engine.process(world.last)
    at = []
    for _ in range(4 * 15):
        n = len(world.telegram.texts())
        await world.step(spot=False)
        at += [world.last] * (len(world.telegram.texts()) - n)
    assert len(at) == 3 and all(b - a == 6 * HOUR_MS for a, b in pairwise(at))


async def test_futures_signals_use_futures_data_and_know_both_directions(world: World) -> None:
    world.down.targets = {world.last}
    await world.records(market="futures")
    async with world.sessions() as s, s.begin():  # Spot candles are not needed at all
        await s.execute(text("TRUNCATE market_candles"))
        await s.execute(
            update(FuturesSymbol).where(FuturesSymbol.symbol == "BTCUSDT").values(universe_rank=None)
        )
    await world.engine.process(world.last)
    (sig,) = await world.rows(Signal)
    assert sig.market == "futures" and sig.side == "short" and sig.direction == "SELL"
    assert float(sig.stop_loss) > world.price() > float(sig.tp1)
    assert sig.sizing["leverage"] >= 1 and float(sig.sizing["liquidation_price"]) > float(sig.stop_loss)
    d = await world.decision("futures", "ETHUSDT")
    assert d is not None and d.decision == "SHORT"
    message = world.telegram.texts()[-1]
    assert "🔴 <b>SHORT ETH</b> (PAPER)" in message and "Leverage" in message


async def test_the_same_setup_on_spot_and_futures_is_two_signals(world: World) -> None:
    """On 25 December 2026 the database refused the second one, again and again until the next candle, and the
    whole step of the 07:00 close with it."""
    for market in ("spot", "futures"):
        await world.records(market=market)
    world.up.targets = {world.last}
    summary = await world.engine.process(world.last)
    async with world.sessions() as s:
        state = await s.get(SignalEngineState, 1)
        assert state is not None and state.last_error is None and state.last_bar_open is not None
    signals = await world.rows(Signal)
    assert sorted((x.market, x.side) for x in signals if x.asset_id == signals[0].asset_id) == [
        ("futures", "long"),
        ("spot", "long"),
    ]
    assert "error" not in summary["decisions"] and len({x.setup_key for x in signals}) == len(signals)
    assert {setup_parts(x.setup_key) for x in signals} == {("test_up", world.last)}
    await world.step()  # and both are followed from there
    assert {x.state for x in await world.rows(Signal)} == {"TRIGGERED"}


async def test_no_futures_decisions_without_futures_prices(world: World) -> None:
    world.up.targets = {world.last}
    await world.records(market="futures")
    world.futures.refuse = 451
    summary = await world.engine.process(world.last)
    assert summary["decisions"]["futures"]["error"] and await world.rows(Signal) == []
    assert not [d for d in await world.rows(AssetDecision) if d.market == "futures"]


async def test_a_contract_without_a_spot_pair_gets_signals_and_stays_out_of_spot(world: World) -> None:
    world.bars["1000PEPEUSDT"] = world.bars["ETHUSDT"]
    async with world.sessions() as s, s.begin():
        s.add(contract("1000PEPEUSDT", 3))
        await s.execute(
            update(FuturesSymbol).where(FuturesSymbol.symbol != "1000PEPEUSDT").values(universe_rank=None)
        )
    await world.store("1000PEPEUSDT")
    world.futures.marks["1000PEPEUSDT"] = world.price("1000PEPEUSDT")
    world.up.targets = {world.last}
    await world.records(market="futures")
    await world.engine.process(world.last)
    (sig,) = await world.rows(Signal)
    assert sig.setup_key.split(":")[2] == "1000PEPEUSDT" and sig.market == "futures"
    asset = next(a for a in await world.rows(Asset) if a.symbol == "1000PEPEUSDT")
    assert asset.exchange_status == "FUTURES_ONLY" and not asset.is_spot_trading_allowed
    assert await world.decision("spot", "1000PEPEUSDT") is None


async def test_only_a_proven_forecast_counts_and_its_turn_is_told(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    view: list[dict[str, Any]] = []

    async def latest(_session: Any, market: str) -> list[dict[str, Any]]:
        return [r for r in view if r["market"] == market]

    monkeypatch.setattr("valtrixo.decision.service.fcrepo.latest", latest)

    def forecast(direction: str, edge: bool) -> dict[str, Any]:
        return {
            "market": "spot",
            "symbol": "ETHUSDT",
            "horizon": "24H",
            "q10": -0.05,
            "q90": 0.04,
            "direction": direction,
            "edge": edge,
            "valid_until": ms_to_datetime(world.now + 30 * DAY_MS),
        }

    world.up.targets = {world.last}
    await world.records()
    async with world.sessions() as s, s.begin():
        await s.execute(update(Asset).where(Asset.symbol == "BTCUSDT").values(universe_rank=None))
    view[:] = [forecast("BEARISH", True)]
    await world.engine.process(world.last)
    d = await world.decision("spot", "ETHUSDT")
    assert d is not None and d.decision == "WAIT" and any("Forecast" in r for r in d.reasons)

    view[:] = [forecast("BEARISH", False)]  # not proven: shown, but neutral
    await world.engine.process(world.last)
    (sig,) = await world.rows(Signal)
    assert sig.forecast["agreement"] == "none" and sig.forecast["ranges"][0]["direction"] is None
    part = next(p for p in sig.score_breakdown["parts"] if p["code"] == "forecast")
    assert part["points"] == 12.5

    view[:] = [forecast("BEARISH", True)]
    await world.to_the_hour()
    await world.step()
    told = [t for t in world.telegram.texts() if "berlawanan arah" in t]
    assert len(told) == 1 and "BUY" in told[0]


# --------------------------------------------------------------------------- held coins and positions
def buy(world: World, quantity: str, price: float, days_ago: float, **kw: Any) -> PortfolioTransaction:
    values = {
        "kind": "BUY",
        "asset": "ETH",
        "quantity": D(quantity),
        "price": D(round(price, 4)),
        "executed_at": ms_to_datetime(world.now) - timedelta(days=days_ago),
    }
    return PortfolioTransaction(**(values | kw))


async def test_the_general_advice_is_only_for_what_follows_no_signal(world: World) -> None:
    at = ms_to_datetime(world.now) - timedelta(hours=6)
    signal = ModeTrade(
        mode="spot_hours",
        version=mo.MODES_VERSION,
        market="spot",
        symbol="ETHUSDT",
        side="long",
        state="open",
        taken=True,
        signal_at=at,
        first_at=at,
        price=world.price(),
        atr=world.price() * 0.05,
        value=0.1,
        share=0.1,
        stop_distance=0.1,
    )
    async with world.sessions() as s, s.begin():
        s.add(signal)
        await s.flush()
        s.add(buy(world, "2", world.price() * 0.9, 20))
        s.add(buy(world, "1", world.price(), 0.1, mode_trade_id=signal.id))
        link = signal.id
    await world.engine.process(world.last)
    held = {d.ref_id: d for d in await world.rows(AssetDecision) if d.kind == "holding"}
    assert set(held) == {0, link}
    assert held[0].details["quantity"] == "2" and "stage" not in held[0].details
    assert held[link].details["quantity"] == "1" and held[link].details["stage"] == "open"
    # all that is left belongs to the signal: the general advice stops, that of the signal goes on
    async with world.sessions() as s, s.begin():
        s.add(buy(world, "2", world.price(), 0.01, kind="SELL"))
    await world.step()
    held = {d.ref_id: d for d in await world.rows(AssetDecision) if d.kind == "holding"}
    assert set(held) == {link}


async def test_held_coins_get_hold_then_sell_and_the_portfolio_is_never_touched(world: World) -> None:
    async with world.sessions() as s, s.begin():
        s.add(buy(world, "2", world.price(), 0.5))
    await world.engine.process(world.last)
    d = await world.decision("spot", "ETHUSDT", "holding")
    assert d is not None and d.decision == "HOLD" and d.details["quantity"] == "2"
    assert await world.decision("spot", "BTCUSDT", "holding") is None  # not held: no HOLD or SELL
    await world.step()
    assert world.telegram.texts() == []  # HOLD is never sent

    fall = d.details["line"] / world.price() * 0.99
    await world.step({"ETHUSDT": (1.0, 1.0, fall, fall)})
    d = await world.decision("spot", "ETHUSDT", "holding")
    assert d is not None and d.decision == "FULL_SELL"
    (message,) = world.telegram.texts()
    assert "JUAL SEMUA ETH" in message and "Jual <b>2 ETH (100%)</b>" in message
    await world.step()
    assert len(world.telegram.texts()) == 1
    assert len(await world.rows(PortfolioTransaction)) == 1 and await world.rows(TradingJournal) == []
    assert await world.rows(Signal) == []

    async with world.sessions() as s, s.begin():  # the owner records the sale: the advice stops
        s.add(buy(world, "2", world.price(), 0, kind="SELL"))
    await world.step()
    assert await world.decision("spot", "ETHUSDT", "holding") is None
    trail = [(e.from_decision, e.to_decision) for e in await world.rows(DecisionEvent) if e.kind == "holding"]
    assert trail == [(None, "HOLD"), ("HOLD", "FULL_SELL"), ("FULL_SELL", None)]


async def journal(world: World, **kw: Any) -> int:
    async with world.sessions() as s, s.begin():
        asset = await trepo.asset_by_symbol(s, "ETHUSDT")
        assert asset is not None
        row = await trepo.create_entry(
            s,
            {
                "asset_id": asset.id,
                "is_paper": False,
                "market": "futures",
                "side": "long",
                "leverage": 3,
                "entry_time": ms_to_datetime(world.now) - timedelta(days=1),
                "entry_price": D(round(world.price(), 4)),
                "quantity": D(1),
                "stop_loss": D(round(world.price() * 0.97, 4)),
                "take_profit": None,
                "fees": D(0),
            }
            | kw,
        )
        return row.id


async def test_journal_positions_get_hold_or_close_and_spot_holdings_do_not_mix(world: World) -> None:
    first = await journal(world)
    await journal(world, is_paper=True)  # paper trades get no advice of their own
    await world.engine.process(world.last)
    rows = [d for d in await world.rows(AssetDecision) if d.kind == "position"]
    assert [(d.ref_id, d.decision, d.market) for d in rows] == [(first, "HOLD_LONG", "futures")]
    assert await world.decision("spot", "ETHUSDT", "holding") is None

    await world.step({"ETHUSDT": (1.0, 1.0, 0.96, 0.965)})
    d = await world.decision("futures", "ETHUSDT", "position")
    assert d is not None and d.decision == "CLOSE_LONG" and "stop di Jurnal" in d.reasons[0]
    (message,) = world.telegram.texts()
    assert "TUTUP LONG ETH" in message and "PAPER" not in message
    trade = next(t for t in await world.rows(TradingJournal) if t.id == first)
    assert trade.exit_time is None  # the engine never closes the owner's trade

    async with world.sessions() as s, s.begin():
        await trepo.update_entry(
            s, first, {"exit_time": ms_to_datetime(world.now), "exit_price": D(1), "realized_pnl": D(-1)}
        )
    await world.step()
    assert await world.decision("futures", "ETHUSDT", "position") is None


# ------------------------------------------------------------------------------------------- messages
async def test_messages_wait_for_telegram_and_respect_the_switches(world: World) -> None:
    world.up.targets = {world.last}
    await world.records()
    world.telegram.fail_send = "Bad Gateway"
    await world.engine.process(world.last)
    states = {m.status for m in await world.rows(NotificationLog)}
    assert states == {"queued"} and world.telegram.texts() == []
    world.telegram.fail_send = None
    assert await world.engine.messenger.flush() == 0  # pausing after the failure
    world.now += 61_000
    assert await world.engine.messenger.flush() == 2
    assert {m.status for m in await world.rows(NotificationLog)} == {"sent"}
    assert await world.engine.messenger.flush() == 0

    async with world.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(notify_exits=False))
    await world.step()  # both signals fill
    newest = (await world.rows(NotificationLog))[-1]
    assert newest.kind == "exit" and newest.status == "muted" and len(world.telegram.texts()) == 2


async def test_signals_of_the_old_engine_go_on_without_telegram(world: World) -> None:
    world.engine = world.build(OLD_ENGINE_MESSAGES_ENABLED=False)
    world.up.targets = {world.last}
    await world.records()
    await world.engine.process(world.last)
    await world.step()  # both signals fill
    assert {s.state for s in await world.rows(Signal)} == {"TRIGGERED"}
    async with world.sessions() as s, s.begin():
        await drepo.queue_message(s, "forecast:1:2026-01-01:0", "decision", "old engine")
        await drepo.queue_message(s, "decision:spot:ETHUSDT:holding:x", "decision", "held coin")
        await drepo.queue_message(s, "mode:1:new", "signal", "trading mode")
    await world.engine.messenger.flush()
    assert world.telegram.texts() == ["held coin", "trading mode"]
    old = [m for m in await world.rows(NotificationLog) if m.fingerprint.startswith(("signal:", "forecast:"))]
    assert len(old) == 5  # two signals, two entries, a forecast
    assert {(m.status, m.error) for m in old} == {("muted", "notif mesin lama dimatikan")}


async def test_an_old_signal_message_is_not_sent_late(world: World) -> None:
    async with world.sessions() as s, s.begin():
        assert await drepo.queue_message(s, "signal:1:new", "signal", "old")
        assert not await drepo.queue_message(s, "signal:1:new", "signal", "again")
    world.now = now_ms() + 2 * HOUR_MS
    assert await world.engine.messenger.flush() == 0
    (m,) = await world.rows(NotificationLog)
    assert m.status == "muted" and m.text == "old"


async def test_switched_off_the_engine_writes_nothing(world: World) -> None:
    world.up.targets = {world.last}
    await world.records()
    world.engine = world.build(DECISION_ENGINE_ENABLED=False)
    summary = await world.engine.process(world.last)
    assert "decisions" not in summary and await world.rows(Signal) == []
    assert await world.rows(AssetDecision) == [] and world.telegram.texts() == []


async def test_a_failure_leaves_no_half_decisions_and_paper_goes_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.up.targets = {world.last}
    await world.records()

    async def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("boom")

    assert world.engine.decisions is not None
    monkeypatch.setattr(world.engine.decisions, "_positions", broken)
    summary = await world.engine.process(world.last)
    assert await world.rows(Signal) == [] and await world.rows(NotificationLog) == []
    assert summary["new_signals"] == 0 and "boom" in summary["decisions"]["error"]
    assert summary["modes"]  # the PAPER modes had their turn
    async with world.sessions() as s:
        state = await s.get(SignalEngineState, 1)
        assert state is not None and "boom" in (state.last_error or "")
        assert state.last_bar_open == ms_to_datetime(world.last)  # not tried again every few seconds
    monkeypatch.undo()


async def test_the_decision_history_is_append_only(world: World) -> None:
    await world.engine.process(world.last)
    async with world.sessions() as s:
        with pytest.raises(DBAPIError):
            async with s.begin():
                await s.execute(text("UPDATE decision_events SET to_decision='BUY'"))


# ------------------------------------------------------------------------------------------------ API
@pytest.fixture
async def api(world: World) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        API_READ_TOKEN=READ,
        API_WRITE_TOKEN=WRITE,
        API_WS_TICKET_SECRET="s" * 32,
        AI_KEY_ENCRYPTION_SECRET=SECRET,
        DECISION_ENGINE_ENABLED=True,
    )
    app = create_app(settings, world.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_the_api_shows_decisions_with_reasons_and_paper_results_apart(
    world: World, api: httpx.AsyncClient
) -> None:
    assert (await api.get("/api/decisions")).status_code == 401
    empty = (await api.get("/api/performance/signals", headers=R)).json()
    assert empty["started_at"] is None and empty["markets"]["spot"]["signals"] == 0
    assert (await api.get("/api/decisions", headers=R)).json()["records_ready"] == {
        "spot": False,
        "futures": False,
    }

    async with world.sessions() as s, s.begin():
        s.add(buy(world, "2", world.price(), 0.5))
        s.add(
            SetupRecord(
                strategy_key="engine",
                market="spot",
                side="long",
                engine_version=dr.ENGINE_VERSION,
                tier="report",
                trades=140,
                weeks=57,
                data_from=ms_to_datetime(world.now - 540 * DAY_MS),
                data_to=ms_to_datetime(world.now),
                details={"engine": {"return_pct": 21.6}},
            )
        )
    world.up.targets = {world.last}
    await world.records()
    await world.engine.process(world.last)
    got = (await api.get("/api/decisions", headers=R)).json()
    assert got["enabled"] and got["records_ready"]["spot"] and got["last_error"] is None
    spot = [d for d in got["decisions"] if d["market"] == "spot"]
    assert [d["kind"] for d in spot] == ["holding", "pair", "pair"] and spot[1]["decision"] == "BUY"
    assert spot[1]["details"]["best"]["score"]["parts"] and spot[1]["signal_id"]
    only = (await api.get("/api/decisions?market=futures", headers=R)).json()["decisions"]
    assert {d["market"] for d in only} == {"futures"}
    held = (await api.get("/api/decisions?held=true", headers=R)).json()["decisions"]
    assert held and "pair" not in {d["kind"] for d in held}

    records = (await api.get("/api/decisions/records", headers=R)).json()
    first = records["markets"][0]
    assert first["market"] == "spot" and first["report"] == {"engine": {"return_pct": 21.6}}
    assert [r["strategy_key"] for r in first["records"]] == ["test_up"] and records["evaluation"] is None

    trail = (await api.get("/api/decisions/ETHUSDT/history?market=spot", headers=R)).json()
    assert {(e["kind"], e["to_decision"]) for e in trail} == {("pair", "BUY"), ("holding", "HOLD")}

    signals = (await api.get("/api/signals?status=open", headers=R)).json()
    engine = signals["signals"][0]
    assert engine["source"] == "engine" and engine["state"] == "PENDING_ENTRY" and engine["entry_until"]
    assert engine["score_breakdown"]["total"] == engine["score"] and signals["stats"] == {}

    perf = (await api.get("/api/performance/signals", headers=R)).json()
    assert perf["started_at"] and perf["markets"]["spot"]["waiting"] == 2
    assert not perf["markets"]["spot"]["enough"] and perf["markets"]["spot"]["mean_r"] is None

    log = (await api.get("/api/notifications", headers=R)).json()
    assert len(log) == 2 and log[0]["status"] == "sent" and log[0]["kind"] == "signal"


async def test_the_modes_test_is_served_in_a_fixed_order(world: World, api: httpx.AsyncClient) -> None:
    empty = (await api.get("/api/decisions/modes", headers=R)).json()
    assert empty["modes"] == [] and empty["measured_at"] is None
    async with world.sessions() as s, s.begin():
        for m in reversed(mo.MODES):
            s.add(
                SetupRecord(
                    strategy_key=mo.row_key(m),
                    market=m.market,
                    side="long" if m.side > 0 else "short",
                    engine_version=mo.MODES_VERSION,
                    tier="report",
                    trades=1,
                    weeks=1,
                    data_from=ms_to_datetime(world.now - DAY_MS),
                    data_to=ms_to_datetime(world.now),
                    details={"mode": m.key, "random": {"beaten": 0.9, "totals_pct": [1.0] * 200}},
                )
            )
    got = (await api.get("/api/decisions/modes", headers=R)).json()
    assert [r["mode"] for r in got["modes"]] == [m.key for m in mo.MODES] and got["measured_at"]
    assert all(r["random"] == {"beaten": 0.9} for r in got["modes"])
    # the test gives no permission to anything: the engine still has no records
    ready = (await api.get("/api/decisions", headers=R)).json()["records_ready"]
    assert ready == {"spot": False, "futures": False}


async def test_paper_results_need_enough_trades(world: World, api: httpx.AsyncClient) -> None:
    world.up.targets = {world.last}
    await world.records()
    await world.engine.process(world.last)
    async with world.sessions() as s, s.begin():
        (first, *_rest) = (await s.execute(select(Signal).order_by(Signal.id))).scalars()
        columns = [
            c.name for c in Signal.__table__.columns if c.name not in ("id", "setup_key", "created_at")
        ]
        base = {c: getattr(first, c) for c in columns}
        for i in range(30):
            s.add(
                Signal(
                    **base
                    | {
                        "setup_key": f"engine:test_up:ETHUSDT:{i}",
                        "state": "COMPLETED" if i % 2 else "STOPPED",
                        "result_r": D(2) if i % 2 else D(-1),
                        "closed_at": ms_to_datetime(world.now + i * 60_000),
                    }
                )
            )
    spot = (await api.get("/api/performance/signals", headers=R)).json()["markets"]["spot"]
    assert spot["trades"] == 30 and spot["enough"] and spot["waiting"] == 2
    assert spot["win_rate"] == 0.5 and spot["mean_r"] == 0.5 and spot["profit_factor"] == 2
    assert spot["total_r"] == 15 and spot["max_drawdown_r"] == 1


async def test_the_telegram_switch_for_decisions(world: World, api: httpx.AsyncClient) -> None:
    before = (await api.get("/api/alerts/settings", headers=R)).json()
    assert before["notify_decisions"] is True
    kept = await api.put("/api/alerts/telegram", headers=W, json={"enabled": True})
    assert kept.json()["notify_decisions"] is True
    off = await api.put("/api/alerts/telegram", headers=W, json={"enabled": True, "notify_decisions": False})
    assert off.json()["notify_decisions"] is False


async def test_futures_only_contracts_are_refused_as_spot_pairs(world: World, api: httpx.AsyncClient) -> None:
    async with world.sessions() as s, s.begin():
        s.add(contract("1000PEPEUSDT", None))
    trade = {
        "symbol": "1000PEPEUSDT",
        "market": "futures",
        "side": "long",
        "leverage": 2,
        "entry_time": ms_to_datetime(world.now).isoformat(),
        "entry_price": "0.01",
        "quantity": "1000",
    }
    made = await api.post("/api/journal", headers=W, json=trade)
    assert made.status_code == 201, made.text
    as_spot = trade | {"market": "spot", "leverage": None}
    refused = await api.post("/api/journal", headers=W, json=as_spot)
    assert refused.status_code == 400 and "Futures" in refused.text
    async with world.sessions() as s:  # its candles are kept, although it is not in the universe
        assert await frepo.position_symbols(s) == ["1000PEPEUSDT"]
