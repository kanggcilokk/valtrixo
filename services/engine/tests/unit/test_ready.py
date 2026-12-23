"""When PAPER results are enough to start with real money."""

import numpy as np
import pytest

from valtrixo.decision import ready as rd

EXPECTED = {"average_pct": 1.0, "max_drawdown_pct": 20.0}
GOOD = [6.0, -4.0] * 20  # +1% on average, 40 trades


def judged(**over: object) -> dict[str, bool | None]:
    given = {"passed": True, "days": 75, "results_pct": GOOD, "fall_pct": 8.0, "expected": EXPECTED} | over
    return {n.code: n.met for n in rd.needs(**given)}  # type: ignore[arg-type]


def test_everything_has_to_hold() -> None:
    assert judged() == dict.fromkeys(("history", "days", "trades", "average", "fall"), True)
    assert rd.ready(rd.needs(True, 75, GOOD, 8.0, EXPECTED))
    for over, code in (
        ({"passed": False}, "history"),
        ({"days": 59}, "days"),
        ({"fall_pct": 21.0}, "fall"),
        ({"results_pct": [3.0, -4.0] * 20}, "average"),  # it lost
    ):
        found = judged(**over)
        assert found[code] is False and sum(x is not True for x in found.values()) == 1


def test_few_trades_say_nothing_however_good_they_are() -> None:
    few = rd.needs(True, 200, [10.0] * 29, 0.0, EXPECTED)
    assert [n.met for n in few] == [True, True, False, None, None] and not rd.ready(few)
    assert not rd.ready(rd.needs(True, 200, GOOD, 0.0, {}))  # nothing to compare with


@pytest.mark.parametrize(("shift", "met"), [(0.0, True), (-3.0, False)])
def test_worse_than_the_test_by_more_than_chance(shift: float, met: bool) -> None:
    rng = np.random.default_rng(3)
    r = rng.normal(0, 4, 60)
    r = r - r.mean() + 5.0 + shift  # the test promised 5% a trade
    found = {n.code: n for n in rd.needs(True, 90, r.tolist(), 5.0, {**EXPECTED, "average_pct": 5.0})}
    n = found["average"]
    assert n.met is met and n.have == pytest.approx(5.0 + shift)
    assert n.need is not None and 4.0 < n.need < 5.0


def test_a_small_promise_still_asks_for_a_profit() -> None:
    found = {n.code: n for n in rd.needs(True, 90, GOOD, 5.0, {**EXPECTED, "average_pct": 0.1})}
    assert found["average"].need == 0.0 and found["average"].met
