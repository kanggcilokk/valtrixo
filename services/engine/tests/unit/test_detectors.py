"""The detectors for levels and ranges (docs/DETECTORS.md): their rules, and that nothing else notices."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from tests.unit.test_opportunities import FUTURES, cut, walk
from valtrixo.categories import rules as cr
from valtrixo.categories.watch import near
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.opportunity import detect
from valtrixo.opportunity import results as rs
from valtrixo.signals import levels as lv
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import DETECTORS, MODE_STRATEGIES, STRATEGIES, any_strategy

ENGINE = Path(__file__).resolve().parents[2]
T0 = 20_000 * DAY_MS


# ------------------------------------------------------------------------------------------------ the levels
def test_a_support_has_to_hold_twice_and_is_known_three_days_later() -> None:
    low = np.full(40, 110.0)
    low[10], low[20] = 100.0, 101.0  # within half an ATR of 4
    close, atr = np.full(40, 112.0), np.full(40, 4.0)
    level = lv.tested_support(low, close, atr)
    assert np.isnan(level[:23]).all()  # one swing low is no support, and the second needs its three days
    assert level[23:].tolist() == [100.5] * 17
    assert np.isnan(lv.tested_support(np.where(low == 101, 103.0, low), close, atr)).all()  # too far apart
    near_ = low.copy()
    near_[20], near_[14] = 110.0, 101.0  # four days after the first
    assert np.isnan(lv.tested_support(near_, close, atr)).all()


def test_a_support_ends_with_a_close_clearly_below_it() -> None:
    low = np.full(40, 110.0)
    low[10], low[20] = 100.0, 101.0
    close, atr = np.full(40, 112.0), np.full(40, 4.0)
    close[30] = 98.6  # not further than half an ATR below 100.5, but the price is under it
    level = lv.tested_support(low, close, atr)
    assert np.isnan(level[30]) and level[31] == 100.5
    close[30] = 98.4
    assert np.isnan(lv.tested_support(low, close, atr)[30:]).all()


def test_a_lost_support_counts_for_ten_days_or_until_it_is_won_back() -> None:
    low = np.full(60, 110.0)
    low[10], low[20] = 100.0, 101.0
    close, atr = np.full(60, 112.0), np.full(60, 4.0)
    close[30:] = 99.4  # a quarter of an ATR below 100.5 is 99.5
    lost = lv.lost_support(low, close, atr)
    assert np.isnan(lost[:30]).all() and lost[30:40].tolist() == [100.5] * 10 and np.isnan(lost[40:]).all()
    close[34] = 102.6  # half an ATR above
    assert np.flatnonzero(np.isfinite(lv.lost_support(low, close, atr))).tolist()[:4] == [30, 31, 32, 33]
    close[30:] = 99.6
    assert np.isnan(lv.lost_support(low, close, atr)).all()


def test_ranges() -> None:
    t = np.arange(260)
    close = 100 + 6 * np.sin(t / 3)
    high, low, atr = close + 1, close - 1, np.full(260, 2.0)
    floor, top = lv.flat_range(high, low, close, atr, 0.3)
    some = np.isfinite(floor)
    assert some.mean() > 0.6 and (top[some] - floor[some] <= 20).all()
    up = 100 * 1.01**t
    assert np.isnan(lv.flat_range(up + 1, up - 1, up, up * 0.01, 0.3)[0]).all()  # straight up is no range
    assert np.isnan(lv.flat_range(high, low, close, atr * 3, 0.3)[0]).all()  # lower than three ATR
    calm = np.where(t < 230, close, 100 + 0.5 * np.sin(t / 3))
    top20 = lv.narrow_range(calm + 1, calm - 1, calm, 20)
    assert np.isnan(top20[:198]).all() and np.isfinite(top20[252:]).all()
    assert np.isnan(lv.narrow_range(calm[:150] + 1, calm[:150] - 1, calm[:150], 20)).all()  # too young


# --------------------------------------------------------------------------------------------- the detectors
def hourly(n: int, seed: int, wave: float = 0.0) -> tuple[Bars, Bars]:
    """Hourly candles of ``n`` days that swing, and their days."""
    close = 100 * walk(n * 24, 0.0, 0.006, seed) * (1 + wave * np.sin(np.arange(n * 24) / 170))
    o = np.concatenate([[close[0]], close[:-1]])
    spread = np.random.default_rng(seed).uniform(0.001, 0.008, len(close))
    high, low = np.maximum(o, close) * (1 + spread), np.minimum(o, close) * (1 - spread)
    h1 = Bars(Timeframe.H1, T0 + np.arange(len(close)) * HOUR_MS, o, high, low, close, np.ones(len(close)))
    shape = (n, 24)
    d1 = Bars(
        Timeframe.D1,
        T0 + np.arange(n) * DAY_MS,
        o.reshape(shape)[:, 0],
        high.reshape(shape).max(1),
        low.reshape(shape).min(1),
        close.reshape(shape)[:, -1],
        np.ones(n),
    )
    return h1, d1


def test_no_detector_knows_what_comes_later() -> None:
    fired: dict[str, int] = {}
    for seed in range(4):
        h1, d1 = hourly(420, seed, 0.12)
        full = {k: s.evaluate(rec.frames_from(h1, d1)) for k, s in DETECTORS.items()}
        rng = np.random.default_rng(seed)
        for k, whole in full.items():
            at = np.flatnonzero(whole.entry)
            fired[k] = fired.get(k, 0) + len(at)
            for i in [*rng.choice(at, min(3, len(at)), replace=False), *rng.choice(len(whole.entry), 3)]:
                hours = int(whole.open_time[i] + rec.M15 - T0) // HOUR_MS
                if hours < 30 * 24:
                    continue
                then = rec.frames_from(cut(h1, 0, hours), cut(d1, 0, hours // 24))
                j = np.flatnonzero(whole.open_time == T0 + hours * HOUR_MS - rec.M15)[0]
                assert DETECTORS[k].evaluate(then).entry[-1] == whole.entry[j], (k, seed, hours)
    assert min(fired.values()) >= 5, fired


def test_each_entry_is_what_its_rules_say() -> None:
    for seed in range(4):
        h1, d1 = hourly(420, seed, 0.12)
        frames = rec.frames_from(h1, d1)
        for k, s in DETECTORS.items():
            got = s.evaluate(frames)
            for i in np.flatnonzero(got.entry):
                hour = int(got.open_time[i] + rec.M15 - T0) // HOUR_MS - 1
                f = {n: float(v[i]) for n, v in got.features.items()}
                c, before = h1.close[hour], h1.close[hour - 1]
                past = slice(max(0, (hour + 1 - 1) // 24 - 20), hour // 24)  # days that had ended
                if k == "narrow_range":
                    assert f["range_top"] == d1.high[past].max() and before <= f["range_top"] < c
                elif k == "range_floor":
                    edge = f["range_floor"] + 0.15 * (f["range_top"] - f["range_floor"])
                    assert f["range_floor"] == d1.low[past].min() and before <= edge < c
                    assert h1.low[hour - 23 : hour + 1].min() >= f["range_floor"]
                else:
                    assert c < f["level"] <= h1.high[hour] + 0.25 * f["atr"]
                    assert h1.high[hour] <= f["level"] + 0.5 * f["atr"]


def test_the_plans_are_those_that_were_tested() -> None:
    assert dr.plan_for("narrow_range") == dr.plan_for("retest_short") == dr.TREND_PLAN
    floor = dr.plan_for("range_floor")
    assert (floor.atr_mult, floor.trail_atr_mult, floor.max_hold_hours) == (1.0, 3.0, 168)
    assert [(t.pct, t.fraction) for t in floor.take_profits] == [(2.0, 0.3), (4.0, 0.2)]


# ------------------------------------------------------------------------------------------- only recorded
def test_no_engine_mode_or_lab_knows_the_detectors() -> None:
    assert not set(DETECTORS) & {*STRATEGIES, *MODE_STRATEGIES, *dr.SOURCES}
    for market in ("spot", "futures"):
        assert not set(DETECTORS) & set(dr.sources(market))
        assert set(dr.detectors(market)) <= set(detect.tracked(market))
        assert all(market in any_strategy(k).spec.markets for k in dr.detectors(market))
    assert dr.detectors("spot") == ["narrow_range", "range_floor"]
    assert dr.detectors("futures") == ["narrow_range", "range_floor", "retest_short"]
    assert not {k for m in mo.MODES for k in m.strategies} & set(DETECTORS)
    users = {
        p.relative_to(ENGINE / "valtrixo").as_posix()
        for p in (ENGINE / "valtrixo").rglob("*.py")
        if re.search(r"\bDETECTORS\b|\.detectors\(|\bdetectors=", p.read_text())
    }
    assert users == {
        "api/routes_opportunities.py",  # to say which they are
        "categories/rules.py",  # which asks more of them
        "decision/regimes.py",
        "decision/rules.py",
        "opportunity/detect.py",
        "opportunity/service.py",
        "opportunity/verify.py",
        "signals/strategies.py",
    }


def test_the_strategies_are_measured_the_same_with_and_without_them() -> None:
    h1, d1 = hourly(420, 5, 0.12)
    btc = rec.frames_from(*hourly(420, 6, 0.1))
    where: Any = ("ABCUSDT", "futures", h1, d1, btc, [(T0 + 60 * DAY_MS, T0 + 420 * DAY_MS)], FUTURES)
    alone = rec.setup_trades(*where)
    kept: dict[str, Any] = {}
    both = rec.setup_trades(*where, None, kept, dr.detectors("futures"))
    assert [t for t in both if t.key not in DETECTORS] == alone and len(alone) > 50
    found = {t.key for t in both} - {t.key for t in alone}
    assert found and found <= set(DETECTORS) <= set(kept)


def cell(kind: str, regime: str, verdict: str, *, older: bool, mean: float = 0.2) -> Any:
    class Row:
        trades, low_r, win_rate, mean_r = 100, mean - 0.1, 0.5, mean

    Row.kind, Row.regime, Row.verdict = kind, regime, verdict  # type: ignore[attr-defined]
    Row.checks = {"enough": True, "older_years": older, "not_luck": False}  # type: ignore[attr-defined]
    return Row


@pytest.mark.parametrize(
    ("key", "older", "category"),
    [
        ("trend_1d", False, "opportunity"),  # as before
        ("narrow_range", True, "opportunity"),
        ("narrow_range", False, "rejected"),  # chosen from many: the recent years alone say too little
    ],
)
def test_a_detector_has_to_have_earned_in_the_older_years_too(key: str, older: bool, category: str) -> None:
    cells = {
        ("trend", "sideways"): cell("trend", "sideways", "candidate", older=older),
        ("volatility", "normal"): cell("volatility", "normal", "failed", older=False, mean=0.05),
    }
    proof = cr.prove(key, cells, "sideways", "normal")
    assert proof.category == category and proof.why == ("" if category == "opportunity" else "not_proven")
    assert (proof.lead is not None) == (category == "opportunity")


def test_a_detector_that_nobody_tested_gets_no_category() -> None:
    assert cr.keys_of("spot", "narrow_range", ()) == ["narrow_range"]
    assert cr.keys_of("spot", "retest_short", ()) == []  # there is no short on Spot
    assert cr.prove("narrow_range", {}, "sideways", "normal").why == "not_tested"


def test_its_reason_is_no_filter() -> None:
    got = rs.refusals([{"by": "strategy", "code": "recorded_only", "text": ""}], [], [{"code": "not_proven"}])
    assert ("strategy", "recorded_only") not in rs.FILTERS and "recorded_only" in rs.OTHERS
    assert got == {"strategy": {"recorded_only"}, "category": {"not_proven"}}


def test_the_watchlist_leaves_them_out() -> None:
    h1, d1 = hourly(420, 3, 0.12)
    for hours in range(300 * 24, 420 * 24, 97):
        frames = rec.frames_from(cut(h1, 0, hours), cut(d1, 0, hours // 24))
        assert all(near(k, frames, None) is None for k in DETECTORS)
