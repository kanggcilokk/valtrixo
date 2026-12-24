"""The test of the two trading modes: no look-ahead, honest accounting, and noise that must not pass."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
import pytest

from tests.synthetic import T0, trending_15m
from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import STRATEGIES, any_strategy

COSTS = rec.costs_for("spot", 0.1, None, 5)
FREE = ExecutionRules(fee=0.0, market_cost=0.0)
ALWAYS = mo.Market(np.array([0, 10**15]), np.array([True, True]))


def daily(closes: np.ndarray, start: int = T0, width: float = 0.01) -> Bars:
    n = len(closes)
    o = np.concatenate([[closes[0]], closes[:-1]])
    high, low = np.maximum(o, closes) * (1 + width), np.minimum(o, closes) * (1 - width)
    return Bars(
        Timeframe.D1,
        start + np.arange(n, dtype=np.int64) * DAY_MS,
        o,
        high,
        low,
        closes,
        np.full(n, 1e6),
    )


def cut(b: Bars, n: int) -> Bars:
    return Bars(b.timeframe, *(x[:n] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))


def healthy(b: Bars) -> mo.Market:
    return mo.Market(b.open_time + DAY_MS, np.ones(len(b), dtype=bool))


def everywhere(b: Bars) -> list[tuple[int, int]]:
    return [(int(b.open_time[0]), int(b.open_time[-1]) + 2 * DAY_MS)]


def weeks(b: Bars, market: mo.Market | None = None, costs: Any = FREE, **kw: Any) -> list[mo.ModeTrade]:
    # the test bars are too short for a real 200-day average, so the market is given
    m = market or healthy(b)
    old, mo.MARKET_DAYS = mo.MARKET_DAYS, 1
    try:
        return mo.weeks_trades("AUSDT", b, m, everywhere(b), costs, **kw)
    finally:
        mo.MARKET_DAYS = old


def trade(day: float, result: float, days: float = 5, symbol: str = "AUSDT", **kw: Any) -> mo.ModeTrade:
    at = T0 + int(day * DAY_MS)
    values = {
        "symbol": symbol,
        "side": 1,
        "signal_ms": at,
        "entry_ms": at,
        "exit_ms": at + int(days * DAY_MS),
        "result": result,
        "stop_distance": 0.10,
        "volume": 1e8,
        "marks": (),
    }
    return mo.ModeTrade(**(values | kw))


# --------------------------------------------------------------------------------------------- the rules
def test_the_market_is_judged_by_finished_days_only() -> None:
    up = daily(np.linspace(100, 200, 260))
    m = mo.Market.of(up)
    end = int(up.open_time[230]) + DAY_MS
    assert m.at(np.array([end]), 1)[0] and not m.at(np.array([end]), -1)[0]
    early = int(up.open_time[150]) + DAY_MS  # the average does not exist yet: neither side is supported
    assert not m.at(np.array([early]), 1)[0] and not m.at(np.array([early]), -1)[0]
    stale = int(up.open_time[-1]) + 5 * DAY_MS
    assert not m.at(np.array([stale]), 1)[0]
    # a crash today is not known during the day
    closes = np.append(np.linspace(100, 200, 260), 50.0)
    crash = mo.Market.of(daily(closes))
    last = int(up.open_time[0]) + 260 * DAY_MS
    assert crash.at(np.array([last + HOUR_MS]), 1)[0] and not crash.at(np.array([last + DAY_MS]), 1)[0]


def test_the_weeks_mode_buys_the_day_after_and_sells_when_the_trend_is_over() -> None:
    closes = np.concatenate([np.full(90, 100.0), np.linspace(101, 200, 60), np.linspace(198, 150, 40)])
    b = daily(closes)
    (t, *rest) = weeks(b)
    up = mo.horizons_up(b.close)
    bought = int(np.flatnonzero(up == 1.0)[0])
    assert t.signal_ms == b.open_time[bought] + DAY_MS == t.entry_ms  # next day's open
    sold = int(np.flatnonzero((up <= mo.LEAVE_AT) & (np.arange(len(up)) > bought))[0])
    assert t.exit_ms == b.open_time[sold] + DAY_MS and t.closed
    assert t.result == pytest.approx(b.open[sold + 1] / b.open[bought + 1] - 1)
    assert t.marks[0][0] == t.entry_ms + DAY_MS and len(t.marks) == sold - bought - 1
    assert not rest
    dear = weeks(b, costs=COSTS)[0]
    assert t.result - dear.result == pytest.approx(2 * 0.0016 * 1.3, rel=0.4)


def test_a_crash_is_stopped_at_the_open_when_it_gaps() -> None:
    closes = np.concatenate([np.full(90, 100.0), np.linspace(101, 130, 30), [60.0], np.full(20, 60.0)])
    b = daily(closes)
    b.open[120] = 70.0  # opens far below the stop
    b.high[120], b.low[120] = 71.0, 59.0
    t = weeks(b)[0]
    assert t.exit_ms == b.open_time[120] and t.closed
    assert t.result == pytest.approx(70.0 / b.open[int((t.entry_ms - T0) // DAY_MS)] - 1)
    assert t.result < -t.stop_distance  # a gap costs more than the stop


def test_weeks_trades_do_not_change_when_later_days_are_added() -> None:
    rng = np.random.default_rng(4)
    b = daily(100 * np.exp(np.cumsum(rng.normal(0.001, 0.03, 700))))
    whole = weeks(b)
    for n in (300, 450, 600):
        early = [t for t in weeks(cut(b, n)) if t.closed]
        # the open of the day after the cut is not known there
        assert early == [t for t in whole if t.exit_ms <= T0 + n * DAY_MS][: len(early)]
    assert len(whole) > 5


def test_only_months_in_the_universe_and_a_healthy_market_are_bought() -> None:
    b = daily(np.linspace(100, 300, 200))
    ends = b.open_time + DAY_MS
    assert weeks(b, mo.Market(ends, np.zeros(len(b), dtype=bool))) == []
    old, mo.MARKET_DAYS = mo.MARKET_DAYS, 1
    try:
        span = [(T0 + 150 * DAY_MS, T0 + 160 * DAY_MS)]
        (t,) = mo.weeks_trades("AUSDT", b, healthy(b), span, FREE)
    finally:
        mo.MARKET_DAYS = old
    assert t.signal_ms == span[0][0] and not t.closed  # held on after the coin left the universe


def test_a_coin_that_is_delisted_is_valued_at_its_last_price() -> None:
    b = daily(np.concatenate([np.full(90, 100.0), np.linspace(101, 150, 30)]))
    (t,) = weeks(b)
    assert not t.closed and t.exit_ms == b.open_time[-1] + DAY_MS
    assert t.result == pytest.approx(b.close[-1] / b.open[int((t.entry_ms - T0) // DAY_MS)] - 1)


def test_being_a_day_late_enters_a_day_later() -> None:
    b = daily(np.concatenate([np.full(90, 100.0), np.linspace(101, 200, 60), np.linspace(198, 150, 40)]))
    now, late = weeks(b)[0], weeks(b, late_days=1)[0]
    assert late.signal_ms == now.signal_ms and late.entry_ms == now.entry_ms + DAY_MS


def test_days_trades_know_the_market_and_do_not_look_ahead() -> None:
    m15 = trending_15m(260 * 96, seed=5, drift=0.0002, wave=0.05, period=900)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    btc = rec.frames_from(h1, d1)
    end = int(h1.open_time[-1]) + HOUR_MS
    keys = ("trend_4h", "trend_1d")
    spans = [(T0 + 60 * DAY_MS, end)]
    market = mo.Market.of(d1)

    def run(a: Bars, b: Bars) -> list[tuple[mo.ModeTrade, bool]]:
        return mo.days_trades("AUSDT", 1, keys, a, b, btc, market, spans, COSTS)

    whole = run(h1, d1)
    assert whole and not any(ok for t, ok in whole if t.signal_ms < T0 + 199 * DAY_MS)
    assert any(ok for _t, ok in whole)
    n = 230
    early = run(cut(h1, n * 24), cut(d1, n))
    known = [x for x in whole if x[0].exit_ms <= T0 + n * DAY_MS]
    assert known and known == [x for x in early if x[0].closed]
    # the same trades as the engine's own record, for those that ended
    plain = {(t.key, t.entry_ms): t for t in rec.setup_trades("AUSDT", "spot", h1, d1, btc, spans, COSTS)}
    for t, _ok in whole:
        if t.closed:
            same = [
                p for (k, at), p in plain.items() if k in keys and at == t.entry_ms and p.exit_ms == t.exit_ms
            ]
            assert same and any(np.sign(p.r) == np.sign(t.result) for p in same)


def test_random_entries_share_the_coin_the_exits_and_the_allowed_time() -> None:
    m15 = trending_15m(260 * 96, seed=5, drift=0.0002, wave=0.05, period=900)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    btc, market = rec.frames_from(h1, d1), mo.Market.of(d1)
    coin = mo.DaysCoin("AUSDT", 1, ("trend_4h", "trend_1d"), h1, d1, btc, market, COSTS)
    span = [(T0 + 205 * DAY_MS, T0 + 240 * DAY_MS)]
    real = [t for t, ok in coin.setups(span) if ok]
    pool = coin.random(real, span, True)
    assert real and len(pool) == len(real) and all(0 < len(d) <= mo.RANDOM_DRAWS for d in pool)
    for t, draws in zip(real, pool, strict=True):
        assert {d.key for d in draws} == {t.key} and t.key in ("trend_4h", "trend_1d")
        assert all(span[0][0] <= d.signal_ms < span[0][1] for d in draws)
        assert all(market.at(np.array([d.signal_ms]), 1)[0] for d in draws)
    assert pool == coin.random(real, span, True)  # the same every time
    assert coin.random(real, [(T0 + 60 * DAY_MS, T0 + 100 * DAY_MS)], True) == []  # BTC's average is unknown
    free = coin.random(real, [(T0 + 60 * DAY_MS, T0 + 100 * DAY_MS)], False)
    assert free and all(d.signal_ms < T0 + 100 * DAY_MS for draws in free for d in draws)


def test_random_accounts_are_ranked_against_the_mode() -> None:
    pool = [[trade(d, 0.1), trade(d + 1, -0.1)] for d in range(0, 300, 10)]
    totals = mo.random_totals(pool, T0, T0 + 320 * DAY_MS)
    assert len(totals) == mo.RANDOM_ACCOUNTS and totals == sorted(totals) and totals[0] < 0 < totals[-1]
    assert mo.beaten(totals, 9.0) == 1.0 and mo.beaten(totals, -0.9) == 0.0 and mo.beaten([], 1.0) == 0.0
    assert mo.random_totals([], T0, T0 + 9 * DAY_MS) == []


def outcome(
    total: float, random: list[float], *, dear: float | None = None, trades: int = 100
) -> dict[str, Any]:
    """What ``with_older`` reads of a report. Percentages; ``random`` are the random accounts."""
    account = {"return_pct": total, "yearly_pct": total / 3, "max_drawdown_pct": 9.0}
    others = ("enough", "double_cost", "better_than_btc", "both_halves", "potential_right")
    beaten = float(np.mean(np.array(random) < total))
    return {
        "from": T0,
        "to": T0 + DAY_MS,
        "account": account,
        "double_cost": account | {"return_pct": total if dear is None else dear},
        "random": {"beaten": beaten, "return_pct": 1.0, "totals_pct": sorted(random)},
        "checks": [{"code": c, "passed": True} for c in others]
        + [{"code": "better_than_random", "passed": beaten >= mo.RANDOM_BEATEN}],
        "verdict": "paper" if beaten >= mo.RANDOM_BEATEN else "failed",
        "monthly_low_strict_pct": -0.1,
        "trades": trades,
        "coins": 50,
        "delisted_coins": 4,
        "hold_btc": {},
        "hold_basket": {},
        "years": [],
    }


def test_a_mode_has_to_earn_in_the_older_years_too() -> None:
    now, spread = outcome(50, [-5.0] * 100), [float(x) for x in range(-50, 50)]

    def failed(r: dict[str, Any]) -> set[str]:
        return {c["code"] for c in r["checks"] if not c["passed"]}

    good = mo.with_older(now, outcome(20, spread))
    assert (
        good["verdict"] == "paper" and failed(good) == set() and good["older"]["account"]["return_pct"] == 20
    )
    assert mo.with_older(now, outcome(20, spread, dear=-1))["verdict"] == "failed"
    assert failed(mo.with_older(now, outcome(20, spread, dear=-1))) == {"older_years"}
    assert failed(mo.with_older(now, outcome(20, spread, trades=29))) == {"older_years"}
    # nothing measured: the weekly verdict stands
    assert mo.with_older(now, None) == now | {"older": None}
    # a comparison gets the figures and no verdict of its own
    plain = now | {"random": None}
    assert mo.with_older(plain, outcome(20, spread) | {"random": None})["checks"] == now["checks"]
    assert now["checks"][-1]["code"] == "better_than_random"  # the report itself is not changed


def test_a_near_miss_passes_only_when_both_periods_together_beat_more_random_accounts() -> None:
    near = outcome(50, [0.0] * 92 + [60.0] * 8)
    assert near["verdict"] == "failed"
    strong = mo.with_older(near, outcome(40, [0.0] * 100))
    # 1.5 x 1.4 against 1.6 x 1.0: better than all of them together
    assert strong["older"]["together_beaten"] == 1.0 and strong["verdict"] == "paper"
    weak = mo.with_older(near, outcome(5, [0.0] * 60 + [30.0] * 40))
    # 1.575 against 1.0 and 1.3 (92%) and 1.6 and 2.08 (8%)
    assert weak["older"]["together_beaten"] == pytest.approx(0.92) and weak["verdict"] == "failed"
    # enough over both periods does not help a mode that lost in the older years
    lost = mo.with_older(near, outcome(10, [0.0] * 100, dear=-3))
    assert lost["older"]["together_beaten"] > mo.TOGETHER_BEATEN and lost["verdict"] == "failed"


# ------------------------------------------------------------------------------------------- the account
def run(rows: list[mo.ModeTrade], days: int = 60, **kw: Any) -> mo.Run:
    return mo.run_account(rows, T0, T0 + days * DAY_MS, **kw)


def test_one_percent_is_risked_and_no_borrowed_money_is_used() -> None:
    assert run([trade(0, 0.10)]).total == pytest.approx(
        0.01
    )  # 1% risk over a 10% stop = a tenth of the money
    tight = run([trade(0, 0.10, stop_distance=0.01)])
    assert tight.total == pytest.approx(0.02)  # 1% over a 1% stop would be everything: held to 20% per coin
    many = [trade(0, 0.10, symbol=f"C{i:02d}USDT", stop_distance=0.02) for i in range(12)]
    all_in = run(many)
    assert all_in.taken == 5 and all_in.total == pytest.approx(0.10)  # five times 20%, never more than all
    small = [trade(0, 0.10, symbol=f"C{i:02d}USDT") for i in range(12)]
    assert run(small).taken == mo.MAX_POSITIONS


def test_a_loss_on_paper_counts_before_it_is_taken() -> None:
    marks = tuple((T0 + d * DAY_MS, x) for d, x in ((1, -0.5), (2, -0.5), (3, 0.0)))
    r = run([trade(0, 0.10, days=5, marks=marks)])
    assert r.fall == pytest.approx(0.05) and r.total == pytest.approx(0.01)


def test_costs_order_and_one_trade_per_coin() -> None:
    assert run([trade(0, 0.10)], extra_cost=0.02).total == pytest.approx(0.008)
    rows = [trade(0, 0.1), trade(1, 5.0), trade(5, 0.1), trade(2, 0.1, symbol="BUSDT")]
    assert [t.signal_ms for t in mo.one_per_coin(rows) if t.symbol == "AUSDT"] == [T0, T0 + 5 * DAY_MS]
    # when there is room for one, the coin that trades most goes first
    full = [trade(0, 0.0, symbol=f"F{i}USDT", stop_distance=0.02, days=30) for i in range(4)]
    a, b = (
        trade(1, 0.5, symbol="THIN", volume=1e6, stop_distance=0.02),
        trade(1, 0.1, symbol="BIG", stop_distance=0.02),
    )
    assert run([*full, a, b]).total == pytest.approx(0.02)


def test_trades_outside_the_period_are_left_out_and_open_ones_are_valued() -> None:
    marks = ((T0 + 59 * DAY_MS, 0.2), (T0 + 60 * DAY_MS, 0.3), (T0 + 61 * DAY_MS, 0.9))
    r = run([trade(70, 1.0), trade(58, 1.0, days=30, marks=marks)])
    assert r.taken == 1 and r.total == pytest.approx(0.03)


# ------------------------------------------------------------------------------------------- potential
def test_potential_describes_winners_and_losers_apart() -> None:
    rows = [trade(i, 0.2 + 0.01 * (i % 5), days=20) for i in range(20)] + [
        trade(i, -0.1, days=4) for i in range(30)
    ]
    p = mo.potential(rows)
    assert p is not None and p.win == 0.4 and p.trades == 50
    shown = p.to_dict(0.05)  # for a coin with half the usual stop the moves are half as large
    assert shown["up_pct"] == pytest.approx([10.5, 11.5]) and shown["down_pct"] == pytest.approx([-5, -5])
    assert shown["up_days"] == [20, 20] and shown["down_days"] == [4, 4] and shown["stop_pct"] == -5
    assert mo.potential(rows[:20]) is None  # only winners: nothing to say about losing
    assert mo.potential(rows[15:40]) is None  # too few


def test_what_is_said_comes_only_from_trades_that_had_ended() -> None:
    rng = np.random.default_rng(2)
    rows = [trade(d, float(rng.choice([0.2, -0.1])), days=3) for d in range(0, 400, 2)]
    fair = mo.check_potential(rows)
    assert fair is not None and abs(fair["win_said"] - fair["win_real"]) < 0.1
    # after day 200 everything loses: what was said before must turn out wrong
    turned = [t if t.signal_ms < T0 + 200 * DAY_MS else dataclasses.replace(t, result=-0.1) for t in rows]
    wrong = mo.check_potential(turned)
    assert wrong is not None and wrong["win_said"] - wrong["win_real"] > 0.1
    assert mo.check_potential(rows[:20]) is None


# --------------------------------------------------------------------------------------------- verdict
BTC = {"return_pct": 50.0, "max_drawdown_pct": 60.0}
TOLD = {"win_said": 0.4, "win_real": 0.42, "up_inside": 0.5}


def judged(**kw: Any) -> set[str]:
    rows = [trade(d, 0.02) for d in range(0, 600, 6)]
    r = mo.run_account(rows, T0, T0 + 600 * DAY_MS)
    options = {"trades": rows, "run": r, "dear": r, "halves": [r, r], "btc": BTC, "told": TOLD} | kw
    return {c.code for c in mo.judge(**options) if not c.passed}


def test_every_condition_can_fail_alone() -> None:
    lost = mo.run_account([trade(0, -0.5)], T0, T0 + 600 * DAY_MS)
    assert judged() == set()
    assert judged(trades=[trade(0, 0.1)] * 59) == {"enough"}
    assert judged(dear=lost) == {"double_cost"}
    assert judged(run=lost) == {"better_than_btc"}
    r = mo.run_account([trade(0, 0.5)], T0, T0 + 600 * DAY_MS)
    assert judged(halves=[r, lost]) == {"both_halves"}
    assert judged(told=TOLD | {"win_real": 0.25}) == {"potential_right"}
    assert judged(told=TOLD | {"up_inside": 0.2}) == {"potential_right"}
    assert judged(told=None) == {"potential_right"}
    assert judged(random=[0.0] * 96 + [99.0] * 4) == set()
    assert judged(random=[0.0] * 90 + [99.0] * 10) == {"better_than_random"}
    assert judged(random=[]) == {"better_than_random"}  # nothing to compare with is not a pass


def coins(drift: float, n: int, seed: int) -> dict[str, Bars]:
    """Daily candles. With ``drift`` a coin keeps going the same way for months; without it nothing can be
    earned: the expected price tomorrow is today's."""
    out = {}
    for i in range(n):
        rng = np.random.default_rng(seed + i)
        way = np.sign(rng.normal(size=2000 // 120 + 1)).repeat(120)[:2000]
        moves = rng.normal(0, 0.03, 2000) + drift * way - 0.03**2 / 2
        out[f"C{i:02d}USDT"] = daily(50 * np.exp(np.cumsum(moves)), width=0.015)
    return out


def weeks_report(world: dict[str, Bars]) -> dict[str, Any]:
    btc = daily(np.linspace(100, 101, 2000))  # goes nowhere, always just above its average
    mode = next(m for m in mo.MODES if m.key == "spot_weeks")
    rows = []
    for s, b in world.items():
        rows += mo.weeks_trades(s, b, mo.Market.of(btc), everywhere(b), COSTS)
    start = T0 + 300 * DAY_MS
    return mo.report(mode, rows, start, T0 + 2000 * DAY_MS, btc, COSTS)


def test_a_real_trend_passes_and_noise_rarely_does() -> None:
    trend = weeks_report(coins(0.006, 12, 10))
    assert trend["verdict"] == "proven" and trend["account"]["return_pct"] > 50
    assert all(c["passed"] for c in trend["checks"])
    noise = [weeks_report(coins(0.0, 12, 100 * k)) for k in range(1, 13)]
    assert not any(r["verdict"] == "proven" for r in noise)
    assert sum(r["verdict"] == "paper" for r in noise) <= 2


def test_the_report_shows_years_the_best_trades_and_the_message_figures() -> None:
    r = weeks_report(coins(0.006, 12, 10))
    assert r["without_best"]["return_pct"] < r["account"]["return_pct"] and r["without_best"]["left_out"] == 5
    assert [y["year"] for y in r["years"]] == list(range(2024, 2030))
    worth = np.prod([1 + y["return_pct"] / 100 for y in r["years"]])
    assert worth == pytest.approx(1 + r["account"]["return_pct"] / 100)
    p = r["potential"]
    assert p["up_pct"][0] > 0 > p["down_pct"][1] and 0 < p["win"] < 1
    assert len(r["curve"]) <= 240 and r["curve"][-1][1] == pytest.approx(r["account"]["return_pct"], abs=0.01)


def test_days_the_choice_of_coins_never_saw_are_shown_apart() -> None:
    start = mo.UNSEEN_FROM - 400 * DAY_MS
    first = (start - T0) / DAY_MS
    rows = [trade(first + d, 0.1 if d < 400 else -0.1) for d in range(0, 500, 10)]
    btc = daily(np.linspace(100, 101, 900), start=start - 300 * DAY_MS)
    mode = next(m for m in mo.MODES if m.key == "spot_hours")
    r = mo.report(mode, rows, start, start + 520 * DAY_MS, btc, COSTS, pool=[[t] for t in rows])
    assert r["unseen"]["from"] == mo.UNSEEN_FROM and r["unseen"]["taken"] == 10
    assert r["unseen"]["return_pct"] < 0 < r["account"]["return_pct"] and r["largest"] == mo.LARGEST
    assert r["random"]["beaten"] == 0.0  # the random trades are the same ones here, so nothing is beaten
    assert next(c["passed"] for c in r["checks"] if c["code"] == "better_than_random") is False
    comparison = next(m for m in mo.MODES if m.key == "spot_hours_all")
    plain = mo.report(comparison, rows, start, start + 520 * DAY_MS, btc, COSTS)
    assert plain["unseen"] is None and plain["random"] is None


def test_the_page_can_say_whether_the_market_is_healthy_now() -> None:
    up, down = np.linspace(100, 200, 300), np.linspace(150, 90, 40)
    now = mo.market_now(daily(np.concatenate([up, down])))
    assert now is not None and not now["strong"] and now["distance_pct"] < -20
    assert now["since"] == T0 + 301 * DAY_MS  # the end of the first day below the average
    rising = mo.market_now(daily(up))
    assert rising is not None and rising["strong"] and rising["distance_pct"] > 0
    assert rising["since"] == T0 + mo.MARKET_DAYS * DAY_MS  # as far back as the average exists
    assert mo.market_now(daily(up[:150])) is None


def test_hourly_modes_have_the_daily_rule_as_their_spare() -> None:
    by_key = {m.key: m for m in mo.MODES}
    for key, spare in (
        ("spot_hours", "spot_days"),
        ("futures_hours_long", "futures_days_long"),
        ("futures_hours_fade", "futures_days_fade"),
    ):
        new, old = by_key[key], by_key[spare]
        assert new.every == HOUR_MS and old.every == DAY_MS and old.of == key and old.spare
        assert (new.side, new.coins, new.market) == (old.side, old.coins, old.market)
        assert new.regime == old.regime == 1


def test_the_hourly_breakout_fires_once_in_the_hour_the_daily_level_breaks() -> None:
    n = 130
    closes = np.concatenate([np.linspace(80, 100, 100), np.full(30, 99.0)])
    d1 = daily(closes)
    top = float(d1.high[105:125].max())  # the level on day 125
    hours = np.full(n * 24, 99.0)
    at = 125 * 24
    hours[at + 9 : at + 14] = top * 1.01  # breaks out at 10:00 and falls back at 14:00
    hours[at + 17 : at + 24] = top * 1.02  # and again at 18:00, now until midnight
    t = T0 + np.arange(n * 24, dtype=np.int64) * HOUR_MS
    h1 = Bars(Timeframe.H1, t, hours, hours, hours, hours, np.ones(n * 24))
    frames = rec.frames_from(h1, d1)
    rule = any_strategy("trend_1d_hourly")
    s = rule.evaluate(frames, None)
    fired = [(int(x) - T0 + rec.M15) // HOUR_MS - at for x in s.open_time[s.entry]]
    assert fired == [10, 18]  # the close of the first hour above the level, not the hours after it
    i = int(np.flatnonzero(s.entry)[0])
    atr = ind.atr(d1.high, d1.low, d1.close, 14)
    assert s.features["atr"][i] == pytest.approx(atr[124]) and s.features["breakout_level"][i] == top

    # nothing of the running day or later is used
    known = np.searchsorted(d1.open_time, T0 + 125 * DAY_MS)
    cut_day = rule.evaluate(rec.frames_from(cut(h1, at + 10), cut(d1, known)), None)
    assert bool(cut_day.entry[-1]) and cut_day.features["atr"][-1] == s.features["atr"][i]


def test_at_midnight_the_day_just_over_is_not_its_own_level() -> None:
    n = 120
    d1 = daily(np.concatenate([np.linspace(80, 100, 100), np.full(20, 99.0)]))
    top = float(d1.high[90:110].max())
    hours = np.full(n * 24, 99.0)
    hours[111 * 24 - 1] = top * 1.01  # breaks out in the last hour of day 110
    d1.high[110], d1.close[110] = top * 1.03, top * 1.01  # of which the daily candle has the high already
    t = T0 + np.arange(n * 24, dtype=np.int64) * HOUR_MS
    h1 = Bars(Timeframe.H1, t, hours, hours, hours, hours, np.ones(n * 24))
    s = any_strategy("trend_1d_hourly").evaluate(rec.frames_from(h1, d1), None)
    assert [(int(x) - T0 + rec.M15) // DAY_MS for x in s.open_time[s.entry]] == [111]


def test_the_hourly_fade_compares_with_the_same_days_as_the_daily_one() -> None:
    n = 100
    closes = np.full(n, 100.0)
    closes[60:75] = np.linspace(98, 60, 15)
    closes[75:] = 60.0
    d1 = daily(closes)
    hours = np.repeat(closes, 24)
    hours[84 * 24 + 5 :][:30] = 64.0  # +6.7% on a week ago, from the sixth hour of day 84
    t = T0 + np.arange(n * 24, dtype=np.int64) * HOUR_MS
    h1 = Bars(Timeframe.H1, t, hours, hours, hours, hours, np.ones(n * 24))
    frames = rec.frames_from(h1, d1)
    s = any_strategy("fade_hourly_short").evaluate(frames, None)
    fired = (s.open_time[s.entry] - T0 + rec.M15) // HOUR_MS
    assert fired.tolist() == [84 * 24 + 6] and s.side == -1
    i = int(np.flatnonzero(s.entry)[0])
    assert s.features["change_30d"][i] == pytest.approx(64 / closes[54] - 1)
    assert s.features["change_7d"][i] == pytest.approx(64 / closes[77] - 1)
    at_close = int(np.searchsorted(s.open_time, T0 + 85 * DAY_MS)) - 1  # as the daily rule at that close
    assert s.features["change_30d"][at_close] == pytest.approx(64 / closes[54] - 1)


def hourly(prices: np.ndarray) -> Bars:
    t = T0 + np.arange(len(prices), dtype=np.int64) * HOUR_MS
    return Bars(Timeframe.H1, t, prices, prices, prices, prices, np.ones(len(prices)))


def test_a_sharp_fall_is_bought_once_in_the_hour_it_has_become_large_enough() -> None:
    n = 60
    d1 = daily(np.full(n, 100.0))  # moves 2 a day: 1.25 ATR is 2.5
    hours = np.full(n * 24, 100.0)
    at = 40 * 24
    hours[at + 5 : at + 24] = (99, 98, 97, 96, *[95] * 15)  # -3 in the hour that ends at 08:00
    hours[at + 24 :] = 95.0
    slow = at + 5 * 24
    hours[slow:] = 95 - np.minimum(np.arange(len(hours) - slow) * 0.5, 10)  # as far, but over twenty hours
    s = any_strategy("fall_hourly").evaluate(rec.frames_from(hourly(hours), d1), None)
    fired = [(int(x) - T0 + rec.M15) // HOUR_MS - at for x in s.open_time[s.entry]]
    assert fired == [8] and s.side == 1
    i = int(np.flatnonzero(s.entry)[0])
    atr = float(ind.atr(d1.high, d1.low, d1.close, 14)[39])
    assert s.features["atr"][i] == pytest.approx(atr) and s.features["fell_atr"][i] == pytest.approx(3 / atr)

    # smaller and larger falls are what the comparisons ask for
    keys = ("fall100_hourly", "fall_hourly", "fall150_hourly")
    later = {k: any_strategy(k).evaluate(rec.frames_from(hourly(hours), d1), None) for k in keys}
    hour = {k: (int(x.open_time[x.entry][0]) - T0 + rec.M15) // HOUR_MS - at for k, x in later.items()}
    assert hour == {"fall100_hourly": 8, "fall_hourly": 8, "fall150_hourly": 9}


def with_shocks(days: int, seed: int) -> Bars:
    """A coin that loses up to 12% within a few hours every week or so, and wins it back in the days after."""
    b, rng = trending_15m(days * 96, seed=seed, drift=0.0, wave=0.02, period=900), np.random.default_rng(seed)
    x = np.zeros(days * 96)
    for at in range(20 * 96, days * 96 - 500, 650):
        i, deep, hours = at + int(rng.integers(0, 200)), rng.uniform(0.04, 0.12), int(rng.integers(4, 30))
        x[i : i + hours] -= np.linspace(0, deep, hours)
        x[i + hours : i + hours + 300] -= np.linspace(deep, 0, 300)
    k = np.exp(x)
    return Bars(b.timeframe, b.open_time, b.open * k, b.high * k, b.low * k, b.close * k, b.volume)


def test_a_sharp_fall_uses_nothing_that_comes_later() -> None:
    rng = np.random.default_rng(3)
    m15 = with_shocks(120, 11)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    rule = any_strategy("fall100_hourly")
    whole = rule.evaluate(rec.frames_from(h1, d1), None)
    assert whole.entry.sum() > 5
    ends = {int(x) for x in whole.open_time[whole.entry]}
    for n in rng.integers(40 * 24, len(h1), 25).tolist() + [
        int(np.searchsorted(h1.close_time, x + rec.M15)) + 1 for x in sorted(ends)[-5:]
    ]:
        known = cut(d1, int(np.searchsorted(d1.close_time, h1.close_time[n - 1], side="right")))
        part = rule.evaluate(rec.frames_from(cut(h1, n), known), None)
        assert {int(x) for x in part.open_time[part.entry]} == {
            x for x in ends if x <= int(part.open_time[-1])
        }


def test_missing_hours_do_not_make_a_slow_fall_a_sharp_one() -> None:
    n = 60
    d1 = daily(np.full(n, 100.0))
    hours = np.full(n * 24, 100.0)
    at = 40 * 24
    hours[at:] = 96.0
    whole = hourly(hours)
    keep = np.ones(len(whole), dtype=bool)
    keep[at : at + 6] = False  # the hours of the fall are not there, nor is it known how fast it was
    gap = Bars(Timeframe.H1, *(x[keep] for x in (whole.open_time, *[whole.close] * 4, whole.volume)))
    rule = any_strategy("fall_hourly")
    assert rule.evaluate(rec.frames_from(whole, d1), None).entry.sum() == 1
    assert rule.evaluate(rec.frames_from(gap, d1), None).entry.sum() == 0


def test_a_sharp_fall_is_held_for_two_days_without_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mo, "MARKET_DAYS", 1)
    assert dr.plan_for("fall_hourly") is dr.FALL_PLAN and dr.hold_words(dr.FALL_PLAN) == "2 hari"
    assert dr.hold_words(dr.TREND_PLAN) == "7 hari"
    by_key = {m.key: m for m in mo.MODES}
    assert all(mo.plan_of(k) is dr.FALL_PLAN for k in by_key if k.startswith("spot_fall"))
    assert all(
        mo.plan_of(m.key) is dr.TREND_PLAN
        for m in mo.MODES
        if m.term == "days" and not m.key.startswith("spot_fall")
    )
    m15 = with_shocks(200, 8)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    btc = rec.frames_from(h1, d1)
    coin = mo.DaysCoin("AUSDT", 1, mo.FALL, h1, d1, btc, healthy(d1), COSTS)
    rows = [t for t, ok in coin.setups([(T0 + 30 * DAY_MS, T0 + 190 * DAY_MS)]) if ok]
    assert len(rows) > 5
    assert max(t.exit_ms - t.entry_ms for t in rows) <= 2 * DAY_MS
    # any other moment is held for as long: the random entries it has to beat have the same exits
    others = [t for draws in coin.random(rows, [(T0 + 30 * DAY_MS, T0 + 190 * DAY_MS)], True) for t in draws]
    assert others and max(t.exit_ms - t.entry_ms for t in others) <= 2 * DAY_MS


def test_modes_have_unique_keys_and_every_comparison_belongs_to_a_mode() -> None:
    keys = [m.key for m in mo.MODES]
    assert len(set(keys)) == len(keys) and all(len(mo.row_key(m)) <= 40 for m in mo.MODES)
    assert all(m.of is None or m.of in keys for m in mo.MODES)
    assert [m.key for m in mo.MODES if m.of is None] == [
        "spot_orders",
        "spot_hours",
        "spot_fall",
        "spot_weeks",
        "futures_hours_long",
        "futures_hours_fade",
    ]
    assert [m.key for m in mo.MODES if m.full] == [
        "spot_orders",
        "spot_hours",
        "spot_days",
        "spot_fall",
        "futures_hours_long",
        "futures_days_long",
        "futures_hours_fade",
        "futures_days_fade",
    ]


def test_the_short_mode_sells_the_bounce_of_a_weak_coin_in_a_healthy_market() -> None:
    fade = any_strategy("fade_1d_short")
    m15 = trending_15m(120 * 96, seed=9, drift=0.0, wave=0.0, period=900)
    n = 120
    closes = np.full(n, 100.0)
    closes[80:95] = np.linspace(99, 62, 15)  # -38% in two weeks
    closes[95:] = 60.0
    closes[100:103] = (62, 65, 66)  # +10% from 60 within a week
    closes[103:] = 60.0
    d1 = daily(closes)
    frames = rec.frames_from(aggregate(m15, Timeframe.H1), d1)
    s = fade.evaluate(frames, frames)
    days = np.unique((s.open_time[s.entry] - T0) // DAY_MS)
    assert days.tolist() == [102] and s.side == -1  # +4.8% in a week on day 101 is not enough yet
    assert "fade_1d_short" not in STRATEGIES and "fade_1d_short" not in dr.SOURCES  # not the engine's
    assert dr.plan_for("fade_1d_short") is dr.TREND_PLAN

    ends = d1.open_time + DAY_MS
    old, mo.MARKET_DAYS = mo.MARKET_DAYS, 1
    try:
        h1 = aggregate(m15, Timeframe.H1)
        for healthy_now in (True, False):
            market = mo.Market(ends, np.full(n, healthy_now))
            coin = mo.DaysCoin("AUSDT", -1, mo.FADE, h1, d1, frames, market, COSTS, regime=1)
            assert set(coin.allowed[5000:].tolist()) == {healthy_now}
    finally:
        mo.MARKET_DAYS = old
    by_key = {m.key: m for m in mo.MODES}
    assert by_key["futures_days_fade"].regime == 1 and by_key["futures_days_short"].regime == -1
    assert by_key["futures_hours_long"].regime == by_key["spot_weeks"].regime == 1


def test_a_trial_buys_exactly_what_the_filter_of_its_mode_leaves_out() -> None:
    by_key = {m.key: m for m in mo.MODES}
    for key in mo.TRIALS:
        trial, mode = by_key[key], by_key[str(by_key[key].of)]
        assert trial.market_filter and (trial.regime, mode.regime) == (-1, 1) and mode.of is None
        same = ("market", "side", "term", "strategies", "coins", "every", "late_days")
        assert all(getattr(trial, x) == getattr(mode, x) for x in same)
        assert not trial.full and not trial.spare  # a comparison: it raises no other mode's bar
    ends = T0 + np.arange(1, 5, dtype=np.int64) * DAY_MS
    old, mo.MARKET_DAYS = mo.MARKET_DAYS, 1
    try:
        market = mo.Market(ends, np.array([True, False, True, False]))
        at = ends + HOUR_MS
        assert (market.at(at, 1) ^ market.at(at, -1)).all()
    finally:
        mo.MARKET_DAYS = old


# ------------------------------------------------------------------------------------------- morning orders
def order_world() -> tuple[Bars, Bars, mo.DaysCoin, list[tuple[mo.ModeTrade, bool]]]:
    m15 = trending_15m(260 * 96, seed=5, drift=0.0002, wave=0.05, period=900)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    coin = mo.DaysCoin("AUSDT", 1, mo.HOURLY_TREND, h1, d1, rec.frames_from(h1, d1), mo.Market.of(d1), COSTS)
    return h1, d1, coin, coin.orders(mo.HOURLY_TREND[0], [(T0 + 60 * DAY_MS, T0 + 262 * DAY_MS)])


def test_morning_orders_wait_at_yesterdays_level_for_one_day() -> None:
    h1, d1, _coin, orders = order_world()
    hit = [t for t, _ok in orders if t.filled]
    assert len(hit) > 10 and len(hit) < len(orders)
    top, atr = ind.highest(d1.high, 20), ind.atr(d1.high, d1.low, d1.close, 14)
    for t, _ok in orders:
        d = (t.signal_ms - T0) // DAY_MS - 1  # the day that had just closed
        assert (t.signal_ms - T0) % DAY_MS == 0 and t.order and t.key == "trend_1d_hourly"
        assert 0 <= top[d] - d1.close[d] <= mo.ORDER_REACH * atr[d]
        day = slice((d + 1) * 24, (d + 2) * 24)
        assert t.filled == bool((h1.high[day] > top[d]).any())
        if not t.filled:
            assert t.result == 0 and t.exit_ms == t.signal_ms + DAY_MS and t.marks == ()
            continue
        first = int(np.flatnonzero(h1.high[day] > top[d])[0])
        assert t.signal_ms <= t.entry_ms < t.signal_ms + DAY_MS
        assert t.entry_ms == h1.open_time[day][first]
    # the filter is the same as for the signals: BTC's average does not exist yet in the first 200 days
    assert not any(ok for t, ok in orders if t.signal_ms < T0 + 199 * DAY_MS) and any(ok for _t, ok in orders)


def test_morning_orders_do_not_look_ahead() -> None:
    h1, d1, _coin, orders = order_world()
    n = 230
    a, b = cut(h1, n * 24), cut(d1, n)
    btc = rec.frames_from(a, b)
    early = mo.DaysCoin("AUSDT", 1, mo.HOURLY_TREND, a, b, btc, mo.Market.of(b), COSTS)
    found = early.orders(mo.HOURLY_TREND[0], [(T0 + 60 * DAY_MS, T0 + 262 * DAY_MS)])
    known = [x for x in orders if x[0].exit_ms <= T0 + n * DAY_MS]
    assert len(known) > 20 and known == [x for x in found if x[0].closed and x[0].exit_ms <= T0 + n * DAY_MS]
    # what the last closed day says is the order for a day that has not begun
    last = mo.Mornings.of(b, btc[Timeframe.H4])
    whole = mo.Mornings.of(d1, rec.frames_from(h1, d1)[Timeframe.H4])
    assert last.at[-1] == T0 + n * DAY_MS
    for x, y in ((last.level, whole.level), (last.atr, whole.atr), (last.ok, whole.ok)):
        np.testing.assert_array_equal(x, y[:n])


def quarter(rows: list[tuple[float, float, float, float]]) -> Bars:
    a = np.array(rows)
    t = T0 + np.arange(len(rows), dtype=np.int64) * rec.M15
    return Bars(Timeframe.M15, t, a[:, 0], a[:, 1], a[:, 2], a[:, 3], np.ones(len(rows)))


def test_an_order_is_filled_at_its_level_and_never_above_its_limit() -> None:
    calm = (99.0, 99.5, 98.5, 99.0)
    end = T0 + DAY_MS
    b = quarter([calm, calm, (99, 101, 97, 100.8), (100.8, 102, 100, 101)])
    got = rec.fill_order(b, T0, end, 100.0, 4.0)
    assert got is not None
    rest, price = got
    assert price == pytest.approx(100 * (1 + rec.ORDER_SLIP)) and rest.open_time[0] == T0 + 2 * rec.M15
    # the fall to 97 was before the entry, the rise to 101 after it
    assert (rest.open[0], rest.high[0], rest.low[0], rest.close[0]) == (price, 101, price, 100.8)
    assert b.low[2] == 97 and b.open[2] == 99  # the candles themselves are left alone
    fell_back = rec.fill_order(quarter([(99, 101, 97, 98)]), T0, end, 100.0, 4.0)
    assert fell_back is not None and fell_back[0].low[0] == 98

    # touching the level is not enough, and neither is a rise before or after its day
    assert rec.fill_order(quarter([(99, 100, 98, 99)] * 3), T0, end, 100.0, 4.0) is None
    assert rec.fill_order(b, T0 + 4 * rec.M15, end, 100.0, 4.0) is None
    assert rec.fill_order(b, T0, T0 + 2 * rec.M15, 100.0, 4.0) is None

    # a jump past the limit is not chased: the order waits there until the price is back
    limit = rec.order_limit(100.0, 4.0)
    assert limit == pytest.approx(101.0)
    jump = quarter([calm, (103, 104, 102, 103), (103, 103, 100.5, 101.5), calm])
    waited = rec.fill_order(jump, T0, end, 100.0, 4.0)
    assert waited is not None and waited[1] == limit and waited[0].open_time[0] == T0 + 2 * rec.M15
    assert rec.fill_order(cut(jump, 2), T0, end, 100.0, 4.0) is None


def order(day: float, result: float, days: float = 5, *, hit: bool = True, **kw: Any) -> mo.ModeTrade:
    t = trade(day, result if hit else 0.0, days if hit else 1, order=True, filled=hit, **kw)
    return dataclasses.replace(t, entry_ms=t.signal_ms + (6 * HOUR_MS if hit else 0))


def test_a_coin_with_an_order_is_bought_by_the_order_only() -> None:
    hour = 1 / 24
    waiting = order(10, 0, hit=False)
    later = [trade(10 + 5 * hour, 0.1), trade(11, 0.1), trade(11 + hour, 0.1)]
    # signals of that day, its last hour included, are left to the order; the next day is free again
    assert mo.one_per_coin([*later, waiting]) == [waiting, later[2]]
    same_time = trade(10, 0.1, 2)  # the signal of the hour that closes at midnight came first
    assert mo.one_per_coin([order(10, 0.1), same_time]) == [same_time]
    other = trade(10 + 5 * hour, 0.1, symbol="BUSDT")
    assert mo.one_per_coin([waiting, other]) == [waiting, other]


def test_an_order_keeps_its_place_and_its_money_until_the_day_is_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missed = [order(1, 0, hit=False, symbol=f"C{i}USDT", stop_distance=0.05) for i in range(5)]
    late = trade(1.5, 0.1, symbol="LUSDT")
    r = run([*missed, late])  # five orders of a fifth each: nothing is left for a signal that day
    assert r.taken == 0 and r.total == 0 and r.used == 0
    assert run([*missed[:4], late]).taken == 1
    assert run([*missed, trade(2, 0.1, symbol="LUSDT")]).taken == 1  # the next morning it is free
    monkeypatch.setattr(mo, "MAX_POSITIONS", 2)
    assert run([*missed[:2], late]).taken == 0
    # costs are paid by trades, not by orders that were never hit
    assert run(missed[:1], extra_cost=0.01).total == 0
    assert run([order(1, 0.10)], extra_cost=0.01).total == pytest.approx(0.10 * 0.09)


def test_the_report_counts_orders_apart_from_trades() -> None:
    btc = daily(np.linspace(100, 110, 400))
    rows = [order(200 + 3 * i, 0.05, 2) for i in range(4)]
    rows += [order(201 + 3 * i, 0, hit=False, symbol="BUSDT") for i in range(6)]
    rows += [trade(230 + i * 3, -0.02, 2) for i in range(2)]
    mode = next(m for m in mo.MODES if m.key == "spot_orders")
    got = mo.report(mode, rows, T0 + 200 * DAY_MS, T0 + 300 * DAY_MS, btc, FREE)
    assert got["trades"] == 6 and got["win_rate"] == pytest.approx(4 / 6)
    assert got["average_pct"] == pytest.approx((4 * 5 - 2 * 2) / 6) and got["account"]["taken"] == 6
    o = got["orders"]
    assert (o["placed"], o["hit"], o["days"], o["signals"]) == (10, 4, 10, 2) and o["per_day"] == 1
    plain = next(m for m in mo.MODES if m.key == "spot_hours")
    assert mo.report(plain, rows[-2:], T0 + 200 * DAY_MS, T0 + 300 * DAY_MS, btc, FREE)["orders"] is None
