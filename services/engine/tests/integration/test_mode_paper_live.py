"""The modes' PAPER trades on PostgreSQL: decided once a day, followed on live candles, one message each, and
never in the way of the decision engine."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fake_futures import FakeFutures
from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.test_ai_api import READ, SECRET, to_candles
from tests.integration.test_decisions import contract, info
from valtrixo.ai.crypto import KeyBox
from valtrixo.api.links import check_link
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    ModeState,
    ModeTrade,
    NotificationLog,
    SetupRecord,
    Signal,
    SignalEngineState,
)
from valtrixo.decision import modes as mo
from valtrixo.decision import paper_service as ps
from valtrixo.paper.live import SignalEngine
from valtrixo.signals.bars import Bars

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds
R = {"Authorization": f"Bearer {READ}"}
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
POTENTIAL = {
    "trades": 300,
    "stop_pct": -10.0,
    "win": 0.4,
    "up_pct": [5.0, 20.0],
    "down_pct": [-10.0, -4.0],
    "up_days": [7.0, 7.0],
    "down_days": [2.0, 5.0],
    "average_pct": 2.0,
}


def one(tf: Timeframe, t: int, o: float, h: float, lo: float, c: float, v: float) -> Bars:
    return Bars(tf, np.array([t], dtype=np.int64), *(np.array([x]) for x in (o, h, lo, c, v)))


class World:
    """Three coins with daily candles up to midnight and 15m candles from then on."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions
        self.day = now_ms() // DAY_MS * DAY_MS - 5 * DAY_MS  # the daily close that is decided on first
        self.now = self.day
        self.last = dict.fromkeys(COINS, 0.0)
        self.today: dict[str, list[float]] = {}
        self.telegram, self.futures = FakeTelegram(), FakeFutures()
        self.futures.contracts = {
            s: {"step": "0.001", "min_qty": "0.001", "min_notional": "5", "tick": "0.01"} for s in COINS
        }
        self.engine = self.build()

    def build(self, **settings: Any) -> SignalEngine:
        options = {"DECISION_ENGINE_ENABLED": True, "AI_KEY_ENCRYPTION_SECRET": SECRET}
        e = SignalEngine(
            Settings(**(options | settings)),
            self.sessions,
            telegram=self.telegram.client(),
            futures=self.futures.client(),
            clock=lambda: self.now + 40_000,
        )
        e.decisions = e.recap = None  # their own tests are elsewhere
        return e

    async def put(self, symbol: str, b: Bars) -> None:
        async with self.sessions() as s, s.begin():
            await repo.upsert_closed_candles(s, to_candles(symbol, b), await repo.asset_ids(s))
            await frepo.upsert_candles(s, to_candles(symbol, b))

    async def history(self, symbol: str, closes: np.ndarray, volume: float) -> None:
        n = len(closes)
        t = self.day - DAY_MS * np.arange(n, 0, -1, dtype=np.int64)
        o = np.concatenate([[closes[0]], closes[:-1]])
        top, bottom = np.maximum(o, closes) * 1.01, np.minimum(o, closes) * 0.99
        await self.put(symbol, Bars(Timeframe.D1, t, o, top, bottom, closes, np.full(n, volume / closes)))
        self.last[symbol] = float(closes[-1])

    async def step(self, moves: dict[str, float] | None = None, bars: int = 1) -> dict[str, Any]:
        """One more 15m candle per coin, ``moves`` times the last close, then the engine's step. The day's
        candle is stored when it ends. ``bars`` more than one skips the engine's steps in between."""
        out: dict[str, Any] = {}
        for i in range(bars):
            t = self.now
            for symbol in COINS:
                before = self.last[symbol]
                p = before * ((moves or {}).get(symbol, 1.0) if i == 0 else 1.0)
                high, low = max(before, p) * 1.0005, min(before, p) * 0.9995
                await self.put(symbol, one(Timeframe.M15, t, before, high, low, p, 1000.0))
                d = self.today.setdefault(symbol, [before, high, low, p])
                d[1:] = [max(d[1], high), min(d[2], low), p]
                self.last[symbol] = p
                if (t + BAR) % DAY_MS == 0:
                    start = t + BAR - DAY_MS
                    await self.put(symbol, one(Timeframe.D1, start, *d, 2e8 / p))  # type: ignore[arg-type]
                    del self.today[symbol]
            self.now = t + BAR
            self.futures.marks = dict(self.last)
            if i == bars - 1:
                out = await self.engine.process(t)
        return out

    async def close(self) -> dict[str, Any]:
        """The engine's step at the first midnight, for which the daily candles are there already."""
        for symbol in COINS:
            p = self.last[symbol]
            await self.put(symbol, one(Timeframe.M15, self.now - BAR, p, p, p, p, 1000.0))
        self.futures.marks = dict(self.last)
        return await self.engine.process(self.now - BAR)

    async def next_midnight(self, moves: dict[str, float] | None = None) -> dict[str, Any]:
        return await self.step(moves, bars=(DAY_MS - self.now % DAY_MS) // BAR)

    async def report(
        self, mode: str = "spot_weeks", verdict: str = "paper", checks: Any = (), **kw: Any
    ) -> None:
        details = {
            "checks": list(checks),
            "mode": mode,
            "verdict": verdict,
            "potential": POTENTIAL,
            "win_rate": 0.4,
            "average_pct": 2.0,
            "account": {"yearly_pct": 14.0, "max_drawdown_pct": 26.0},
        }
        async with self.sessions() as s, s.begin():
            s.add(
                SetupRecord(
                    **{
                        "strategy_key": f"mode:{mode}",
                        "market": "futures" if mode.startswith("futures") else "spot",
                        "side": "long",
                        "engine_version": mo.MODES_VERSION,
                        "tier": "report",
                        "trades": 300,
                        "weeks": 150,
                        "data_from": ms_to_datetime(self.day - 1000 * DAY_MS),
                        "data_to": ms_to_datetime(self.day),
                        "details": details,
                    }
                    | kw
                )
            )

    async def rows(self, model: Any) -> list[Any]:
        async with self.sessions() as s:
            return list((await s.execute(select(model))).scalars())

    async def trades(self, mode: str = "spot_weeks") -> dict[str, ModeTrade]:
        found = sorted(await self.rows(ModeTrade), key=lambda t: t.id)
        return {t.symbol: t for t in found if t.mode == mode}


# a little up and down every day: a coin that hardly moves counts as a stablecoin
WIGGLE = 1 + 0.004 * np.where(np.arange(260) % 2, 1, -1)
RISING, FALLING = np.linspace(100, 200, 260) * WIGGLE, np.linspace(200, 100, 260) * WIGGLE


@pytest.fixture
async def world(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[World]:
    w = World(sessions)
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
    yield w


async def healthy(w: World) -> None:
    await w.history("BTCUSDT", RISING, 9e8)
    await w.history("ETHUSDT", RISING / 10, 5e8)
    await w.history("SOLUSDT", np.concatenate([RISING, [170.0]])[1:], 2e8)  # fell back: no trend


# ------------------------------------------------------------------------------------------------ rules
async def test_a_mode_that_did_not_pass_gives_nothing(world: World) -> None:
    await healthy(world)
    await world.report(verdict="failed")
    await world.report(engine_version="3.0-uji")
    await world.close()
    assert await world.rows(ModeTrade) == [] and await world.rows(ModeState) == []
    assert world.telegram.texts() == []


async def test_a_long_term_trade_from_signal_to_sale(world: World) -> None:
    await healthy(world)
    await world.report()
    await world.report(verdict="failed")  # a later weekly test that just misses does not stop the comparison
    await world.close()
    t = await world.trades()
    assert set(t) == {"BTCUSDT", "ETHUSDT"} and all(x.taken and x.state == "waiting" for x in t.values())
    eth = t["ETHUSDT"]
    assert eth.signal_at == eth.first_at == ms_to_datetime(world.day) and eth.price == pytest.approx(20.08)
    assert eth.share == pytest.approx(min(0.01 / eth.stop_distance, 0.20))
    assert eth.potential["up_pct"][1] == pytest.approx(20.0 * eth.stop_distance / 0.10, abs=0.01)
    start, *signals = world.telegram.texts()
    assert "Uji coba mode dimulai" in start and "di atas rata-rata" in start
    assert [("BUY BTC" in x, "BUY ETH" in x) for x in signals] == [(True, False), (False, True)]
    assert "jangka panjang" in signals[0] and "40 dari 100" in signals[0]

    # bought at the next open; the same candle again changes nothing
    await world.step()
    eth = (await world.trades())["ETHUSDT"]
    assert eth.state == "open" and eth.entry_price == pytest.approx(20.08 * 1.0006, rel=1e-6)
    entry = (eth.entry_at, eth.entry_price)
    await world.engine.process(world.now - BAR)
    world.engine = world.build()  # a restart
    await world.step(bars=8)
    assert len(await world.rows(ModeTrade)) == 2 and len(world.telegram.texts()) == 3

    # two days later ETH drops below half of its horizons: sold at the close of that day
    await world.next_midnight()
    assert ((await world.trades())["ETHUSDT"]).state == "open"
    await world.next_midnight({"ETHUSDT": 0.94})
    t = await world.trades()
    eth = t["ETHUSDT"]
    assert (eth.entry_at, eth.entry_price) == entry
    assert (
        eth.state == "closed" and eth.exit_reason == "trend" and eth.result == pytest.approx(-0.063, abs=2e-3)
    )
    assert t["BTCUSDT"].state == "open" and len(t["BTCUSDT"].marks) == 2
    last = world.telegram.texts()[-1]
    assert "JUAL ETH, hasil -6.3%" in last and "trend-nya patah" in last
    # it is not bought again while its trend is broken
    await world.next_midnight()
    assert len(await world.rows(ModeTrade)) == 2


async def test_a_stop_is_reported_the_same_quarter_hour(world: World) -> None:
    await healthy(world)
    await world.report()
    await world.close()
    await world.step()
    await world.step({"BTCUSDT": 0.80})
    btc = (await world.trades())["BTCUSDT"]
    assert btc.state == "closed" and btc.exit_reason == "stop" and btc.exit_at == ms_to_datetime(world.now)
    assert (
        btc.exit_price == pytest.approx(200.8 - 3 * btc.atr)
        and "kena stop loss" in world.telegram.texts()[-1]
    )


async def test_a_weak_market_waits_and_says_when_it_turns(world: World) -> None:
    await world.history("BTCUSDT", np.concatenate([FALLING, np.linspace(100, 128, 30)]), 9e8)
    await world.history("ETHUSDT", RISING / 10, 5e8)
    await world.history("SOLUSDT", RISING, 2e8)
    await world.report("spot_days")
    await world.report()
    await world.close()
    assert await world.rows(ModeTrade) == []
    states = {s.mode: s for s in await world.rows(ModeState)}
    assert set(states) == {"spot_days", "spot_weeks"} and states["spot_weeks"].strong is False
    (start,) = world.telegram.texts()
    assert "di bawah rata-rata" in start and "tidak ada sinyal baru" in start
    await world.next_midnight({"BTCUSDT": 1.4})  # above its average now
    texts = world.telegram.texts()
    assert "Pasar sehat lagi" in texts[1] and {t.mode for t in await world.rows(ModeTrade)} >= {"spot_weeks"}
    assert sum("Pasar" in x for x in texts) == 1


async def test_a_day_is_decided_once_and_not_hours_too_late(world: World) -> None:
    await healthy(world)
    await world.report()
    world.now += 2 * HOUR_MS  # switched on at 02:00 UTC: the first decision is at the next close
    await world.close()
    (state,) = await world.rows(ModeState)
    assert await world.rows(ModeTrade) == [] and "berikutnya" in state.note
    await world.next_midnight()
    assert set(await world.trades()) == {"BTCUSDT", "ETHUSDT"}


async def test_the_account_limits_decide_what_is_sent(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mo, "MAX_POSITIONS", 1)
    await healthy(world)
    await world.report()
    await world.close()
    t = await world.trades()
    assert t["BTCUSDT"].taken and not t["ETHUSDT"].taken  # BTC trades most
    assert not any("ETH" in x for x in world.telegram.texts())
    await world.step({"ETHUSDT": 0.5})
    await world.step({"ETHUSDT": 0.5})
    assert (await world.trades())["ETHUSDT"].state == "closed"  # still followed, silently
    assert not any("ETH" in x for x in world.telegram.texts())


async def test_an_error_in_the_modes_leaves_the_rest_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await healthy(world)
    await world.report()

    async def broken(*_a: Any, **_k: Any) -> int:
        raise RuntimeError("rusak")

    monkeypatch.setattr(ps.ModesPaper, "_decide", broken)
    out = await world.close()
    assert "rusak" in out["modes"]["spot_weeks"]["error"]
    (state,) = await world.rows(SignalEngineState)
    assert state.last_error is None and state.last_bar_open == ms_to_datetime(world.now - BAR)
    assert await world.rows(ModeState) == []  # undone, so the next candle tries the day again
    monkeypatch.undo()
    await world.step()
    assert set(await world.trades()) == {"BTCUSDT", "ETHUSDT"}


# ------------------------------------------------------------------------------------- short-term trades
async def test_a_short_term_signal_in_both_markets_warns_against_doubling(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await healthy(world)
    await world.report("spot_days")
    await world.report("futures_days_long")

    async def found(_self: Any, _s: Any, m: mo.Mode, coins: dict[str, Bars], _day: int) -> list[Any]:
        assert set(coins) == set(COINS)
        return [ps._Candidate("SOLUSDT", 170.0, 8.0, 1e8)]

    monkeypatch.setattr(ps.ModesPaper, "_days", found)
    await world.close()
    _start, spot, futures = world.telegram.texts()
    assert "BUY SOL" in spot and "TP1" in spot and "Ditutup paling lambat" in spot
    assert "LONG SOL" in futures and "Pilih salah satu" in futures
    await world.step()
    for mode in ("spot_days", "futures_days_long"):
        t = (await world.trades(mode))["SOLUSDT"]
        assert t.state == "open" and t.entry_at == ms_to_datetime(world.day)
    async with world.sessions() as s:  # their candles stay followed, also outside the universe
        assert (
            await mrepo.running_symbols(s, "spot") == await mrepo.running_symbols(s, "futures") == ["SOLUSDT"]
        )
    # the futures trade closes only once its funding is known
    world.futures.refuse = 451
    await world.step({"SOLUSDT": 0.85})
    assert (await world.trades("spot_days"))["SOLUSDT"].state == "closed"
    assert (await world.trades("futures_days_long"))["SOLUSDT"].state == "open"
    world.futures.refuse = None
    await world.step()
    t = (await world.trades("futures_days_long"))["SOLUSDT"]
    assert t.state == "closed" and t.exit_reason == "stop" and t.result == pytest.approx(-0.096, abs=5e-3)
    assert {m.kind for m in await world.rows(NotificationLog)} == {"decision", "signal", "exit"}


async def test_a_mode_that_passes_later_joins_and_shorts_only_a_healthy_market(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await healthy(world)
    await world.report()

    async def found(_self: Any, _s: Any, m: mo.Mode, _coins: dict[str, Bars], _day: int) -> list[Any]:
        return [ps._Candidate("SOLUSDT", 170.0, 8.0, 1e8)] if m.side < 0 else []

    monkeypatch.setattr(ps.ModesPaper, "_days", found)
    await world.close()
    await world.report("futures_days_fade")  # its history test passes a little later the same night
    await world.step()
    t = (await world.trades("futures_days_fade"))["SOLUSDT"]
    assert t.side == "short" and t.stop > t.price > t.targets[0]
    texts = world.telegram.texts()
    assert sum("ikut uji coba" in x for x in texts) == 1 and "SHORT SOL" in texts[-1]
    await world.step({"SOLUSDT": 1.15})
    await world.step()
    t = (await world.trades("futures_days_fade"))["SOLUSDT"]
    assert t.state in ("missed", "closed") and (t.result or 0) <= 0

    # BTC falls below its average: no more shorts, although shorting a weak market sounds right
    before = [x.id for x in await world.rows(ModeTrade) if x.mode == "futures_days_fade"]
    await world.next_midnight({"BTCUSDT": 0.5})
    states = {s.mode: s.strong for s in await world.rows(ModeState)}
    assert states["futures_days_fade"] is False
    assert before == [x.id for x in await world.rows(ModeTrade) if x.mode == "futures_days_fade"]


async def test_the_hourly_version_takes_over_from_its_daily_spare(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await healthy(world)
    await world.report("spot_days")
    calls: list[tuple[str, int]] = []

    async def found(_self: Any, _s: Any, m: mo.Mode, coins: dict[str, Bars], at: int) -> list[Any]:
        calls.append((m.key, at))
        return [
            ps._Candidate(s, world.last[s], world.last[s] * 0.05, 1e8) for s in ("SOLUSDT",) if s in coins
        ]

    monkeypatch.setattr(ps.ModesPaper, "_days", found)
    await world.close()
    assert set(await world.trades("spot_days")) == {"SOLUSDT"}
    await world.step()

    # the hourly version passes: it decides at the next full hour, and the daily one opens nothing any more
    await world.report("spot_hours")
    await world.step(bars=3)
    assert calls[-1] == ("spot_hours", world.day + HOUR_MS)
    assert await world.trades("spot_hours") == {}  # SOL is held by the daily version still
    texts = world.telegram.texts()
    assert sum("ikut uji coba mulai sekarang" in x for x in texts) == 1
    assert "Versi hariannya tidak membuka trade baru lagi" in texts[-1]
    n = len(calls)
    await world.step()  # between two full hours nothing is decided
    assert len(calls) == n
    await world.step({"SOLUSDT": 0.80})  # its stop
    assert (await world.trades("spot_days"))["SOLUSDT"].state == "closed"
    await world.step(bars=2)
    t = (await world.trades("spot_hours"))["SOLUSDT"]
    assert (
        t.signal_at == ms_to_datetime(world.day + 2 * HOUR_MS)
        and "jangka pendek" in world.telegram.texts()[-1]
    )
    await world.next_midnight()
    assert {k for k, _at in calls[n:]} == {"spot_hours"}
    state = {s.mode: s for s in await world.rows(ModeState)}
    assert (
        state["spot_hours"].day == ms_to_datetime(world.now)
        and state["spot_days"].day < state["spot_hours"].day
    )

    settings = Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, DECISION_ENGINE_ENABLED=True)
    app = create_app(settings, world.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        got = (await api.get("/api/decisions/paper", headers=R)).json()["modes"]
    assert [(m["mode"], m["active"]) for m in got][:2] == [("spot_hours", True), ("spot_days", False)]


async def test_a_version_that_lost_in_the_older_years_gives_way_to_its_spare(world: World) -> None:
    await healthy(world)
    await world.report("spot_hours")
    await world.report("spot_days")
    async with world.sessions() as s:
        assert ps.active(await mrepo.passed_reports(s, mo.MODES_VERSION)) == ["spot_hours"]
    # a weekly test that just misses does not stop it, a loss in the older years does
    await world.report("spot_hours", "failed", [{"code": "both_halves", "passed": False}])
    async with world.sessions() as s:
        assert ps.active(await mrepo.passed_reports(s, mo.MODES_VERSION)) == ["spot_hours"]
    await world.close()
    await world.report("spot_hours", "failed", [{"code": "older_years", "passed": False}])
    async with world.sessions() as s:
        assert ps.active(await mrepo.passed_reports(s, mo.MODES_VERSION)) == ["spot_days"]
    await world.next_midnight()
    told = [x for x in world.telegram.texts() if "ikut uji coba mulai sekarang" in x]
    assert len(told) == 1 and "Versi per jamnya tidak membuka trade baru lagi" in told[0]


async def test_the_strategy_itself_decides_on_the_daily_close(world: World) -> None:
    """The real daily breakout, on real candle series: it fires on the day that breaks the 20-day high."""
    await world.report("spot_days")
    flat = np.concatenate([np.linspace(100, 150, 230), np.full(30, 150.0)]) * WIGGLE
    await world.history("BTCUSDT", RISING, 9e8)
    await world.history("ETHUSDT", flat, 5e8)
    await world.history("SOLUSDT", flat, 2e8)
    for symbol in COINS:  # the intraday frames the strategy looks at
        p = world.last[symbol]
        for tf, n in ((Timeframe.H4, 300), (Timeframe.H1, 400), (Timeframe.M15, 200)):
            t = world.day - tf.milliseconds * np.arange(n, 0, -1, dtype=np.int64)
            x = np.linspace(p * 0.97, p, n)
            await world.put(symbol, Bars(tf, t, x, x * 1.001, x * 0.999, x, np.full(n, 1000.0)))
    await world.close()
    assert "ETHUSDT" not in await world.trades("spot_days")
    world.engine.decisions = None
    n = DAY_MS // BAR
    p = world.last["ETHUSDT"]
    for tf in (Timeframe.H1, Timeframe.H4):
        k = DAY_MS // tf.milliseconds
        t = world.day + tf.milliseconds * np.arange(k, dtype=np.int64)
        for symbol in COINS:
            q = world.last[symbol]
            x = np.linspace(q, q * (1.05 if symbol == "ETHUSDT" else 1.001), k)
            await world.put(symbol, Bars(tf, t, x, x * 1.001, x * 0.999, x, np.full(k, 1000.0)))
    await world.step({"ETHUSDT": 1.05}, bars=n)
    t = (await world.trades("spot_days")).get("ETHUSDT")
    assert t is not None and t.state == "waiting" and t.price == pytest.approx(p * 1.05)
    assert "SOLUSDT" not in await world.trades("spot_days")


async def test_a_sharp_fall_is_bought_within_the_hour_and_sold_after_two_days(world: World) -> None:
    """The real rule on real candle series: no targets, and out when the two days are over."""
    await healthy(world)
    await world.report("spot_fall")

    async def hours(first: int, prices: dict[str, list[float]]) -> None:
        for symbol, x in prices.items():
            c = np.array(x)
            for tf, step in ((Timeframe.H1, 1), (Timeframe.H4, 4)):
                part = c[step - 1 :: step]
                t = first + tf.milliseconds * np.arange(len(part), dtype=np.int64)
                await world.put(symbol, Bars(tf, t, part, part * 1.001, part * 0.999, part, part * 0 + 1e3))

    await hours(world.day - 400 * HOUR_MS, {s: [world.last[s]] * 400 for s in COINS})
    for symbol in COINS:
        t = world.day - BAR * np.arange(200, 0, -1, dtype=np.int64)
        x = np.full(200, world.last[symbol])
        await world.put(symbol, Bars(Timeframe.M15, t, x, x, x, x, x * 0 + 1e3))
    await world.close()
    assert await world.trades("spot_fall") == {}
    assert "Spot saat jatuh tajam" in world.telegram.texts()[0]

    # ETH falls 6% in the first hour of the day, three times what it usually moves in one
    p = world.last["ETHUSDT"]
    await hours(world.day, {s: [world.last[s] * (0.94 if s == "ETHUSDT" else 1.0)] for s in COINS})
    await world.step({"ETHUSDT": 0.94}, bars=4)
    t = (await world.trades("spot_fall"))["ETHUSDT"]
    assert set(await world.trades("spot_fall")) == {"ETHUSDT"}
    assert t.taken and t.signal_at == ms_to_datetime(world.day + HOUR_MS) and t.targets == []
    assert t.price == pytest.approx(p * 0.94)
    said = world.telegram.texts()[-1]
    assert "BUY ETH" in said and "beli saat jatuh tajam" in said and "Tanpa target" in said

    await world.step()
    entry = (await world.trades("spot_fall"))["ETHUSDT"].entry_at
    settings = Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, DECISION_ENGINE_ENABLED=True)
    app = create_app(settings, world.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        got = (await api.get("/api/decisions/paper", headers=R)).json()["modes"]
    shown = next(m for m in got if m["mode"] == "spot_fall")
    assert shown["hold_days"] == 2 and shown["term"] == "days" and shown["every_hours"] == 1
    until = datetime.fromisoformat(shown["running"][0]["until"])
    assert entry is not None and until == entry + timedelta(hours=48)

    await world.step({"ETHUSDT": 1.03}, bars=DAY_MS // BAR)
    assert (await world.trades("spot_fall"))["ETHUSDT"].state == "open"
    await world.step(bars=DAY_MS // BAR)
    t = (await world.trades("spot_fall"))["ETHUSDT"]
    assert t.state == "closed" and t.exit_reason == "time" and t.result is not None and t.result > 0.02
    assert t.exit_at is not None and t.exit_at - entry <= timedelta(hours=48)
    assert "Alasannya: sudah 2 hari." in world.telegram.texts()[-1]


# ------------------------------------------------------------------------------------------------ trials
WEAK = ("spot_hours_weak", "futures_hours_long_weak")


async def weak_market(w: World, monkeypatch: pytest.MonkeyPatch, *reports: str) -> None:
    """BTC far below its average, and SOL breaking out in every hour that a mode looks at it."""
    await w.history("BTCUSDT", FALLING, 9e8)
    await w.history("ETHUSDT", RISING / 10, 5e8)
    await w.history("SOLUSDT", RISING, 2e8)
    for key in reports:
        await w.report(key, "failed" if key in WEAK else "paper")

    async def found(_self: Any, _s: Any, _m: mo.Mode, coins: dict[str, Bars], _at: int) -> list[Any]:
        return [
            ps._Candidate(x, w.last[x], w.last[x] * 0.05, 1e8) for x in ("SOLUSDT", "ETHUSDT") if x in coins
        ][:1]

    monkeypatch.setattr(ps.ModesPaper, "_days", found)


async def test_a_trial_records_what_the_filter_holds_back_and_the_modes_stay_as_they_are(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await weak_market(world, monkeypatch, "spot_hours", "futures_hours_long", *WEAK)
    await world.close()
    assert await world.trades("spot_hours") == {} and await world.trades("futures_hours_long") == {}
    for key in WEAK:  # a failed history test is no obstacle: it is the figures' source, not a pass
        (t,) = (await world.trades(key)).values()
        assert t.symbol == "SOLUSDT" and t.taken and t.potential["win"] == 0.4
    texts = world.telegram.texts()
    assert sum("Uji coba mode dimulai" in x for x in texts) == 1
    assert sum("Uji tanpa filter BTC dimulai" in x for x in texts) == 1
    assert sum("ikut uji coba mulai sekarang" in x for x in texts) == 0
    spot = next(x for x in texts if "BUY SOL" in x)
    assert (
        "uji tanpa filter" in spot and "Mode utama tidak ambil" in spot and "Jangan pakai uang asli" in spot
    )
    assert any("LONG SOL" in x and "Sama dengan BUY Spot dari uji ini" in x for x in texts)
    log = {m.fingerprint: m.kind for m in await world.rows(NotificationLog)}
    assert {v for k, v in log.items() if k.startswith(("mode:", "modes:trial"))} == {"trial"}
    await world.engine.process(world.now - BAR)  # the same candle again changes nothing
    assert world.telegram.texts() == texts

    # its stop is told as part of the trial too
    await world.step()
    await world.step({"SOLUSDT": 0.80})
    (t,) = (await world.trades("spot_hours_weak")).values()
    assert t.state == "closed" and t.result < 0
    assert any("JUAL SOL" in x and "uji tanpa filter" in x for x in world.telegram.texts())

    # BTC is healthy again: the mode buys, also what the trial still holds, and the trial opens nothing
    await world.step(bars=2)  # the next full hour, in which the trial buys it back
    before = [x for x in await world.rows(ModeTrade) if x.mode in WEAK]
    assert {(x.mode, x.symbol) for x in before if x.state != "closed"} == {(k, "SOLUSDT") for k in WEAK}
    await world.next_midnight({"BTCUSDT": 2.0})
    await world.step(bars=4)
    assert len([x for x in await world.rows(ModeTrade) if x.mode in WEAK]) == len(before)
    assert "SOLUSDT" in await world.trades("spot_hours")
    texts = world.telegram.texts()
    assert sum("Pasar sehat lagi" in x for x in texts) == 1  # once, from the modes
    assert any(x.startswith("🟢 <b>BUY SOL</b> (PAPER)") for x in texts)


async def test_a_trial_waits_for_its_own_figures_and_can_be_silenced_or_switched_off(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await weak_market(world, monkeypatch, "spot_hours")
    out = await world.close()
    assert out["modes"]["spot_hours_weak"] == {"waiting": "belum diukur di histori"}
    assert await world.rows(ModeTrade) == []

    await world.report(WEAK[0], "failed")
    world.engine = world.build(TRIAL_MODES_ENABLED=False)
    await world.step(bars=4)
    assert await world.rows(ModeTrade) == []

    world.engine = world.build()
    async with world.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(notify_trial=False))
    sent = world.telegram.texts()
    await world.step(bars=4)
    assert set(await world.trades(WEAK[0])) == {"SOLUSDT"} and await world.trades(WEAK[1]) == {}
    assert world.telegram.texts() == sent  # recorded, but muted
    assert {m.status for m in await world.rows(NotificationLog) if m.kind == "trial"} == {"muted"}


async def test_the_page_keeps_the_trial_apart_and_nothing_can_be_linked_to_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await weak_market(world, monkeypatch, "spot_hours", *WEAK)
    options = {"API_READ_TOKEN": READ, "API_WS_TICKET_SECRET": "s" * 32, "DECISION_ENGINE_ENABLED": True}
    app = create_app(Settings(**options), world.sessions)
    off = create_app(Settings(**options, TRIAL_MODES_ENABLED=False), world.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        empty = (await api.get("/api/decisions/paper", headers=R)).json()
        await world.close()
        await world.step()
        got = (await api.get("/api/decisions/paper", headers=R)).json()
        linkable = (await api.get("/api/decisions/linkable?market=spot", headers=R)).json()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off), base_url="http://t") as api:
        assert (await api.get("/api/decisions/paper", headers=R)).json()["trials"] == []
    assert [m["mode"] for m in empty["trials"]] == list(WEAK) and empty["trials"][0]["started_at"] is None
    spot = got["trials"][0]
    assert spot["passed"] and spot["strong"] is False and spot["started_at"]
    assert not spot["ready"] and spot["needs"] == []  # it can never ask for real money
    assert spot["expected"]["average_pct"] == 2.0 and [t["symbol"] for t in spot["running"]] == ["SOLUSDT"]
    assert all(not m["running"] and m["mode"] not in WEAK for m in got["modes"])
    assert linkable == []

    (t,) = (await world.trades(WEAK[0])).values()
    async with world.sessions() as s:
        with pytest.raises(HTTPException, match="uji tanpa filter BTC"):
            await check_link(s, t.id, "SOLUSDT", "spot", "long", t.signal_at)


# -------------------------------------------------------------------------------------------------- api
async def test_the_page_shows_what_runs_until_when_and_the_history_next_to_it(world: World) -> None:
    settings = Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, DECISION_ENGINE_ENABLED=True)
    app = create_app(settings, world.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        empty = (await api.get("/api/decisions/paper", headers=R)).json()
        assert [m["mode"] for m in empty["modes"]] == [g[0] for g in ps.PAPER_GROUPS]
        assert [m["every_hours"] for m in empty["modes"]] == [1, 1, 1, 24, 1]
        assert [m["hold_days"] for m in empty["modes"]] == [7, 2, 7, None, 7]
        assert not any(m["passed"] for m in empty["modes"]) and empty["modes"][0]["started_at"] is None
        await healthy(world)
        await world.report()
        await world.close()
        await world.step()
        await world.step({"ETHUSDT": 0.80})
        got = (await api.get("/api/decisions/paper", headers=R)).json()
        assert (await api.get("/api/decisions/paper")).status_code == 401
        await world.next_midnight()
        later = (await api.get("/api/decisions/paper", headers=R)).json()["modes"][3]
        assert next(n["have"] for n in later["needs"] if n["code"] == "days") == 1
    weeks = got["modes"][3]
    assert weeks["passed"] and weeks["strong"] and weeks["term"] == "weeks"
    assert weeks["expected"] == {
        "win_rate": 0.4,
        "average_pct": 2.0,
        "yearly_pct": 14.0,
        "max_drawdown_pct": 26.0,
    }
    (btc,), (eth,) = weeks["running"], weeks["finished"]
    assert btc["symbol"] == "BTCUSDT" and btc["state"] == "open" and btc["until"] is None
    assert btc["potential"]["win"] == 0.4 and btc["stop"] < btc["price"]
    assert eth["exit_reason"] == "stop" and eth["result_pct"] < 0
    results = weeks["results"]
    assert results["closed"] == 1 and results["win_rate"] == 0.0 and results["return_pct"] < 0
    assert results["max_drawdown_pct"] == pytest.approx(-results["return_pct"], abs=0.05)
    # what is still missing before real money: one day in a healthy market and one trade are not enough
    needs = {n["code"]: n for n in weeks["needs"]}
    assert not weeks["ready"] and needs["history"]["met"]
    assert (needs["days"]["have"], needs["days"]["met"]) == (0, False)
    assert (needs["trades"]["have"], needs["trades"]["need"], needs["trades"]["met"]) == (1, 30, False)
    assert needs["average"]["met"] is None and needs["fall"]["met"] is None
    assert not any(m["ready"] for m in empty["modes"])
    assert await world.rows(Signal) == []  # nothing of this is a signal of the decision engine


async def test_it_can_be_switched_off(world: World) -> None:
    await healthy(world)
    await world.report()
    world.engine = world.build(MODES_PAPER_ENABLED=False)
    out = await world.close()
    assert "modes" not in out and await world.rows(ModeState) == []


# -------------------------------------------------------------------------------------------- morning orders
async def btc_4h(w: World, until: int, factor: float = 1.0) -> None:
    """BTC's 4H candles up to ``until``: rising, unless ``factor`` makes the last one fall."""
    n, tf = 80, Timeframe.H4
    t = until - tf.milliseconds * np.arange(n, 0, -1, dtype=np.int64)
    x = np.linspace(150.0, 200.0, n)
    x[-1] *= factor
    await w.put("BTCUSDT", Bars(tf, t, x, x * 1.001, x * 0.999, x, np.full(n, 1000.0)))


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[set[str]]:
    """The coins that the hourly signals may still look at, hour by hour. None of them breaks out."""
    hours: list[set[str]] = []

    async def found(_self: Any, _s: Any, m: mo.Mode, coins: dict[str, Bars], _at: int) -> list[Any]:
        hours.append(set(coins))
        return []

    monkeypatch.setattr(ps.ModesPaper, "_days", found)
    return hours


async def test_orders_in_the_morning_and_a_reminder_when_one_is_hit(
    world: World, asked: list[set[str]]
) -> None:
    await healthy(world)
    await btc_4h(world, world.day)
    await world.report("spot_orders")
    await world.close()
    t = await world.trades("spot_orders")
    assert set(t) == {"BTCUSDT", "ETHUSDT"}  # SOL is far below its level
    eth = t["ETHUSDT"]
    assert eth.state == "waiting" and eth.taken and eth.only_order
    assert eth.signal_at == ms_to_datetime(world.day)
    assert eth.order_until == ms_to_datetime(world.day + DAY_MS)
    level = eth.price
    assert level > world.last["ETHUSDT"] and eth.share == pytest.approx(min(0.01 / eth.stop_distance, 0.2))
    start, listed = world.telegram.texts()
    assert "Uji coba mode dimulai" in start and "order pagi" in start
    assert "Order pagi" in listed and "Pemicu" in listed and "BTC" in listed and "ETH" in listed
    assert "Batalkan" not in listed and "Sama dengan kemarin" not in listed

    # during the day only the coin without an order is looked at for an hourly signal
    await world.step(bars=4)
    assert asked[-1] == {"SOLUSDT"} and len(world.telegram.texts()) == 2
    async with world.sessions() as s:  # an order that was not hit is nothing to follow with money
        since = ms_to_datetime(world.day - DAY_MS)
        assert await mrepo.recent(s, mo.MODES_VERSION, "spot", since) == []

    # the level is hit in the middle of an hour: known at the next quarter, with what to do in both cases
    await world.step({"ETHUSDT": level * 1.002 / world.last["ETHUSDT"]})
    eth = (await world.trades("spot_orders"))["ETHUSDT"]
    assert eth.state == "open" and not eth.only_order and eth.entry_at == ms_to_datetime(world.now - BAR)
    assert eth.entry_price == pytest.approx(level * 1.001 * 1.0006, rel=1e-6)
    hit = world.telegram.texts()[-1]
    assert "BUY ETH, order pagi kena" in hit and "Sudah pasang order" in hit and "Belum pasang" in hit
    await world.engine.process(world.now - BAR)  # the same candle again changes nothing
    world.engine = world.build()
    await world.step(bars=8)
    assert len(world.telegram.texts()) == 3
    async with world.sessions() as s:
        assert [x.symbol for x in await mrepo.recent(s, mo.MODES_VERSION, "spot", since)] == ["ETHUSDT"]

    # the next morning: BTC's order was not hit and stands where it stood; ETH is held, so it gets none
    await btc_4h(world, world.day + DAY_MS)
    await world.next_midnight()
    rows = sorted(await world.rows(ModeTrade), key=lambda x: x.id)
    rows = [x for x in rows if x.symbol == "BTCUSDT"]
    assert [(x.state, x.exit_reason) for x in rows] == [("missed", "order"), ("waiting", None)]
    assert rows[0].price == pytest.approx(rows[1].price)
    again = world.telegram.texts()[-1]
    assert "Order pagi: BTC" in again and "Sama dengan kemarin, biarkan" in again
    assert "ETH" not in again and "Batalkan" not in again
    assert {m.kind for m in await world.rows(NotificationLog)} == {"decision", "signal"}


async def test_orders_are_cancelled_when_the_market_turns_weak(world: World, asked: list[set[str]]) -> None:
    await healthy(world)
    await btc_4h(world, world.day)
    await world.report("spot_orders")
    await world.close()
    await btc_4h(world, world.day + DAY_MS)
    await world.next_midnight({"BTCUSDT": 0.5})
    told = world.telegram.texts()[-2:]
    assert any("Pasar melemah" in x for x in told)
    (cancel,) = [x for x in told if "Batalkan order kemarin" in x]
    assert "pasarnya melemah" in cancel and "BTC, ETH." in cancel
    assert all(x.state == "missed" for x in await world.rows(ModeTrade))
    n = len(world.telegram.texts())
    await btc_4h(world, world.day + 2 * DAY_MS)
    await world.next_midnight()
    assert len(world.telegram.texts()) == n  # said once


async def test_no_orders_while_btc_falls_on_4h(world: World, asked: list[set[str]]) -> None:
    await healthy(world)
    await btc_4h(world, world.day, factor=0.5)
    await world.report("spot_orders")
    await world.close()
    (state,) = await world.rows(ModeState)
    assert await world.rows(ModeTrade) == [] and state.listed_at == ms_to_datetime(world.day)
    assert not any("rder pagi:" in x for x in world.telegram.texts())
    await world.step(bars=4)
    assert asked[-1] == set(COINS)  # the hourly signals go on for all of them


async def test_the_list_waits_for_btcs_4h_candle_but_not_for_hours(
    world: World, asked: list[set[str]]
) -> None:
    await healthy(world)
    await world.report("spot_orders")
    await btc_4h(world, world.day - 4 * HOUR_MS)
    await world.close()
    assert await world.rows(ModeTrade) == []
    await world.step()
    await btc_4h(world, world.day)
    # meanwhile ETH has passed its level: no order for it any more, its hourly signal is still to come
    await world.step({"ETHUSDT": 1.03})
    t = await world.trades("spot_orders")
    assert set(t) == {"BTCUSDT"} and t["BTCUSDT"].signal_at == ms_to_datetime(world.day)
    assert t["BTCUSDT"].first_at == ms_to_datetime(world.now)
    await world.step(bars=2)
    assert asked[-1] == {"ETHUSDT", "SOLUSDT"}

    # the next day the candle comes too late for a list
    await world.next_midnight()
    await world.step(bars=12)
    await btc_4h(world, world.day + DAY_MS)
    await world.step()
    assert [x.state for x in await world.rows(ModeTrade)] == ["missed"]


async def test_orders_have_to_fit_in_the_account(
    world: World, asked: list[set[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mo, "MAX_POSITIONS", 1)
    await healthy(world)
    await btc_4h(world, world.day)
    await world.report("spot_orders")
    await world.close()
    t = await world.trades("spot_orders")
    assert t["BTCUSDT"].taken and not t["ETHUSDT"].taken
    listed = world.telegram.texts()[-1]
    assert "Order pagi: BTC" in listed and "ETH" not in listed
    await world.step({"ETHUSDT": t["ETHUSDT"].price * 1.002 / world.last["ETHUSDT"]})
    eth = (await world.trades("spot_orders"))["ETHUSDT"]
    assert eth.state == "open" and not any("ETH" in x for x in world.telegram.texts())  # followed silently
    await world.step(bars=3)
    assert asked[-1] == {"SOLUSDT"}


async def test_the_page_shows_orders_apart_from_trades(world: World, asked: list[set[str]]) -> None:
    await healthy(world)
    await btc_4h(world, world.day)
    await world.report("spot_hours")
    await world.close()
    await world.report("spot_orders")  # passes later, and takes over from the hourly version
    await world.step()
    told = [x for x in world.telegram.texts() if "ikut uji coba mulai sekarang" in x]
    assert len(told) == 1 and "Versi per jamnya" in told[0] and "jam 07:00 WIB" in told[0]
    app = create_app(world.engine.settings, world.sessions)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as api:
        got = (await api.get("/api/decisions/paper", headers=R)).json()["modes"]
        spot = next(m for m in got if m["mode"] == "spot_orders")
        assert spot["active"] and spot["listed_at"] and spot["running"] == [] == spot["finished"]
        assert {o["symbol"] for o in spot["orders"]} == {"BTCUSDT", "ETHUSDT"}
        eth = next(o for o in spot["orders"] if o["symbol"] == "ETHUSDT")
        assert eth["order"] and eth["price"] < eth["limit"] <= eth["price"] * 1.01
        assert eth["until"].startswith(f"{ms_to_datetime(world.day + DAY_MS):%Y-%m-%dT00:00}")
        assert "spot_hours" not in {m["mode"] for m in got}  # replaced before it had a trade
        assert (await api.get("/api/decisions/linkable?market=spot", headers=R)).json() == []

        await world.step({"ETHUSDT": eth["price"] * 1.002 / world.last["ETHUSDT"]})
        got = (await api.get("/api/decisions/paper", headers=R)).json()["modes"]
        spot = next(m for m in got if m["mode"] == "spot_orders")
        assert [o["symbol"] for o in spot["orders"]] == ["BTCUSDT"]
        (running,) = spot["running"]
        assert running["symbol"] == "ETHUSDT" and running["order"] and running["state"] == "open"
        linkable = (await api.get("/api/decisions/linkable?market=spot", headers=R)).json()
        assert [x["symbol"] for x in linkable] == ["ETHUSDT"]

        await btc_4h(world, world.day + DAY_MS)
        await world.next_midnight()
        got = (await api.get("/api/decisions/paper", headers=R)).json()["modes"]
        spot = next(m for m in got if m["mode"] == "spot_orders")
        assert spot["finished"] == [] and [o["symbol"] for o in spot["orders"]] == ["BTCUSDT"]
