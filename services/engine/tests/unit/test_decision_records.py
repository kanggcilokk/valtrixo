"""Strategy records and the walk-forward test: no look-ahead, limits, and honest statistics."""

from __future__ import annotations

import numpy as np
import pytest

from tests.synthetic import T0, trending_15m
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.signals.bars import Bars, aggregate

COSTS = rec.costs_for("spot", 0.1, None, 5)
WEEK = 7 * DAY_MS


def history(seed: int = 5, days: int = 260, drift: float = 0.0002) -> tuple[Bars, Bars]:
    m15 = trending_15m(days * 96, seed=seed, drift=drift, wave=0.05, period=900)
    return aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)


def cut(b: Bars, end: int) -> Bars:
    n = int(np.searchsorted(b.close_time, end, side="left"))
    return Bars(b.timeframe, *(x[:n] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))


def trade(
    day: float, r: float, key: str = "trend_4h", symbol: str = "AUSDT", hold: float = 1.0
) -> rec.SetupTrade:
    facts = dr.SetupFacts(1, "unmeasured", None, 2.0, 0.5, 2, True, True, True, True, True, 3.0, 2e8)
    at = T0 + int(day * DAY_MS)
    return rec.SetupTrade(key, 1, symbol, at, at, at + int(hold * DAY_MS), r, 0.05, facts)


def test_an_hour_is_split_with_its_whole_range_first() -> None:
    h1, _ = history(days=5)
    m15 = rec.quarter_hours(h1)
    assert len(m15) == 4 * len(h1) and m15.open_time[5] - m15.open_time[4] == 900_000
    assert m15.high[4] == h1.high[1] and m15.low[4] == h1.low[1] and m15.open[4] == h1.open[1]
    assert (m15.high[5:8] == h1.close[1]).all() and (m15.close[4:8] == h1.close[1]).all()
    again = aggregate(m15, Timeframe.H1)
    assert np.allclose(again.high, h1.high) and np.allclose(again.close, h1.close)


def test_setups_do_not_change_when_later_history_is_added() -> None:
    h1, d1 = history()
    end = int(h1.open_time[-1]) + HOUR_MS
    middle = T0 + 200 * DAY_MS
    span = [(T0 + 60 * DAY_MS, end)]
    whole = rec.setup_trades("AUSDT", "spot", h1, d1, None, span, COSTS)
    early = rec.setup_trades("AUSDT", "spot", cut(h1, middle), cut(d1, middle), None, span, COSTS)
    known = [t for t in whole if t.exit_ms <= middle]
    assert len(known) > 30 and known == [t for t in early if t.exit_ms <= middle]


def test_only_the_months_a_coin_was_in_the_universe_count() -> None:
    h1, d1 = history()
    a, b = T0 + 100 * DAY_MS, T0 + 130 * DAY_MS
    got = rec.setup_trades("AUSDT", "spot", h1, d1, None, [(a, b)], COSTS)
    assert got and all(a <= t.signal_ms < b for t in got)


def test_one_trade_per_strategy_and_coin_at_a_time() -> None:
    rows = [
        trade(0, 1),
        trade(0.5, 2),
        trade(1.0, 3),
        trade(0.5, 4, symbol="BUSDT"),
        trade(0.5, 5, key="candle"),
    ]
    assert sorted(t.r for t in rec.one_at_a_time(rows)) == [1, 3, 4, 5]


def test_tiers_need_enough_trades_over_enough_weeks() -> None:
    def tier(weeks: int, per_week: int, mean: float, spread: float) -> str:
        rng = np.random.default_rng(1)
        rows = [
            (T0 + w * WEEK, mean + spread * float(rng.choice((-1, 1))))
            for w in range(weeks)
            for _ in range(per_week)
        ]
        return rec.measure(rows).tier

    assert tier(11, 10, 0.5, 0.1) == "unmeasured" and tier(13, 2, 0.5, 0.1) == "unmeasured"
    assert tier(30, 3, 0.5, 0.2) == "proven"
    assert tier(30, 3, 0.3, 4.0) == "trial"
    assert tier(30, 3, -0.3, 0.2) == "losing"


def test_trades_of_one_week_are_not_independent_evidence() -> None:
    rng = np.random.default_rng(3)
    weekly = rng.normal(0.2, 1.0, 20)
    same = [(T0 + w * WEEK, float(weekly[w])) for w in range(20) for _ in range(10)]
    once = [(T0 + w * WEEK, float(weekly[w])) for w in range(20)]
    a, b = rec.measure(same), rec.measure(once)
    assert a.trades == 200 and a.mean_r == pytest.approx(b.mean_r)
    assert a.low_r == pytest.approx(b.low_r)  # ten copies of a week say no more than one


def test_records_use_only_trades_closed_by_then_and_two_years() -> None:
    rows = [trade(0, -1), trade(800, 1, hold=1), trade(805, 5, hold=10)]
    got = rec.records_at(rows, T0 + 810 * DAY_MS, ["trend_4h", "candle"])
    assert got["trend_4h"].trades == 1 and got["trend_4h"].mean_r == 1
    assert got["candle"].tier == "unmeasured"


def walk(rows: list[rec.SetupTrade], start: int, end: int, max_open: int = 3) -> dict:
    return rec.walk_forward(
        rows,
        T0 + start * DAY_MS,
        T0 + end * DAY_MS,
        keys=["trend_4h"],
        min_score=65,
        min_reward_risk=2.0,
        risk_pct=1.0,
        max_open=max_open,
    )


def test_walk_forward_trades_a_strategy_only_after_it_has_a_good_record() -> None:
    good = [trade(d, 1.0 if d % 3 else -0.5) for d in range(0, 300, 2)]
    got = walk(good, 60, 300)
    assert 0 < got["engine"]["trades"] < got["every_setup"]["trades"]
    assert got["engine"]["mean_r"] == pytest.approx(0.5, abs=0.1) and got["engine"]["return_pct"] > 0
    assert set(got["by_record"]) == {"unmeasured", "proven"}

    bad = [trade(d, -1.0 if d % 3 else 0.5) for d in range(0, 300, 2)]
    lost = walk(bad, 60, 300)
    assert lost["engine"]["trades"] == 0 and lost["every_setup"]["return_pct"] < 0
    assert lost["engine"]["mean_r"] is None and lost["curve"] == []


def test_results_after_the_decision_do_not_change_it() -> None:
    past = [trade(d, 1.0 if d % 3 else -0.5) for d in range(0, 200, 2)]
    a = walk([*past, trade(210, 5.0)], 60, 220)
    b = walk([*past, trade(210, -1.0)], 60, 220)
    assert a["engine"]["trades"] == b["engine"]["trades"]


def test_the_account_limits_open_positions_and_one_per_coin() -> None:
    past = [trade(d, 1.0 if d % 3 else -0.5) for d in range(0, 200, 2)]
    many = [trade(210, 1.0, symbol=f"C{i}USDT", hold=5) for i in range(6)]
    again = [trade(211, 1.0, symbol="C0USDT", hold=5)]
    base = walk(past, 60, 240)["engine"]["trades"]
    assert walk([*past, *many, *again], 60, 240)["engine"]["trades"] == base + 3
    assert walk([*past, *many, *again], 60, 240, max_open=5)["engine"]["trades"] == base + 5


def test_the_account_does_not_trade_money_it_does_not_have() -> None:
    free, capped = rec.Account(10.0, 5), rec.Account(10.0, 5, max_value=1.0)
    for a in (free, capped):  # 10% risk over a 5% stop would be a position of twice the account
        assert a.take(trade(0, 1.0, symbol="AUSDT", hold=1))
        a.settle(T0 + 2 * DAY_MS)
    assert free.equity == pytest.approx(1.10) and capped.equity == pytest.approx(1.05)
    full = rec.Account(10.0, 5, max_value=1.0)
    assert full.take(trade(0, 1.0, symbol="AUSDT")) and not full.take(trade(0.1, 1.0, symbol="BUSDT"))


def test_no_new_trades_after_the_daily_loss() -> None:
    a = rec.Account(1.0, 10)
    for i in range(4):
        assert a.take(trade(0, -1.0, symbol=f"L{i}USDT", hold=0.1))
    a.settle(T0 + DAY_MS // 2)
    assert a.equity == pytest.approx(0.96) and not a.take(trade(0.6, 1.0, symbol="XUSDT"))
    assert a.take(trade(1.1, 1.0, symbol="XUSDT"))  # a new day


def test_holding_and_the_monthly_basket() -> None:
    assert rec.hold(np.array([100.0, 150, 75, 120])) == {
        "return_pct": pytest.approx(20),
        "max_drawdown_pct": pytest.approx(50),
    }
    days = 90
    t = T0 + np.arange(days, dtype=np.int64) * DAY_MS

    def coin(last: float) -> Bars:
        c = np.linspace(100, last, days)
        return Bars(Timeframe.D1, t, c, c, c, c, np.ones(days))

    end = T0 + days * DAY_MS
    whole = [(T0, end)]
    got = rec.basket({"A": coin(200), "B": coin(100)}, {"A": whole, "B": whole}, T0 + DAY_MS, end)
    assert 40 < got["return_pct"] < 60
    # a coin that left the universe after the first month stops counting
    left = {"A": whole, "B": [(T0, T0 + 31 * DAY_MS)]}
    assert (
        rec.basket({"A": coin(200), "B": coin(100)}, left, T0 + DAY_MS, end)["return_pct"] > got["return_pct"]
    )
