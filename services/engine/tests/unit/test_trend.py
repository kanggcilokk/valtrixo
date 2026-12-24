"""The mode that is long or short BTC and ETH: its rule, no look-ahead, honest accounting, and the live
version that has to be the one that was tested."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from tests.synthetic import T0, trending_15m
from tests.unit.test_modes import FREE, daily
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import records as rec
from valtrixo.decision import trend as tr
from valtrixo.forecast.features import Funding
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars, aggregate

RULE = mo.TrendRule()
COSTS = rec.costs_for("futures", 0.05, 0.02, 5)


def cut(b: Bars, a: int, z: int) -> Bars:
    return Bars(b.timeframe, *(x[a:z] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))


def run(b: Bars, rule: mo.TrendRule = RULE, costs: Any = FREE, **kw: Any) -> list[mo.ModeTrade]:
    return tr.trades("BTCUSDT", b, rule, costs, **{"start": T0, **kw})


def hill(up: int = 150, down: int = 150, step: float = 0.01) -> Bars:
    """Flat, up, down, up again: a trend for each side."""
    moves = np.concatenate([np.zeros(110), np.full(up, step), np.full(down, -step), np.full(80, step)])
    return daily(100 * np.exp(np.cumsum(moves)))


# ------------------------------------------------------------------------------------------------ the rule
def test_a_side_changes_only_when_the_price_is_well_past_the_average() -> None:
    close = np.concatenate([np.full(30, 100.0), [101.5, 103, 101, 99, 97.5, 99, 101.5, 104]])
    (side,) = tr.sides(close, [10])
    assert side[:31].tolist() == [0] * 31  # within 2% of a flat average nothing is known yet
    assert side[31:].tolist() == [1, 1, 1, -1, -1, -1, 1]
    assert tr.votes(close, (10, 20))[30] == 0  # and nothing is said until every side is known


def test_all_have_to_agree_to_get_in_and_most_of_them_to_stay() -> None:
    assert [tr.wanted(v, 0, RULE) for v in (3, 1, 0, -1, -3)] == [1, 0, 0, 0, -1]
    assert [tr.wanted(v, 1, RULE) for v in (3, 1, -1, -3)] == [1, 1, 0, -1]
    assert [tr.wanted(v, -1, RULE) for v in (3, 1, -1, -3)] == [1, 0, -1, -1]
    strict, longs = mo.TrendRule(strict=True), mo.TrendRule(side=1)
    assert tr.wanted(1, 1, strict) == 0 and tr.wanted(3, 1, strict) == 1
    assert tr.wanted(-3, 0, longs) == 0 and tr.wanted(3, 0, longs) == 1


def test_it_is_long_on_the_way_up_and_short_on_the_way_down() -> None:
    b = hill()
    up, down, again = run(b)
    assert [up.side, down.side, again.side] == [1, -1, 1]
    assert up.closed and down.closed and not again.closed and min(up.result, down.result, again.result) > 0.1
    vote = tr.votes(b.close, RULE.days)
    ends = b.open_time + DAY_MS
    for t in (up, down):
        i, j = (int(np.searchsorted(ends, ms)) for ms in (t.signal_ms, t.exit_ms))
        assert vote[i] == 3 * t.side and abs(vote[i - 1]) < 3  # the first close on which all agree
        assert vote[j] * t.side <= 0 < vote[j - 1] * t.side  # the first without a majority
        assert t.entry_ms == t.signal_ms and t.result == pytest.approx(
            t.side * (b.open[j + 1] / b.open[i + 1] - 1)
        )
        assert len(t.marks) == j - i - 1
    assert down.signal_ms > up.exit_ms  # out for a while in between


def test_nothing_of_later_days_is_used() -> None:
    m15 = trending_15m(420 * 96, seed=3, drift=0.0, wave=0.35, period=9000)
    b = aggregate(m15, Timeframe.D1)
    whole = run(b, costs=COSTS)
    assert len(whole) >= 5 and {t.side for t in whole} == {1, -1}
    for n in range(150, len(b), 23):
        part = run(cut(b, 0, n), costs=COSTS)
        known = int(b.open_time[n - 1]) + DAY_MS
        done = [t for t in whole if t.closed and t.exit_ms < known]
        assert part[: len(done)] == done
        for t in part[len(done) :]:
            assert not t.closed or t.exit_ms >= known - DAY_MS


def test_a_stop_ends_it_and_the_same_side_waits_until_they_disagreed() -> None:
    b = hill(up=170, down=20)
    first = run(b)[0]
    k = int(np.searchsorted(b.open_time, first.entry_ms)) + 40
    b.low[k] = b.close[k] * 0.5  # a crash within the day that is over by its close
    stopped, *rest = run(b)
    i = int(np.searchsorted(b.open_time, first.entry_ms))
    atr = float(ind.atr(b.high, b.low, b.close, 14)[i - 1])
    assert stopped.exit_ms == b.open_time[k] + DAY_MS and stopped.stop_distance == pytest.approx(
        3 * atr / b.open[i]
    )
    assert stopped.result == pytest.approx(-stopped.stop_distance)
    assert not [t for t in rest if t.side > 0 and t.signal_ms < first.exit_ms]  # they went on agreeing
    # a gap through the stop is paid in full
    b = hill(up=170, down=20)
    b.open[k] = b.low[k] = b.open[i] * 0.4
    assert run(b)[0].result == pytest.approx(-0.6) and run(b)[0].exit_ms == b.open_time[k]


def test_a_trend_that_is_older_than_five_days_is_not_joined() -> None:
    b = hill()
    vote = tr.votes(b.close, RULE.days)
    agreed = tr.agreed_days(vote, RULE)
    first = int(np.flatnonzero(agreed == 1)[0])
    assert agreed[first - 1] == 0 and agreed[first : first + 4].tolist() == [1, 2, 3, 4]
    # another side starts counting again
    assert tr.agreed_days(np.array([3, 3, -3, -3, 1, -3]), RULE).tolist() == [1, 2, 1, 2, 0, 1]
    ends = b.open_time + DAY_MS
    on_time = run(b, start=int(ends[first + tr.JOIN_DAYS - 1]))
    late = run(b, start=int(ends[first + tr.JOIN_DAYS]))
    assert on_time[0].side == 1 and on_time[0].signal_ms == int(ends[first + tr.JOIN_DAYS - 1])
    assert late[0].side == -1  # it waited for the next one
    x = tr.now(cut(b, 0, first + 12), RULE)
    assert x is not None and x.days == 12


def test_costs_and_funding_are_paid_by_both_sides_as_they_are_live() -> None:
    assert tr.result(100, 100, 1, COSTS) == pytest.approx(-0.0022, abs=1e-5)
    assert tr.result(100, 100, -1, COSTS) == pytest.approx(-0.0022, abs=1e-5)
    assert tr.result(100, 80, -1, FREE) == pytest.approx(0.2)
    hours = np.arange(1, 10, dtype=np.int64) * 8 * 3_600_000
    f = Funding(hours, np.full(9, 0.001))
    assert tr.paid(f, 0, DAY_MS, 1) == pytest.approx(0.003)
    assert tr.paid(f, 0, DAY_MS, -1) == pytest.approx(-0.003)  # a short receives it
    assert tr.paid(f, int(hours[0]), DAY_MS, 1) == pytest.approx(0.002)  # not the one before the entry
    assert tr.paid(None, 0, DAY_MS, 1) == 0


def test_the_page_can_say_which_close_changes_what() -> None:
    m15 = trending_15m(420 * 96, seed=3, drift=0.0, wave=0.35, period=9000)
    b = aggregate(m15, Timeframe.D1)
    seen: set[int] = set()
    for n in range(150, len(b), 7):
        d = cut(b, 0, n)
        x = tr.now(d, RULE)
        assert x is not None
        seen.add(x.vote)

        def next_vote(price: float, x: Any = x) -> int:
            """The vote if the next close were ``price`` with today's averages."""
            total = 0
            for _n, mean, side in x.averages:
                away = price / mean - 1
                total += 1 if away > tr.BAND else -1 if away < -tr.BAND else side
            return total

        if x.long_above is not None:
            assert next_vote(x.long_above * 1.0001) == 3 and next_vote(x.long_above * 0.9999) < 3
        if x.short_below is not None:
            assert next_vote(x.short_below * 0.9999) == -3 and next_vote(x.short_below * 1.0001) > -3
        if x.vote > 0:
            assert x.out_long is not None
            assert next_vote(x.out_long * 0.9999) <= 0 < next_vote(x.out_long * 1.0001)
        if x.vote < 0:
            assert x.out_short is not None
            assert next_vote(x.out_short * 1.0001) >= 0 > next_vote(x.out_short * 0.9999)
        assert (x.long_above is None) == (x.vote == 3) and (x.short_below is None) == (x.vote == -3)
    assert seen == {-3, -1, 1, 3}
    assert tr.now(cut(b, 0, 90), RULE) is None


# ------------------------------------------------------------------------------------------- the account
def test_it_risks_its_own_share_and_the_others_keep_theirs() -> None:
    mode = next(m for m in mo.MODES if m.key == "futures_trend")
    assert mode.risk == 0.015 and not mode.market_filter and mode.side == 0 and mode.term == "trend"
    assert {m.risk for m in mo.MODES if m.term != "trend"} == {0.01}
    t = mo.ModeTrade("BTCUSDT", -1, T0, T0, T0 + 5 * DAY_MS, -0.1, 0.1, 1e9, ())
    lost = mo.run_account([t], T0, T0 + 10 * DAY_MS, risk=mode.risk)
    assert lost.total == pytest.approx(-0.015)
    assert mo.run_account([t], T0, T0 + 10 * DAY_MS).total == pytest.approx(-0.01)
    assert pp.position_value([], 0.1, mode.risk)[0] == pytest.approx(0.15)
    assert pp.position_value([], 0.01, mode.risk)[0] == pytest.approx(0.20)  # the limit per coin stays


def test_the_report_knows_random_accounts_and_what_tax_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tr, "START", T0)
    monkeypatch.setattr(tr, "RANDOM_ACCOUNTS", 40)
    rng = np.random.default_rng(4)
    legs = [np.full(int(rng.integers(60, 160)), 0.008 * (-1) ** i) for i in range(12)]
    moves = np.concatenate([np.zeros(100), *legs])[:700]
    coins = {s: daily(100 * np.exp(np.cumsum(moves + rng.normal(0, 0.01, 700)))) for s in tr.COINS}
    mode = next(m for m in mo.MODES if m.key == "futures_trend")
    end = T0 + 700 * DAY_MS
    rows = [t for s, b in coins.items() for t in tr.trades(s, b, RULE, COSTS, start=T0)]
    luck = tr.random_totals(coins, RULE, COSTS, {}, end, mode.risk)
    assert len(luck) == 40 and luck == sorted(luck)
    assert luck == tr.random_totals(coins, RULE, COSTS, {}, end, mode.risk)  # the same every time
    r = mo.report(mode, rows, T0, end, coins["BTCUSDT"], COSTS, luck=luck)
    assert r["side"] == "both" and r["term"] == "trend" and r["random"]["accounts"] == 40
    assert r["random"]["beaten"] > 0.9  # trends of a few months are what the rule is made for
    paid = r["after_tax"]
    assert paid["abroad"]["return_pct"] < paid["local"]["return_pct"] < r["account"]["return_pct"]
    assert paid["abroad"]["tax_pct"] == 1.0 and paid["local"]["tax_pct"] == 0.21
    short = {s: cut(b, 0, 250) for s, b in coins.items()}
    assert tr.random_totals(short, RULE, COSTS, {}, end, mode.risk) == []


# ------------------------------------------------------------------------------------------------ live
@pytest.mark.parametrize("seed", [3, 5, 8])
def test_live_trades_are_those_of_the_history_test(seed: int) -> None:
    m15 = trending_15m(420 * 96, seed=seed, drift=0.0, wave=0.35, period=9000)
    b = aggregate(m15, Timeframe.D1)
    hours = np.arange(int(b.open_time[0]), int(b.open_time[-1]), 32 * rec.M15, dtype=np.int64)
    funding = Funding(hours, np.full(len(hours), 0.0002))
    atr = ind.atr(b.high, b.low, b.close, 14)
    rows = run(b, costs=COSTS, funding=funding)
    reasons = set()
    assert len(rows) >= 4
    for t in rows:
        i = int(np.searchsorted(b.open_time, t.signal_ms))
        nothing = cut(m15, 0, 0)
        entered = (t.entry_ms, float(b.open[i]))  # as the database keeps it from the first candle on

        def at(
            ms: int, i: int = i, t: mo.ModeTrade = t, paid: Funding | None = None, entered: Any = entered
        ) -> pp.Trade:
            """The trade as it is known at ``ms``, from the candles closed by then."""
            days = int(np.searchsorted(b.open_time + DAY_MS, ms, side="right"))
            newest = int(b.open_time[days - 1]) + DAY_MS
            today = cut(m15, *(int(np.searchsorted(m15.open_time, x)) for x in (newest, ms)))
            d1 = cut(b, 0, days)
            return pp.follow_trend(
                d1, today, t.signal_ms, t.signal_ms, float(atr[i - 1]), t.side, RULE, COSTS, entered, paid
            )

        assert at(t.signal_ms, entered=None).state == "waiting"
        first = at(t.signal_ms + rec.M15, entered=None)
        assert (first.entry_ms, first.entry) == (t.entry_ms, at(t.signal_ms + rec.M15).entry)
        end = int(m15.open_time[-1]) + rec.M15
        for ms in range(t.signal_ms + rec.M15, min(t.exit_ms, end) - DAY_MS, 41 * rec.M15):
            seen = at(ms)
            assert seen.state == "open" and seen.entry_ms == t.entry_ms
            assert seen.stop_distance == pytest.approx(t.stop_distance)
        whole = pp.follow_trend(
            b, nothing, t.signal_ms, t.signal_ms, float(atr[i - 1]), t.side, RULE, COSTS, None, funding
        )
        if not t.closed:
            assert whole.state == "open"
            continue
        assert whole.state == "closed" and whole.exit_ms == t.exit_ms
        assert whole.result == pytest.approx(t.result, abs=1e-9)
        assert [x for _ms, x in whole.marks] == pytest.approx([x for _ms, x in t.marks], abs=1e-9)
        live = at(t.exit_ms + rec.M15, paid=funding)
        assert live.state == "closed" and live.reason == whole.reason
        assert live.result == pytest.approx(t.result, abs=1e-6)
        reasons.add(whole.reason)
    assert "trend" in reasons


def test_your_own_position_ends_by_the_same_rule_from_your_own_price() -> None:
    m15 = trending_15m(420 * 96, seed=3, drift=0.0, wave=0.35, period=9000)
    b = aggregate(m15, Timeframe.D1)
    atr = ind.atr(b.high, b.low, b.close, 14)
    for t in [x for x in run(b, costs=COSTS) if x.closed]:
        i = int(np.searchsorted(b.open_time, t.signal_ms))
        late = t.entry_ms + 5 * 3_600_000  # five hours after the signal
        j = int(np.searchsorted(m15.open_time, late))
        own = pp.follow_own_trend(
            b, cut(m15, j, j + 300), late, float(m15.open[j]), float(atr[i - 1]), t.side, RULE, COSTS
        )
        assert own.state == "closed" and own.stop == pytest.approx(
            m15.open[j] - 3 * t.side * float(atr[i - 1])
        )
        if own.reason == "trend":
            assert own.exit_ms == t.exit_ms


def test_a_stop_is_seen_within_the_quarter_hour_on_both_sides() -> None:
    b = hill()
    up, down, _again = run(b)
    for t in (up, down):
        i = int(np.searchsorted(b.open_time, t.signal_ms))
        d1 = cut(b, 0, i + 5)
        start = int(d1.open_time[-1]) + DAY_MS
        p = float(d1.close[-1])
        x = np.full(8, p)
        today = Bars(
            Timeframe.M15, start + np.arange(8, dtype=np.int64) * rec.M15, x, x.copy(), x.copy(), x, x
        )
        atr = float(ind.atr(b.high, b.low, b.close, 14)[i - 1])
        args = (t.signal_ms, t.signal_ms, atr, t.side, RULE, FREE, (t.entry_ms, float(b.open[i])))
        assert pp.follow_trend(d1, today, *args).state == "open"
        (today.low if t.side > 0 else today.high)[5] = p * (0.5 if t.side > 0 else 2)
        hit = pp.follow_trend(d1, today, *args)
        assert hit.state == "closed" and hit.reason == "stop" and hit.exit_ms == today.open_time[5] + rec.M15
        assert hit.result == pytest.approx(-t.stop_distance)
