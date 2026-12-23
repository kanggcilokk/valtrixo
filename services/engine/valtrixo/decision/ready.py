"""When a mode's PAPER results are enough to start with real money, small. Pure functions.

Written down on 23 December 2026, before there were results to look at, so that they cannot be bent to them.
All must hold:

- ``history``: it passed its test on history.
- ``days``: it has watched 60 days on which it was allowed to trade. Days on which BTC was below its 200-day
  average do not count, because nothing could happen on them.
- ``trades``: 30 finished trades. Fewer say nothing, so the two below are not judged before that.
- ``average``: the average trade earned something after costs, and is not clearly worse than in the test: at
  most what chance explains nine times out of ten below it.
- ``fall``: the PAPER account never fell deeper than the test's account did.

This shows that the mode works live as it did in the test. It is no proof that it will earn.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

MIN_DAYS = 60
MIN_TRADES = 30
Z = 1.2816  # one-sided 90%


@dataclass(frozen=True, slots=True)
class Need:
    code: str
    met: bool | None  # None: cannot be judged yet
    have: float | None = None
    need: float | None = None


def needs(
    passed: bool,
    days: int,
    results_pct: Sequence[float],
    fall_pct: float,
    expected: Mapping[str, float],
) -> list[Need]:
    """``results_pct`` are the finished PAPER trades after costs, ``expected`` the test's own figures."""
    n = len(results_pct)
    out = [
        Need("history", passed),
        Need("days", days >= MIN_DAYS, days, MIN_DAYS),
        Need("trades", n >= MIN_TRADES, n, MIN_TRADES),
    ]
    said, deepest = expected.get("average_pct"), expected.get("max_drawdown_pct")
    if n < MIN_TRADES or said is None or deepest is None:
        return [*out, Need("average", None), Need("fall", None)]
    r = np.asarray(results_pct, dtype=np.float64)
    mean = float(r.mean())
    least = max(0.0, said - Z * float(r.std(ddof=1)) / float(np.sqrt(n)))
    return [
        *out,
        Need("average", mean > 0 and mean >= least, mean, least),
        Need("fall", fall_pct <= deepest, fall_pct, deepest),
    ]


def ready(found: Sequence[Need]) -> bool:
    return all(x.met is True for x in found)
