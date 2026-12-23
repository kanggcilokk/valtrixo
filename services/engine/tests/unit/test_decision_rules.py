"""The decision engine's rules: entry zone, score, reward/risk and the last checks."""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from valtrixo.decision import rules as dr
from valtrixo.signals.exits import PRESETS
from valtrixo.signals.strategies import STRATEGIES

GOOD = dr.SetupFacts(
    side=1,
    tier="proven",
    mean_r=0.3,
    volume_ratio=2.0,
    extension_atr=0.5,
    confluence=2,
    trend_1d=True,
    trend_4h=True,
    trend_1h=True,
    btc_4h=True,
    btc_1d=True,
    reward_risk=3.0,
    quote_volume_24h=2e8,
    spread_bps=1.0,
    forecast="with",
)


def checks(x: dr.SetupFacts, **kw: object) -> dr.Checks:
    options = {"total": 80.0, "min_score": 65.0, "min_reward_risk": 2.0} | kw
    return dr.check_signal(x, **options)  # type: ignore[arg-type]


def test_sources_leave_out_long_term_and_15m_strategies_and_spot_never_shorts() -> None:
    spot, futures = dr.sources("spot"), dr.sources("futures")
    assert set(spot) | set(futures) == set(dr.SOURCES)
    assert all(STRATEGIES[k].spec.horizon == "short" for k in dr.SOURCES)
    assert all(STRATEGIES[k].spec.entry_timeframe.value != "15m" for k in dr.SOURCES)
    assert all(STRATEGIES[k].spec.side == "long" for k in spot)
    assert "trend_4h_short" in futures and "trend_4h_short" not in spot
    assert dr.sources("futures", "short") == [k for k in futures if STRATEGIES[k].spec.side == "short"]


def test_entry_zone_limits_chasing_more_than_waiting_for_a_pullback() -> None:
    zone = dr.entry_zone(100, 2.0, 1)
    assert (zone.low, zone.high) == (99.0, 100.5)
    assert dr.entry_zone(100, 2.0, -1) == dr.Zone(99.5, 101.0)
    assert dr.entry_zone(100, 10.0, 1).high == 101.0  # never more than 1% past the signal price


@pytest.mark.parametrize(
    ("side", "candle", "expected"),
    [
        (1, (100.2, 101, 99.5), "fill"),
        (1, (101.0, 102, 100.8), "wait"),  # above the zone: not chased
        (1, (101.0, 102, 95.9), "invalid"),  # the stop is touched before an entry
        (1, (95.0, 96, 94), "invalid"),  # opens below the stop
        (-1, (99.8, 100, 98), "fill"),
        (-1, (99.0, 99.2, 98), "wait"),
        (-1, (99.0, 104.1, 98), "invalid"),
    ],
)
def test_entry_step(side: int, candle: tuple[float, float, float], expected: str) -> None:
    zone = dr.entry_zone(100, 2.0, side)
    assert dr.entry_step(zone, 100 - side * 4, side, *candle) == expected


def test_score_adds_up_and_spans_zero_to_a_hundred() -> None:
    best = dr.score(GOOD)
    assert best.total == 100 and sum(p.maximum for p in best.parts) == 100
    worst = dr.score(
        dr.SetupFacts(
            1, "losing", -0.3, 0.5, 4.0, 0, False, False, False, False, False, 0.5, 1e6, 30, "against"
        )
    )
    assert worst.total == 0
    shown = best.to_dict()
    assert shown["total"] == 100 and len(shown["parts"]) == 6  # type: ignore[arg-type]


def test_an_unproven_forecast_is_neutral() -> None:
    neutral = dr.score(dataclasses.replace(GOOD, forecast="none"))
    assert next(p.points for p in neutral.parts if p.code == "forecast") == 12.5


def test_unknown_facts_do_not_score_as_good() -> None:
    x = dr.facts_from(
        {"close": 100.0},
        side=1,
        tier="trial",
        mean_r=0.1,
        confluence=0,
        reward_risk=None,
        quote_volume_24h=0,
    )
    assert not any((x.trend_1d, x.trend_4h, x.trend_1h, x.btc_4h, x.btc_1d))
    assert math.isnan(x.extension_atr) and dr.score(x).total < 30


def test_reward_risk_weighs_every_target_after_costs() -> None:
    # 30% at 2R, 20% at 4R, the trailing half counted at 4R
    assert dr.average_target_r(dr.TREND_PLAN) == pytest.approx(3.4)
    free = dr.reward_risk(dr.TREND_PLAN, 100, 95, 0.0)
    paid = dr.reward_risk(dr.TREND_PLAN, 100, 95, 0.0015)
    assert free == pytest.approx(3.4) and paid == pytest.approx((17 - 0.3) / 5.3)
    assert dr.reward_risk(PRESETS["trend"], 100, 95, 0.0) is None  # no fixed target
    assert dr.plan_for("trend_4h") is dr.TREND_PLAN and dr.TREND_PLAN.max_hold_hours == 168


@pytest.mark.parametrize(
    ("changes", "options", "words"),
    [
        ({"tier": "losing"}, {}, "rugi di histori"),
        ({"tier": "unmeasured"}, {}, "belum cukup"),
        ({}, {"total": 64.0}, "Skor 64"),
        ({"forecast": "against"}, {}, "Forecast"),
        ({"reward_risk": 1.5}, {}, "Reward/risk"),
        ({"reward_risk": None}, {}, "Reward/risk"),
        ({"spread_bps": 35.0}, {}, "Spread"),
        ({}, {"sizing_reasons": ["Batas rugi harian tercapai."]}, "rugi harian"),
        ({}, {"liquidation_distance": 0.03, "stop_distance": 0.04, "leverage": 10}, "Likuidasi"),
        ({}, {"funding_rate": 0.002}, "Funding"),
    ],
)
def test_one_failed_check_is_enough(changes: dict, options: dict, words: str) -> None:
    got = checks(dataclasses.replace(GOOD, **changes), **options)
    assert len(got.blocked) == 1 and words in got.blocked[0]


def test_a_good_setup_passes_and_its_risks_are_told() -> None:
    assert checks(GOOD) == dr.Checks([], [])
    assert not checks(GOOD, funding_rate=-0.002).blocked  # funding paid to this side is no problem
    got = checks(
        dataclasses.replace(GOOD, tier="trial", trend_1d=False, btc_4h=False, extension_atr=3.0),
        funding_rate=0.0004,
        leverage=5,
        liquidation_distance=0.08,
        stop_distance=0.04,
    )
    assert not got.blocked and len(got.risks) == 6


def test_support_of_other_strategies_is_counted_in_the_last_day_only() -> None:
    n = 200
    a, b, c = np.zeros(n, bool), np.zeros(n, bool), np.zeros(n, bool)
    a[150] = b[150 - 95] = c[150 - 96] = True
    assert dr.recent_count({"a": a, "b": b, "c": c}, "a", 150) == 1
    b[:] = False
    b[151] = True  # a later setup does not count
    assert dr.recent_count({"a": a, "b": b}, "a", 150) == 0
