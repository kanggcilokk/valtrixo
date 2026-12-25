"""Which strategy earned in which kind of market (docs/REGIMES.md): cells, conditions and verdicts."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from valtrixo.core.timeframes import DAY_MS, HOUR_MS
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision import records as rec
from valtrixo.opportunity.regime import Regime

T0 = 1_700_006_400_000  # a midnight
N = 600


def day(i: int, trend: str, volatility: str = "normal") -> Regime:
    return Regime(T0 + i * DAY_MS, 1.0, 1.0, 1.0, None, 0.01, 1.0, trend, volatility, False)


def market() -> pm.Days:
    """Thirty days up, thirty down, over and over; volatility high in the first half and low in the second."""
    labels = ("bullish", "bearish")
    return pm.Days([day(i, labels[i // 30 % 2], "high" if i < N // 2 else "low") for i in range(N)])


def trades(per_day: int, up: float, down: float, spread: float = 0.5) -> list[pm.Result]:
    """Every day ``per_day`` trades, on average ``up`` R on bullish days and ``down`` R on bearish ones."""
    rng = np.random.default_rng(5)
    out = []
    for i in range(N - 1):
        mean = up if i // 30 % 2 == 0 else down
        for k in range(per_day):
            r = mean + spread * float(rng.standard_normal())
            out.append(pm.Result(T0 + i * DAY_MS + (k + 1) * HOUR_MS, r, r - 0.05))
    return out


def by_regime(rows: list[pm.Result], random: list[pm.Result] | None = None) -> dict[str, pm.Cell]:
    found = pm.cells(rows, random or [], market(), T0, T0 + N * DAY_MS)
    assert [(c.kind, c.regime) for c in found] == list(pm.CELLS)
    return {c.regime: c for c in found}


# ------------------------------------------------------------------------------------------------ the days
def test_a_trade_belongs_to_the_newest_day_that_had_ended() -> None:
    d = market()
    at = np.array([T0 - 1, T0, T0 + DAY_MS - 1, T0 + DAY_MS, T0 + (N - 1) * DAY_MS + 1, T0 + N * DAY_MS])
    assert d.index(at).tolist() == [-1, 0, 0, 1, N - 1, -1], "a day that is over tells nothing any more"


def test_periods_end_with_the_label_and_with_a_gap() -> None:
    d = pm.Days([day(i, "bullish") for i in (0, 1, 2, 5, 6)] + [day(7, "bearish"), day(8, "bullish")])
    assert d.period["trend"].tolist() == [0, 0, 0, 1, 1, 2, 3]


def test_the_middle_counts_days_of_the_regime_only() -> None:
    d = pm.Days([day(i, "bearish" if i < 10 or i >= 90 else "bullish") for i in range(100)])
    assert d.middle("trend", "bearish", T0, T0 + 100 * DAY_MS) == T0 + 495 * DAY_MS // 10
    assert d.middle("trend", "sideways", T0, T0 + DAY_MS) == T0


# ----------------------------------------------------------------------------------------------- the cells
def test_every_trade_is_in_one_trend_and_one_volatility_cell() -> None:
    rows = trades(2, 0.3, -0.2)
    c = by_regime(rows)
    assert c["bullish"].stats.trades + c["bearish"].stats.trades == len(rows)
    assert c["high"].stats.trades + c["low"].stats.trades == len(rows)
    assert c["sideways"].stats.trades == c["normal"].stats.trades == 0
    assert c["bullish"].stats.mean_r == pytest.approx(0.3, abs=0.06)
    assert c["bearish"].stats.mean_r == pytest.approx(-0.2, abs=0.06)
    assert c["bullish"].dear_r == pytest.approx((c["bullish"].stats.mean_r or 0) - 0.05)
    assert c["bullish"].periods == 10 and c["high"].periods == 1 and c["bullish"].days == 300


def test_trades_outside_the_test_and_outside_the_known_days_do_not_count() -> None:
    rows = [pm.Result(T0 + i * DAY_MS, 1.0, 1.0) for i in (-3, 5, 6, 50)]
    found = pm.cells(rows, [], market(), T0, T0 + 10 * DAY_MS)
    assert found[0].stats.trades == 2


# --------------------------------------------------------------------------------------------- the verdict
def test_an_edge_in_one_regime_only_passes_there_only() -> None:
    rows, noise = trades(3, 0.4, -0.1), trades(3, 0.0, 0.0)
    c, z = by_regime(rows, noise), pm.strictness(20)
    good, checks = pm.judge(c["bullish"], c["bullish"], z)
    assert good == "passed" and all(checks.values())
    bad, checks = pm.judge(c["bearish"], c["bearish"], z)
    assert bad == "failed" and checks["double_cost"] is False and checks["enough"] is True
    assert pm.judge(c["sideways"], None, z)[0] == "few"


def test_without_the_older_years_or_random_entries_it_stays_a_candidate() -> None:
    c, z = by_regime(trades(3, 0.4, 0.0), trades(3, 0.0, 0.0))["bullish"], pm.strictness(20)
    assert pm.judge(c, None, z)[0] == "candidate"
    thin = replace(c, stats=replace(c.stats, trades=pm.MIN_OLDER - 1))
    assert pm.judge(c, thin, z)[1]["older_years"] is None
    lost = replace(c, dear_r=-0.01)
    verdict, checks = pm.judge(c, lost, z)
    assert verdict == "candidate" and checks["older_years"] is False
    alone = replace(c, random_r=None)
    verdict, checks = pm.judge(alone, c, z)
    assert verdict == "candidate" and checks["better_than_random"] is None


@pytest.mark.parametrize(
    ("change", "missed"),
    [
        ({"dear_r": 0.0}, "double_cost"),
        ({"halves": (0.4, -0.01)}, "both_halves"),
        ({"halves": (0.4, None)}, "both_halves"),
        ({"random_r": 0.45}, "better_than_random"),
    ],
)
def test_each_of_the_first_four_is_needed(change: dict[str, object], missed: str) -> None:
    c = by_regime(trades(3, 0.4, 0.0), trades(3, 0.0, 0.0))["bullish"]
    verdict, checks = pm.judge(replace(c, **change), c, 0.0)  # type: ignore[arg-type]
    assert verdict == "failed" and checks[missed] is False


@pytest.mark.parametrize("change", [{"periods": 2}, {"trades": 59}, {"weeks": 11}])
def test_too_few_examples_say_nothing(change: dict[str, int]) -> None:
    c = by_regime(trades(3, 0.4, 0.0), trades(3, 0.0, 0.0))["bullish"]
    if "periods" in change:
        c = replace(c, periods=change["periods"])
    else:
        c = replace(c, stats=replace(c.stats, **change))
    assert pm.judge(c, c, 0.0)[0] == "few"


def test_the_bar_rises_with_the_number_of_combinations() -> None:
    assert pm.strictness(1) == pytest.approx(2.394, abs=0.001)  # one-sided 5% over six cells
    assert pm.strictness(1) < pm.strictness(10) < pm.strictness(24) == pytest.approx(3.39, abs=0.01)


def test_of_strategies_without_an_edge_hardly_any_passes() -> None:
    """Five hundred strategies that throw dice, on days that all share a mood per week."""
    d = pm.Days([day(i, "bullish" if i // 20 % 2 else "bearish") for i in range(N)])
    z, passed, candidates = pm.strictness(500), 0, 0
    for seed in range(500):
        rng = np.random.default_rng(seed)
        mood = 0.3 * rng.standard_normal(N // 7 + 1)
        at = np.sort(rng.integers(0, (N - 1) * 24, 300))
        r = mood[at // (7 * 24)] + rng.standard_normal(300)
        rows = [
            pm.Result(T0 + int(t) * HOUR_MS, float(x), float(x) - 0.02) for t, x in zip(at, r, strict=True)
        ]
        zero = [pm.Result(T0 + i * DAY_MS, 0.0, 0.0) for i in range(N - 1)]
        for c in pm.cells(rows, zero, d, T0, T0 + N * DAY_MS)[:2]:
            verdict, _checks = pm.judge(c, c, z)
            passed += verdict == "passed"
            candidates += verdict == "candidate"
    assert passed <= 1 and candidates < 0.09 * 1000


def test_trades_of_a_mode_are_counted_in_multiples_of_their_risk() -> None:
    made = ("AAA", -1, T0, T0, T0 + DAY_MS, 0.06, 0.12, 1e6, ())
    rows = [mo.ModeTrade(*made), mo.ModeTrade(*made, closed=False), mo.ModeTrade(*made, filled=False)]
    (one,) = pm.from_modes(rows, 0.003)
    assert one.r == pytest.approx(0.5) and one.dear == pytest.approx(0.475)


def test_a_row_holds_everything_a_verdict_was_based_on() -> None:
    c = by_regime(trades(3, 0.4, 0.0), trades(3, 0.0, 0.0))["bullish"]
    row = pm.row("futures", "trend_1d_short", "short", "recent", c, c, 3.0, (T0, T0 + DAY_MS))
    assert row["verdict"] == "passed" and set(row["checks"]) == {
        "enough",
        "double_cost",
        "both_halves",
        "better_than_random",
        "older_years",
        "not_luck",
    }
    s = c.stats
    assert s.mean_r is not None and s.low_r is not None
    error = (s.mean_r - s.low_r) / rec.Z95
    assert row["details"]["strict_low_r"] == pytest.approx(s.mean_r - 3 * error)
