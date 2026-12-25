"""Opportunity tracking without a database: the regime, what is found, why it was refused, and how it ends.
The results have to be those of the history test and of PAPER, or comparing them would say nothing."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import re
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from tests.synthetic import T0, frames_from_15m, trending_15m
from valtrixo.backtest.positions import entry_price
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime
from valtrixo.db.models import ModeTrade, SetupRecord, Signal
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import ModesPaper
from valtrixo.forecast.features import Funding
from valtrixo.opportunity import detect, follow, gates, regime
from valtrixo.opportunity.source import BinanceSource, SourceError, check_candles, merge, settlements_due
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import REQUIRED_TFS, any_strategy

M15 = rec.M15
SPOT, FUTURES = rec.costs_for("spot", 0.1, None, 5), rec.costs_for("futures", 0.05, 0.02, 5)


def cut(b: Bars, a: int, z: int) -> Bars:
    return Bars(b.timeframe, *(x[a:z] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))


def days(close: np.ndarray) -> Bars:
    t = T0 + np.arange(len(close), dtype=np.int64) * DAY_MS
    o = np.concatenate([[close[0]], close[:-1]])
    top, low = np.maximum(o, close) * 1.01, np.minimum(o, close) * 0.99
    return Bars(Timeframe.D1, t, o, top, low, close, np.full(len(close), 1000.0))


# ------------------------------------------------------------------------------------------------- regime
def walk(n: int, drift: float, noise: float, seed: int = 1) -> np.ndarray:
    moves = np.random.default_rng(seed).normal(0, noise, n)
    return 100 * np.exp(np.cumsum(moves - moves.mean() + drift))


def test_the_trend_of_the_market() -> None:
    up, down = regime.classify(days(walk(400, 0.006, 0.01))), regime.classify(days(walk(400, -0.006, 0.01)))
    assert up is not None and down is not None
    assert (up.trend, down.trend) == ("bullish", "bearish")
    turned = walk(400, 0.006, 0.01)
    turned[-3:] *= 0.70  # below the 50-day average while the 20-day one is still above it
    mixed = regime.classify(days(turned))
    assert mixed is not None and mixed.close < mixed.ema50 < mixed.ema20 and mixed.trend == "sideways"
    assert up.closes_ms == T0 + 400 * DAY_MS and up.sma200 is not None


@pytest.mark.parametrize(
    ("times", "expected", "unstable"), [(3.0, "high", True), (1.0, "normal", False), (0.3, "low", False)]
)
def test_the_volatility_of_the_market(times: float, expected: str, unstable: bool) -> None:
    moves = np.where(np.arange(400) % 2, 0.02, -0.02)
    moves[-14:] *= times
    found = regime.classify(days(100 * np.exp(np.cumsum(moves))))
    assert found is not None and (found.volatility, found.unstable) == (expected, unstable)
    assert found.volatility_ratio == pytest.approx(times, rel=1e-6)


def test_a_regime_knows_nothing_of_later_days_and_needs_every_day() -> None:
    b = days(walk(460, 0.001, 0.03, seed=7))
    whole = regime.days_since(b, 0)
    assert len(whole) == 460 - regime.MIN_DAYS + 1
    for i in (0, 77, 200):  # the same answer on the day itself, when the rest had not happened yet
        day = whole[i]
        n = (day.closes_ms - T0) // DAY_MS
        assert regime.classify(cut(b, 0, n)) == day
    assert regime.days_since(b, whole[-2].closes_ms) == whole[-1:]
    assert regime.classify(cut(b, 0, regime.MIN_DAYS - 1)) is None
    hole = Bars(
        b.timeframe, *(np.delete(x, 430) for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume))
    )
    assert regime.classify(hole) is None


# ---------------------------------------------------------------------------------------------- following
def funding_for(b: Bars) -> Funding:
    t = np.arange(int(b.open_time[0]), int(b.open_time[-1]), 32 * M15, dtype=np.int64)
    return Funding(t, np.where(np.arange(len(t)) % 3, 0.0004, -0.0002))


@pytest.mark.parametrize("market", ["spot", "futures"])
@pytest.mark.parametrize("reach", [1.5, 4, 9])
def test_every_strategy_ends_as_in_the_history_test(market: str, reach: float) -> None:
    """Entry, exit, result, R and stop of every tracked strategy, with fees, slippage and funding."""
    b = trending_15m(70 * 96, seed=3, drift=0.0, wave=0.08, period=400)
    atr = float(np.mean(b.high - b.low)) * reach
    costs, paid = (SPOT, None) if market == "spot" else (FUTURES, funding_for(b))
    reasons: set[str | None] = set()
    for key in detect.tracked(market):
        side = any_strategy(key).spec.sign
        same = 0
        for i in range(500, 70 * 96 - 1000, 173):
            structure = float(b.close[i]) - side * 1.7 * atr
            old = rec.simulate(b, i, key, side, atr, structure, costs, paid, daily_marks=True)
            signal = int(b.open_time[i]) + M15
            new = follow.follow_plan(b, key, side, signal, float(b.close[i]), atr, structure, costs, paid)
            if old is None:
                assert new.state == "missed" and new.result is None and new.reason in ("zone", "invalid")
                continue
            assert new.state == "closed" and old.closed
            assert (new.entry_ms, new.end_ms) == (old.entry_ms, old.exit_ms)
            assert new.result == pytest.approx(old.result, abs=1e-12)
            assert new.result_r == pytest.approx(old.r, abs=1e-9)
            assert new.stop_distance == pytest.approx(old.stop_distance)
            assert (new.funding is None) == (paid is None)
            reasons.add(new.reason)
            same += 1
        assert same > 10, key
    expected = {1.5: {"stop", "trail", "breakeven", "tp2"}, 4: {"stop", "time", "trail"}, 9: {"stop", "time"}}
    assert expected[reach] <= reasons, reasons  # every way a trade can end agrees


def test_a_short_term_opportunity_ends_as_its_paper_trade() -> None:
    b = trending_15m(60 * 96, seed=2, drift=0.0, wave=0.06, period=800)
    atr = float(np.mean(b.high - b.low)) * 5
    paid = funding_for(b)
    for key, side in (("trend_1d_hourly", 1), ("fade_hourly_short", -1)):
        seen = set()
        for i in range(400, 60 * 96 - 900, 311):
            signal, price = int(b.open_time[i]) + M15, float(b.close[i])
            for n in (i + 1, i + 3, i + 60, len(b)):
                a = pp.follow_days(cut(b, i + 1, n), key, signal, signal, price, atr, FUTURES, side, paid)
                o = follow.follow_plan(cut(b, 0, n), key, side, signal, price, atr, None, FUTURES, paid)
                assert (o.state, o.reason, o.entry_ms, o.hits) == (a.state, a.reason, a.entry_ms, a.hits)
                assert o.entry == pytest.approx(a.entry) and o.stop == pytest.approx(a.stop)
                assert o.targets == pytest.approx(a.targets)
                if a.state != "missed":
                    assert o.end_ms == a.exit_ms and o.exit == pytest.approx(a.exit)
                    assert o.result == pytest.approx(a.result, abs=1e-12)
                seen.add(o.state)
        assert {"closed", "waiting"} <= seen


def test_the_stages_carry_the_time_of_the_candle() -> None:
    b = trending_15m(60 * 96, seed=1, drift=0.0009, wave=0.02, period=900)
    atr = float(np.mean(b.high - b.low)) * 3
    i = next(
        i
        for i in range(400, 3000)
        if "tp2"
        in follow.follow_plan(
            b, "trend_1d", 1, int(b.open_time[i]) + M15, float(b.close[i]), atr, None, SPOT
        ).hits
    )
    signal = int(b.open_time[i]) + M15
    p = follow.follow_plan(b, "trend_1d", 1, signal, float(b.close[i]), atr, None, SPOT)
    assert [s.stage for s in p.steps] == ["entry", "tp1", "tp2", "closed"]
    assert [s.at_ms for s in p.steps] == sorted(s.at_ms for s in p.steps) and p.steps[0].at_ms >= signal
    assert p.steps[1].price == pytest.approx(p.targets[0]) and p.steps[-1].at_ms == p.end_ms
    assert p.best is not None and p.worst is not None and p.best > 0 > p.worst
    # seen earlier, it says less but nothing else
    for n in range(i + 2, i + 1 + (p.steps[-1].at_ms - signal) // M15, 7):
        part = follow.follow_plan(cut(b, 0, n), "trend_1d", 1, signal, float(b.close[i]), atr, None, SPOT)
        assert part.steps == p.steps[: len(part.steps)] and part.state != "closed"


def test_a_result_is_what_is_left_after_every_cost() -> None:
    """By hand: a long that is stopped, with fees on both fills, spread and slippage, and one settlement."""
    price, atr = 100.0, 2.0
    rows = [(100.0, 100.2, 99.9, 100.0)] * 4 + [(100.0, 100.1, 90.0, 95.0)]
    arr = np.array(rows)
    t = T0 + np.arange(5, dtype=np.int64) * M15
    b = Bars(Timeframe.M15, t, *arr.T, np.full(5, 1.0))
    paid = Funding(np.array([T0 + 2 * M15]), np.array([0.001]))
    p = follow.follow_plan(b, "trend_1d", 1, T0, price, atr, None, FUTURES, paid)
    cost, fee = 0.0006, 0.0005
    entry, stop = 100 * (1 + cost), 100 * (1 + cost) - 4
    out = stop * (1 - cost)
    assert p.reason == "stop" and p.entry_ref == 100.0 and p.entry == pytest.approx(entry)
    assert p.result == pytest.approx(((out - entry) - fee * (entry + out) - 100 * 0.001) / entry)
    assert p.funding == pytest.approx(0.1 / entry)
    assert p.result_r == pytest.approx(p.result * entry / (4 + (fee + cost) * (entry + stop)))
    assert follow.costs_from(follow.costs_dict(FUTURES)) == FUTURES


def test_long_term_and_trend_opportunities_end_as_their_paper_trades() -> None:
    close = np.concatenate([walk(230, 0.004, 0.01, 3), walk(60, -0.02, 0.02, 4) * 2.4])
    close[250:] *= 0.7  # a crash in one day
    close[270:] *= 1.6
    d1 = days(close)
    none = cut(rec.quarter_hours(aggregate(trending_15m(400), Timeframe.H1)), 0, 0)
    btc = mo.Market.of(days(walk(290, 0.004, 0.01, 5)))
    rule = mo.rule_of("futures_trend")
    paid = Funding(T0 + np.arange(290 * 3, dtype=np.int64) * 8 * HOUR_MS, np.full(290 * 3, 0.0001))
    ended = set()
    for i in range(210, 285, 4):
        signal, atr = T0 + i * DAY_MS, float(close[i - 1]) * 0.03
        w = follow.follow_weeks(d1, none, signal, atr, btc, SPOT)
        a = pp.follow_weeks(d1, none, signal, signal, atr, btc, SPOT)
        assert (w.state, w.result, w.end_ms, w.reason) == (a.state, a.result, a.exit_ms, a.reason)
        for side in (1, -1):
            o = follow.follow_trend(d1, none, signal, atr, side, rule, FUTURES, paid)
            q = pp.follow_trend(d1, none, signal, signal, atr, side, rule, FUTURES, None, paid)
            assert (o.state, o.result, o.end_ms, o.reason) == (q.state, q.result, q.exit_ms, q.reason)
            if o.state == "closed":
                assert o.entry_ms is not None and o.end_ms is not None
                settled = (o.end_ms // (8 * HOUR_MS)) - (o.entry_ms // (8 * HOUR_MS))
                assert o.funding == pytest.approx(side * 0.0001 * settled)
                assert o.result is not None and o.entry is not None and o.stop is not None
                r = o.result * o.entry / follow.loss_at_stop(o.entry, o.stop, FUTURES)
                assert o.result_r == pytest.approx(r)
            ended.add(o.reason)
        ended.add(w.reason)
    assert {"stop", "trend"} <= ended


def test_a_daily_opportunity_keeps_its_entry_on_later_days() -> None:
    """Looked at every six hours: the entry is the open of the first day for ever. Looked at once, days after
    it ended, the end is the same, to the quarter hour, and PAPER's."""
    m15 = trending_15m(260 * 96, seed=8, drift=0.00004, wave=0.05, noise=0.004, period=2500)
    d1, rule = aggregate(m15, Timeframe.D1), mo.rule_of("futures_trend")
    ends = set()
    for day in (205, 212, 219, 226):
        signal, atr = T0 + day * DAY_MS, float(np.mean(d1.high - d1.low)) * 0.8

        def at(ms: int, side: int, signal: int = signal, atr: float = atr) -> follow.Path:
            days, quarters = d1.until(ms - 1), m15.until(ms - 1)
            if side == 0:
                return follow.follow_weeks(days, quarters, signal, atr, follow.always(days), SPOT)
            return follow.follow_trend(days, quarters, signal, atr, side, rule, SPOT)

        for side in (0, 1, -1):
            assert at(signal, side).state == "waiting"
            whole = None
            for ms in range(signal + 6 * HOUR_MS, T0 + 258 * DAY_MS, 6 * HOUR_MS):
                p = at(ms, side)
                assert p.entry_ms == signal and p.entry_ref == pytest.approx(d1.open[day])
                if p.over:
                    whole = p
                    break
            if whole is None:
                continue
            assert whole.end_ms is not None and whole.end_ms <= ms
            later = at(ms + 5 * DAY_MS, side)  # from daily candles by now
            assert (later.state, later.end_ms, later.reason, later.steps) == (
                whole.state,
                whole.end_ms,
                whole.reason,
                whole.steps,
            )
            assert later.result == pytest.approx(whole.result, abs=1e-12)
            assert (later.best, later.worst) == pytest.approx((whole.best, whole.worst))
            ends.add(whole.reason)
            if side:
                days = d1.until(whole.end_ms - 1)
                quarters = m15.until(whole.end_ms - 1)
                today = cut(
                    quarters, int(np.searchsorted(quarters.open_time, days.open_time[-1] + DAY_MS)), 10**9
                )
                entered = (signal, float(d1.open[day]))
                a = pp.follow_trend(days, today, signal, signal, atr, side, rule, SPOT, entered)
                assert (a.state, a.exit_ms, a.reason) == ("closed", whole.end_ms, whole.reason)
                assert a.result == pytest.approx(whole.result, abs=1e-12)
    assert {"stop", "trend"} <= ends


def test_a_long_term_buy_the_market_filter_refused_is_not_sold_by_that_filter() -> None:
    d1 = days(walk(290, 0.004, 0.002, 3))
    none = cut(trending_15m(10), 0, 0)
    weak = mo.Market.of(days(walk(290, -0.004, 0.01, 5)))
    signal, atr = T0 + 230 * DAY_MS, float(d1.close[229]) * 0.05
    assert follow.follow_weeks(d1, none, signal, atr, weak, SPOT).reason == "market"
    kept = follow.follow_weeks(d1, none, signal, atr, follow.always(d1), SPOT)
    assert kept.state == "open" and kept.result is not None and kept.result > 0


def test_a_coin_that_stops_trading_ends_at_its_last_price() -> None:
    b = trending_15m(600, noise=0.0005, wave=0.0, drift=0.0)
    i, atr = 500, 3.0
    signal, last = int(b.open_time[i]) + M15, int(b.open_time[-1]) + M15

    def now(ms: int, n: int = 600) -> follow.Path:
        p = follow.follow_plan(cut(b, 0, n), "trend_1d", 1, signal, float(b.close[i]), atr, None, SPOT)
        return follow.stopped_trading(p, float(b.close[n - 1]), int(b.open_time[n - 1]) + M15, ms)

    assert now(last + 2 * DAY_MS).state == "open"
    gone = now(last + 3 * DAY_MS)
    assert (gone.state, gone.reason, gone.end_ms) == ("closed", "gone", last)
    never = now(last + 4 * DAY_MS, i + 1)  # no candle after the signal at all
    assert (never.state, never.reason, never.result) == ("missed", "gone", None)


# ------------------------------------------------------------------------------------------------ finding
@pytest.fixture(scope="module")
def world() -> tuple[detect.Frames, detect.Frames]:
    coin = trending_15m(140 * 96, seed=11, drift=0.00005, wave=0.07, noise=0.006, period=1900)
    btc = trending_15m(140 * 96, seed=12, drift=0.00003, wave=0.05, noise=0.004, period=2700)
    return frames_from_15m(coin), frames_from_15m(btc)


def test_what_is_found_is_what_the_live_engine_finds(world: tuple[detect.Frames, detect.Frames]) -> None:
    """Close after close, with the engine's own function on the same candles: the same setups, features and
    support, and next to them only setups that the strategy's own BTC condition kept back."""
    coin, btc = world
    keys = dr.sources("futures")
    seen: dict[str, int] = {}
    held = 0
    for at in range(T0 + 75 * DAY_MS, T0 + 139 * DAY_MS, 5 * HOUR_MS):
        own, ref = detect.frames_at(coin, at), detect.frames_at(btc, at)
        assert not detect.missing_at(own, at)
        found = detect.plan_setups(own, ref, "futures", "SOLUSDT", at)
        engine = {(s.key, s.side, s.confluence): s.features["atr"] for s in dr.find_setups(own, ref, keys)}
        mine = {(f.strategy, f.side, f.setup.confluence): f.setup.features["atr"] for f in found if f.setup}
        assert mine == engine
        for f in found:
            s = any_strategy(f.strategy).evaluate(own, ref)
            assert f.complete == bool(s.entry[-1]) and f.price == own[Timeframe.M15].close[-1]
            if not f.complete:
                failed = {n for n, v in s.conditions.items() if not v[-1]}
                assert failed and all(n.startswith("btc_") for n in failed)
                held += 1
            seen[f.strategy] = seen.get(f.strategy, 0) + 1
    assert len(seen) >= 6 and held > 0


def test_later_candles_change_nothing_about_a_close(world: tuple[detect.Frames, detect.Frames]) -> None:
    coin, btc = world
    end = T0 + 100 * DAY_MS
    early = ({tf: b.until(end - 1) for tf, b in x.items()} for x in (coin, btc))
    short_coin, short_btc = early
    for at in range(end - 2 * DAY_MS, end + 1, HOUR_MS):
        a = detect.plan_setups(detect.frames_at(coin, at), detect.frames_at(btc, at), "spot", "SOLUSDT", at)
        b = detect.plan_setups(
            detect.frames_at(short_coin, at), detect.frames_at(short_btc, at), "spot", "SOLUSDT", at
        )
        assert [(f.strategy, f.price, f.atr, f.complete) for f in a] == [
            (f.strategy, f.price, f.atr, f.complete) for f in b
        ]


def test_a_strategy_is_looked_at_only_when_its_own_candle_closes(
    world: tuple[detect.Frames, detect.Frames],
) -> None:
    coin, btc = world
    at = T0 + 100 * DAY_MS + M15
    found = {
        f.strategy
        for q in range(0, 4 * 96, 4)
        for f in detect.plan_setups(
            detect.frames_at(coin, at + q * M15),
            detect.frames_at(btc, at + q * M15),
            "spot",
            "SOLUSDT",
            at + q * M15,
        )
    }
    assert found <= {"pullback", "breakout"}  # those of 15m candles
    late = detect.frames_at({**coin, Timeframe.H1: cut(coin[Timeframe.H1], 0, 2300)}, T0 + 100 * DAY_MS)
    assert detect.missing_at(late, T0 + 100 * DAY_MS) == [Timeframe.H1]


def test_only_existing_strategies_are_tracked_and_spot_never_shorts() -> None:
    spot, futures = detect.tracked("spot"), detect.tracked("futures")
    assert {any_strategy(k).spec.side for k in spot} == {"long"}
    assert set(dr.sources("spot")) <= set(spot) and set(dr.sources("futures")) <= set(futures)
    assert "trend_1d_hourly" in spot and "fade_hourly_short" in futures
    assert all(any_strategy(k).spec.horizon == "short" for k in (*spot, *futures))
    assert set(REQUIRED_TFS) == {Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1}


def test_the_daily_rules_find_what_their_modes_find() -> None:
    rule, mode = mo.rule_of("futures_trend"), next(m for m in mo.MODES if m.key == "futures_trend")
    d1 = days(np.concatenate([walk(250, 0.003, 0.02, 3), walk(150, -0.004, 0.02, 9) * 2]))
    weeks = trend = late = 0
    for n in range(120, 400):
        at, b = T0 + n * DAY_MS, cut(d1, max(0, n - 300), n)
        w = detect.weeks_setup(d1, "BTCUSDT", at)
        theirs = ModesPaper._weeks({"BTCUSDT": b})
        assert [(x.price, x.atr) for x in theirs] == ([(w.price, w.atr)] if w else [])
        t = detect.trend_setup(d1, "BTCUSDT", rule, at)
        other = ModesPaper._trend(mode, {"BTCUSDT": b}, {})
        if t is not None and t.features[detect.LATE_TREND_FACT] <= tr.JOIN_DAYS:
            assert [(x.price, x.atr, x.side) for x in other] == [(t.price, t.atr, t.side)]
        else:
            assert other == []
            late += t is not None
        weeks, trend = weeks + (w is not None), trend + (t is not None)
    assert weeks > 5 and trend > 5 and late > 0
    assert detect.weeks_setup(d1, "BTCUSDT", T0 + 300 * DAY_MS + HOUR_MS) is None  # decided at midnight only


def test_merging_candles_keeps_ours() -> None:
    b = trending_15m(20)
    half, other = cut(b, 0, 12), trending_15m(20, seed=9)
    m = merge(half, cut(other, 8, 20))
    assert m.open_time.tolist() == b.open_time.tolist()
    assert (
        m.close[:12].tolist() == b.close[:12].tolist() and m.close[12:].tolist() == other.close[12:].tolist()
    )


# ------------------------------------------------------------------------------------------------ reasons
AT = T0 + 200 * DAY_MS + 7 * HOUR_MS


def found(strategy: str = "trend_1d", market: str = "spot", side: int = 1, **kw: Any) -> detect.Found:
    base: dict[str, Any] = {
        "market": market,
        "symbol": "SOLUSDT",
        "side": side,
        "strategy": strategy,
        "timeframe": "1h",
        "kind": "plan",
        "signal_ms": AT,
        "price": 100.0,
        "atr": 2.0,
        "structure": None,
        "complete": True,
        "features": {},
    }
    return detect.Found(**(base | kw))


def signal(key: str, *, symbol: str = "SOLUSDT", at: int = AT, source: str = "engine", **kw: Any) -> Any:
    prefix = "engine:" if source == "engine" else ""
    row = Signal(
        id=5,
        setup_key=f"{prefix}{key}:{symbol}:{at - M15}",
        market="spot",
        source=source,
        data_as_of=ms_to_datetime(at),
        closed_at=None,
        **kw,
    )
    return row, symbol


def test_every_text_of_the_engine_is_counted_under_a_code() -> None:
    facts = dr.facts_from(
        {}, side=1, tier="losing", mean_r=None, confluence=0, reward_risk=None, quote_volume_24h=0
    )
    texts = dr.check_signal(
        facts,
        total=1,
        min_score=65,
        min_reward_risk=2,
        liquidation_distance=0.01,
        stop_distance=0.02,
        funding_rate=0.01,
    ).blocked
    unknown = dr.facts_from(
        {},
        side=1,
        tier="unmeasured",
        mean_r=None,
        confluence=0,
        reward_risk=1.0,
        quote_volume_24h=0,
        spread_bps=50,
        forecast="against",
    )
    texts += dr.check_signal(unknown, total=90, min_score=65, min_reward_risk=2).blocked
    assert {gates.engine_code(x) for x in texts} == {
        "record_losing", "record_unknown", "score", "reward_risk", "liquidation", "funding", "spread",
        "forecast_against",
    }  # fmt: skip
    root = Path(gates.__file__).parents[1]
    for name in ("sizing.py", "futures.py"):  # and every reason the sizing can give
        source = (root / "risk" / name).read_text()
        said = re.findall(r"reasons\.append\(\s*f?\"([^\"]+)\"", source)
        assert len(said) >= 6 and "other" not in {gates.engine_code(x) for x in said}, said


def test_the_way_through_the_engine() -> None:
    passed = gates.Judged(found(), [], 80.0, (True, 80.0))
    assert gates.engine_way(passed, [], [signal("trend_1d")], max_open=3) == (
        [{"kind": "signal", "id": 5, "source": "engine"}],
        [],
    )

    def why(j: gates.Judged, rivals: Any = (), signals: Any = (), max_open: int = 3) -> list[str]:
        refs, reasons = gates.engine_way(j, rivals, signals, max_open=max_open)
        assert refs == [] and all(r["by"] == "engine" and r["text"] for r in reasons)
        return [r["code"] for r in reasons]

    blocked = ["Strategi ini rugi di histori setelah biaya.", "Skor 40, minimal 65."]
    assert why(gates.Judged(found(), blocked, 40.0)) == ["record_losing", "score"]  # all of them
    assert why(gates.Judged(found(), None)) == ["stop_distance"]
    before = signal("candle", at=AT - HOUR_MS)
    assert why(passed, signals=[before]) == ["pair_busy"]
    before[0].closed_at = ms_to_datetime(AT - M15)
    assert why(passed, signals=[before]) == ["not_issued"]
    better = gates.Judged(found("candle"), [], 90.0, (True, 90.0))
    assert why(passed, rivals=[better]) == ["other_setup"]
    others = [signal("candle", symbol=f"{x}USDT", at=AT - HOUR_MS) for x in "ABC"]
    assert why(passed, signals=others) == ["positions_full"]


def test_the_way_through_a_strategy_of_the_owner() -> None:
    f = found()
    assert gates.user_way(f, False, []) == ([], [])  # not switched on is no refusal
    refs, _ = gates.user_way(f, True, [signal("trend_1d", source="strategy")])
    assert refs == [{"kind": "signal", "id": 5, "source": "strategy"}]
    kept = {"held": True, "reasons": [{"code": "daily_loss", "text": "Rugi hari ini"}]}
    refs, reasons = gates.user_way(
        f, True, [signal("trend_1d", source="strategy", sizing={"risk_engine": kept})]
    )
    assert refs == [{"kind": "signal", "id": 5, "source": "strategy", "held": ["daily_loss"]}]
    assert reasons == [], "it is a signal, only one that was not sent"
    _, busy = gates.user_way(f, True, [signal("trend_1d", source="strategy", at=AT - HOUR_MS)])
    _, late = gates.user_way(f, True, [])
    assert [busy[0]["code"], late[0]["code"]] == ["pair_busy", "not_issued"]


def mode_trade(mode: str, at: int = AT, **kw: Any) -> ModeTrade:
    base: dict[str, Any] = {
        "id": 9,
        "mode": mode,
        "symbol": "SOLUSDT",
        "side": "long",
        "state": "open",
        "taken": True,
        "signal_at": ms_to_datetime(at),
        "order_until": None,
        "exit_at": None,
    }
    return ModeTrade(**(base | kw))


def known(**kw: Any) -> gates.Modes:
    base: dict[str, Any] = {
        "reports": {f"mode:{k}": SetupRecord() for k in ("spot_orders", "spot_hours", "futures_trend")},
        "chosen": ["spot_orders", "futures_trend"],
        "strong": True,
        "coins": {"spot_orders": {"SOLUSDT"}, "spot_days": {"SOLUSDT"}},
        "trades": [],
    }
    return gates.Modes(**(base | kw))


def codes(f: detect.Found, k: gates.Modes) -> list[str]:
    refs, reasons = gates.paper_way(f, k)
    assert refs == [] and all(r["by"] == "paper" and r["mode"] and r["text"] for r in reasons)
    return [r["code"] for r in reasons]


def test_the_way_through_the_paper_modes() -> None:
    f = found("trend_1d_hourly")
    refs, reasons = gates.paper_way(f, known(trades=[mode_trade("spot_orders")]))
    assert refs == [{"kind": "mode_trade", "id": 9, "mode": "spot_orders"}] and reasons == []
    # the same breakout was bought by that morning's order
    morning = AT // DAY_MS * DAY_MS
    order = mode_trade("spot_orders", at=morning, order_until=ms_to_datetime(morning + DAY_MS))
    assert gates.paper_way(f, known(trades=[order]))[0]
    assert codes(f, known()) == ["not_issued"]
    # every condition that fails is told, not only the first
    weak = known(strong=False, coins={"spot_orders": {"BTCUSDT"}}, reports={}, chosen=[])
    assert codes(f, weak) == ["test_failed", "market_filter", "not_liquid"]
    assert codes(f, known(trades=[mode_trade("spot_hours", at=AT - DAY_MS)])) == [
        "pair_busy"
    ]  # a spare holds it
    assert codes(f, known(trades=[mode_trade("spot_orders", taken=False)])) == ["no_room"]
    assert codes(found("trend_1d"), known(reports={"mode:spot_days": SetupRecord()})) == ["spare"]
    note = known(notes={"spot_orders": "Data harian telat, pengecekan ini dilewati."})
    assert gates.paper_way(f, note)[1][0]["text"].startswith("Data harian telat")
    assert gates.paper_way(found("candle"), known()) == ([], [])  # no mode looks at candle patterns


def test_a_trial_counts_as_issued_and_the_refusal_of_its_mode_stays() -> None:
    f = found("trend_1d_hourly")
    trial = mode_trade("spot_hours_weak")
    refs, reasons = gates.paper_way(f, known(strong=False, trades=[trial], trials_on=True))
    assert [r["mode"] for r in refs] == ["spot_hours_weak"] and [r["code"] for r in reasons] == [
        "market_filter"
    ]
    assert gates.paper_way(f, known(strong=False, trades=[trial]))[0] == []


def test_the_trend_rule_says_when_it_was_too_late_or_held_back() -> None:
    late = found(
        detect.TREND,
        "futures",
        -1,
        kind="trend",
        symbol="BTCUSDT",
        features={"agreed_days": 9.0, "held_back": 1.0},
    )
    assert codes(late, known()) == ["late_trend", "held_back"]
    fresh = found(detect.TREND, "futures", -1, kind="trend", symbol="BTCUSDT", features={"agreed_days": 2.0})
    assert codes(fresh, known()) == ["not_issued"]
    taken = mode_trade("futures_trend", symbol="BTCUSDT", side="short")
    assert gates.paper_way(fresh, known(trades=[taken]))[0]
    other_way = mode_trade("futures_trend", symbol="BTCUSDT", side="long")
    assert gates.paper_way(fresh, known(trades=[other_way]))[0] == []


def test_it_is_off_unless_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPPORTUNITIES_ENABLED", raising=False)
    assert Settings(_env_file=None).opportunities_enabled is False
    monkeypatch.setenv("OPPORTUNITIES_ENABLED", "true")
    assert Settings(_env_file=None).opportunities_enabled is True


def test_a_position_costs_the_same_as_live_sizing_says() -> None:
    entry = entry_price(100.0, SPOT, 1)
    assert follow.loss_at_stop(entry, 95.0, SPOT) == pytest.approx(entry - 95 + 0.0016 * (entry + 95))
    assert math.isclose(SPOT.fee + SPOT.market_cost, 0.0016)


# --------------------------------------------------------------------------------------------- Binance
class Binance:
    """Answers every request with ``answer``, on a clock that stands still unless it is moved."""

    def __init__(self, answer: Any, **more: Any) -> None:
        self.answer, self.now, self.asked = answer, T0 + 5 * HOUR_MS, 0
        settings = Settings(_env_file=None, BINANCE_REQUEST_TIMEOUT_SECONDS=1)
        self.source = BinanceSource(
            settings, clock=lambda: self.now, transport=httpx.MockTransport(self._handle), **more
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.asked += 1
        got = self.answer(request) if callable(self.answer) else self.answer
        if isinstance(got, Exception):
            raise got
        return got

    async def ask(self, market: str) -> Any:
        if market == "funding":
            return await self.source.funding("XUSDT", T0, T0 + HOUR_MS)
        return await self.source.candles(market, "XUSDT", Timeframe.M15, T0, T0 + HOUR_MS)


HOUR, DAY = 3600, 86400


@pytest.mark.parametrize("market", ["spot", "futures", "funding"])
@pytest.mark.parametrize(
    ("status", "asked_for", "pause_s"),
    [
        (418, 3 * DAY, 3 * DAY),  # a ban: as long as Binance says
        (429, 20, HOUR),  # a rate limit: an hour at least, it is the address of the main worker
        (429, 2 * HOUR, 2 * HOUR),
        (418, None, HOUR),
        (418, 10**12, 7 * DAY),  # nonsense does not stop it for good
        (451, None, HOUR),
        (403, None, 600),
        (503, None, 600),
    ],
)
async def test_binance_is_left_alone_for_as_long_as_it_asks(
    market: str, status: int, asked_for: int | None, pause_s: int
) -> None:
    headers = {} if asked_for is None else {"retry-after": str(asked_for)}
    b = Binance(httpx.Response(status, json={"code": -1003, "msg": "no"}, headers=headers))
    with pytest.raises(SourceError):
        await b.ask(market)
    pause = b.source.paused_until - b.now
    assert pause_s * 1000 <= pause <= pause_s * 1000 + 61_000
    b.source.begin()  # the next cycles
    for later in (0, pause - 1000):
        b.now += later
        for m in ("spot", "futures", "funding"):  # nothing at all is asked, on either market
            with pytest.raises(SourceError):
                await asyncio.wait_for(b.ask(m), 1)
        b.now -= later
    assert b.asked == 1
    if asked_for == 10**12:
        return  # the Spot client itself believes it, so only a restart helps there
    b.now += pause
    b.answer = httpx.Response(200, json=[])
    assert len(await asyncio.wait_for(b.ask("spot"), 1)) == 0 and b.asked == 2


async def test_no_request_takes_longer_than_it_may(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever it is that keeps a request: here the limiter, which sleeps until a ban is over."""
    monkeypatch.setattr("valtrixo.opportunity.source.REQUEST_S", 0.05)
    b = Binance(httpx.Response(200, json=[]))
    b.source.spot.limiter.block_for(259_200)
    began = time.monotonic()
    with pytest.raises(SourceError, match="no answer in time"):
        await b.ask("spot")
    assert time.monotonic() - began < 2 and b.asked == 0 and b.source.paused_until > b.now


@pytest.mark.parametrize("market", ["spot", "futures", "funding"])
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, json={"msg": "ok"}),
        httpx.Response(200, json=None),
        httpx.Response(200, json=[["x"]]),
        httpx.Response(200, json=[1, 2]),
        httpx.Response(418, headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("gone"),
    ],
)
async def test_an_odd_answer_is_no_answer(market: str, answer: Any) -> None:
    b = Binance(answer)
    with pytest.raises(SourceError):
        await b.ask(market)
    assert b.source.paused_until >= b.now + 10 * 60_000


async def test_a_pair_that_binance_does_not_know_keeps_the_others_going() -> None:
    b = Binance(httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."}))
    for market in ("spot", "futures", "funding"):
        with pytest.raises(SourceError, match="400"):
            await b.ask(market)
    assert b.asked == 3 and b.source.paused_until == 0


async def test_a_cycle_asks_only_so_much() -> None:
    b = Binance(httpx.Response(200, json=[]), per_cycle=2)
    for _ in range(2):
        await b.ask("spot")
    with pytest.raises(SourceError, match="used up"):
        await b.ask("spot")
    b.source.begin()
    await b.ask("spot")
    b.source.seconds_left = 0
    with pytest.raises(SourceError, match="used up"):
        await b.ask("spot")
    assert b.asked == 3


def test_only_an_answer_that_holds_what_is_known_is_believed() -> None:
    b = frames_from_15m(trending_15m(400, seed=3))[Timeframe.M15]
    anchor, known = (int(b.open_time[100]), float(b.close[100])), b.open_time[100:110]
    check_candles(cut(b, 100, 300), known, anchor)
    check_candles(cut(b, 100, 110), known, anchor)  # nothing new: the coin may not trade any more
    bad = [cut(b, 100, 100), cut(b, 101, 300), cut(b, 99, 300), cut(b, 100, 109), cut(b, 110, 300)]
    high, low, close = b.high.copy(), b.low.copy(), b.close.copy()
    high[150], low[151], close[100] = b.low[150] * 0.9, 0.0, b.close[100] * 1.0001
    for o in ({"high": high}, {"low": low}, {"close": close}):
        bad.append(cut(dataclasses.replace(b, **o), 100, 300))
    nan = b.close.copy()
    nan[200] = np.nan
    bad.append(cut(dataclasses.replace(b, close=nan), 100, 300))
    for got in bad:
        with pytest.raises(SourceError):
            check_candles(got, known, anchor)


async def test_funding_counts_only_when_every_settlement_is_there() -> None:
    entry, end = T0 + 9 * HOUR_MS, T0 + 34 * HOUR_MS + M15
    every = [T0 + h * HOUR_MS + 3 for h in range(0, 40, 4)]  # a contract that settles every four hours

    def said(times: list[int]) -> Any:
        rows = [{"symbol": "XUSDT", "fundingTime": t, "fundingRate": "0.0001"} for t in times]
        return lambda q: httpx.Response(
            200, json=[x for x in rows if x["fundingTime"] >= int(q.url.params["startTime"])]
        )

    assert settlements_due(entry, end) == [T0 + h * HOUR_MS for h in (16, 24, 32)]
    b = Binance(said(every))
    b.now = T0 + 40 * HOUR_MS
    got = await b.source.funding("XUSDT", entry, end)
    assert got.time.tolist() == [T0 + h * HOUR_MS + 3 for h in (12, 16, 20, 24, 28, 32)] and b.asked == 1
    short = await b.source.funding("XUSDT", T0 + 26 * HOUR_MS, T0 + 27 * HOUR_MS)
    assert len(short.time) == 0 and b.asked == 1  # nothing was due: a real zero
    for bad in ([], every[:7], [t for t in every if t != T0 + 16 * HOUR_MS + 3], every[4:]):
        b = Binance(said(bad))
        with pytest.raises(SourceError, match="lacks the funding"):
            await b.source.funding("XUSDT", entry, end)
    b = Binance(said([]))  # also when no settlement was due in so short a time
    with pytest.raises(SourceError, match="lacks the funding"):
        await b.source.funding("XUSDT", T0 + 26 * HOUR_MS, T0 + 27 * HOUR_MS)


async def test_long_funding_histories_are_read_page_by_page() -> None:
    every = [T0 + h * HOUR_MS for h in range(2500)]

    def page(q: httpx.Request) -> httpx.Response:
        start = int(q.url.params["startTime"])
        rows = [{"fundingTime": t, "fundingRate": "0.0001"} for t in every if t >= start][:1000]
        return httpx.Response(200, json=rows)

    b = Binance(page)
    b.now = T0 + 2500 * HOUR_MS
    got = await b.source.funding("XUSDT", T0 + HOUR_MS, T0 + 2400 * HOUR_MS)
    assert got.time.tolist() == every[2:2401] and b.asked == 3


# --------------------------------------------------------------------------------------- apart from PAPER
ENGINE = Path(gates.__file__).parents[2]


def test_nothing_that_decides_knows_the_tracker() -> None:
    """Signals, PAPER, risk and messages cannot depend on it: none of their files mentions it."""
    package = ENGINE / "valtrixo"
    sources = {p.relative_to(package).as_posix(): p.read_text() for p in package.rglob("*.py")}

    def users(pattern: str) -> set[str]:
        """Without the signal categories: they are made of both and have a test like this one of their own."""
        return {f for f, text in sources.items() if re.search(pattern, text) and "categories/" not in f}

    tests = {"decision/permits.py", "decision/regimes.py"}  # the weekly regime test, a run of its own
    found = users(r"valtrixo\.opportunity|opportunity_repo|opportunities_enabled")
    assert {u for u in found if not u.startswith("opportunity/")} == {
        "api/routes_opportunities.py",
        "api/routes_signals.py",  # whether the categories are on, for the settings page
        "core/config.py",
        "db/models.py",  # a mention of who writes the tables
        *tests,
    }
    # that test takes the regime of a day from it and nothing else, and nothing that decides knows the test
    for f in tests:
        lines = [x for x in sources[f].splitlines() if re.match(r"(from|import) valtrixo\.opportunity", x)]
        assert lines in (
            ["from valtrixo.opportunity import regime"],
            ["from valtrixo.opportunity.regime import Regime"],
        ), f
    knowing = users(r"decision\.(permits|regimes)\b|import (permits|regimes)\b|StrategyPermit|newest_permits")
    assert knowing - tests == {
        "api/routes_opportunities.py",
        "db/decision_repo.py",
        "db/migrations/versions/0020_strategy_permits.py",
        "db/models.py",
        "decision/evaluate.py",  # a mention of who tests the modes marked apart
        "decision/modes.py",  # the same
    }


def test_it_never_sends_a_message_or_an_order() -> None:
    for p in [
        *(ENGINE / "valtrixo" / "opportunity").glob("*.py"),
        ENGINE / "valtrixo/db/opportunity_repo.py",
    ]:
        source = p.read_text()
        assert not re.search(r"alerts|TelegramClient|Messenger|queue_message|NotificationLog", source), p.name
        assert not re.search(r"api[_-]?key|/order|signature", source, re.IGNORECASE), p.name


def test_an_update_never_switches_it_on() -> None:
    vps = ENGINE.parents[1] / "deploy" / "vps"
    lines = [
        x.strip() for x in (vps / "install.sh").read_text().splitlines() if "valtrixo-opportunities" in x
    ]
    assert len(lines) == 1 and lines[0].startswith("systemctl try-restart ")  # only when it was running
    unit = (vps / "valtrixo-opportunities.service").read_text()
    assert "Restart=on-failure" in unit and "MemoryMax=" in unit and "Nice=15" in unit
    assert "OPPORTUNITIES_ENABLED=false" in (ENGINE.parents[1] / ".env.example").read_text()
