"""In which kind of market each strategy has earned its keep. Pure functions.

Every trade of a strategy in the history test is put with the regime of its day (``opportunity.regime``, the
same function that labels the days live). Trend and volatility are two questions, so a strategy has six cells:
bullish, bearish, sideways, and high, normal, low volatility. Each cell is judged by conditions that were
written down on 25 December 2026, before the first run:

- ``enough``: 60 trades in 12 weeks, spread over 3 separate periods of that regime. Trades of one period move
  together and count for little more than one.
- ``double_cost``: the average trade still earns something when fees, spread and slippage are twice as high.
- ``both_halves``: it earned in the first and in the second half of the days with that regime.
- ``better_than_random``: the lower 95% bound of its average is above the average of random entries in the
  same coins, with the same exits, in the same regime. A week counts as one observation.
- ``older_years``: the same cell earned at double cost in July 2020 to November 2023, with 30 trades or more.
- ``not_luck``: the lower bound is above zero even when it is as strict as so many cells ask for. Of 100 cells
  without any edge five would otherwise look good.

``passed``: all of them. ``candidate``: the first four; it earned, but it is not proven. ``failed``: one of
the first four does not hold. ``few``: not enough trades to say anything. A condition that cannot be told
(the long-term mode and the BTC and ETH mode have no random entries to compare with) stands in the way of
``passed`` only.

No strategy, filter, live signal or PAPER trade depends on these verdicts. The signal categories
(``valtrixo.categories``), when they are switched on, do.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any, Literal

import numpy as np

from valtrixo.core.timeframes import DAY_MS
from valtrixo.decision import records as rec
from valtrixo.opportunity.regime import Regime

VERSION = "1"  # of the cells and conditions; a change gets a new one
CELLS: tuple[tuple[str, str], ...] = (
    ("trend", "bullish"),
    ("trend", "bearish"),
    ("trend", "sideways"),
    ("volatility", "high"),
    ("volatility", "normal"),
    ("volatility", "low"),
)
MIN_TRADES, MIN_WEEKS, MIN_PERIODS = 60, 12, 3
MIN_HALF = 10  # trades in each half
MIN_RANDOM = 100  # random trades in a cell before their average is worth comparing with
MIN_OLDER = 30
CHANCE = 0.05  # that a run without any edge gives even one ``not_luck``
FIRST_FOUR = ("enough", "double_cost", "both_halves", "better_than_random")
Verdict = Literal["passed", "candidate", "failed", "few"]


@dataclass(frozen=True, slots=True)
class Result:
    """One trade of the history test. ``r`` is what it made in multiples of its risk, after costs; ``dear``
    the same with costs twice as high."""

    signal_ms: int
    r: float
    dear: float


class Days:
    """The regime of every day of a market, by the time the day ended."""

    def __init__(self, regimes: Sequence[Regime]) -> None:
        self.ends = np.array([r.closes_ms for r in regimes], dtype=np.int64)
        self.label = {
            "trend": np.array([r.trend for r in regimes], dtype=object),
            "volatility": np.array([r.volatility for r in regimes], dtype=object),
        }
        # days in a row with the same label, without a gap, are one period
        gap = np.diff(self.ends, prepend=self.ends[:1]) > DAY_MS
        self.period = {
            kind: np.cumsum(gap | (labels != np.concatenate([labels[:1], labels[:-1]])))
            for kind, labels in self.label.items()
        }

    def index(self, ms: np.ndarray) -> np.ndarray:
        """The newest day that had ended at each moment; -1 when that is unknown or more than a day old."""
        i = np.searchsorted(self.ends, ms, side="right") - 1
        old = ms - self.ends[np.maximum(i, 0)] >= DAY_MS if len(self.ends) else np.ones(len(ms), dtype=bool)
        return np.where((i < 0) | old, -1, i)

    def middle(self, kind: str, regime: str, start: int, end: int) -> int:
        """The moment that has as many days of this regime before it as after it, within [start, end)."""
        at = self.ends[(self.label[kind] == regime) & (self.ends >= start) & (self.ends < end)]
        return int(np.median(at)) if len(at) else start


@dataclass(frozen=True, slots=True)
class Cell:
    kind: str
    regime: str
    stats: rec.Stats
    periods: int
    dear_r: float | None
    halves: tuple[float | None, float | None]
    random_r: float | None
    random_trades: int
    days: int  # with this regime in the test

    @property
    def error(self) -> float | None:
        """Of the average, with a week as one observation."""
        s = self.stats
        return (s.mean_r - s.low_r) / rec.Z95 if s.mean_r is not None and s.low_r is not None else None


def _mean(x: np.ndarray, least: int = 1) -> float | None:
    return float(x.mean()) if len(x) >= least else None


def cells(trades: Sequence[Result], random: Sequence[Result], days: Days, start: int, end: int) -> list[Cell]:
    """The six cells of one strategy over [start, end). ``random``: trades at random moments, if there are."""
    inside = [t for t in trades if start <= t.signal_ms < end]
    ms = np.array([t.signal_ms for t in inside], dtype=np.int64)
    r, dear = np.array([t.r for t in inside]), np.array([t.dear for t in inside])
    at = days.index(ms)
    other = [t for t in random if start <= t.signal_ms < end]
    other_at = days.index(np.array([t.signal_ms for t in other], dtype=np.int64))
    other_r = np.array([t.r for t in other])
    tested = (days.ends >= start) & (days.ends < end)
    out = []
    for kind, regime in CELLS:
        labels = days.label[kind]
        mine = (at >= 0) & (labels[at] == regime) if len(ms) else np.zeros(0, dtype=bool)
        theirs = (other_at >= 0) & (labels[other_at] == regime) if len(other) else np.zeros(0, dtype=bool)
        first = ms < days.middle(kind, regime, start, end)
        rows = list(zip(ms[mine].tolist(), r[mine].tolist(), strict=True))
        out.append(
            Cell(
                kind,
                regime,
                rec.measure(rows),
                len(np.unique(days.period[kind][at[mine]])),
                _mean(dear[mine]),
                (_mean(r[mine & first], MIN_HALF), _mean(r[mine & ~first], MIN_HALF)),
                _mean(other_r[theirs], MIN_RANDOM),
                int(theirs.sum()),
                int((tested & (labels == regime)).sum()),
            )
        )
    return out


def strictness(strategies: int) -> float:
    """How many standard errors ``not_luck`` asks for, when this many strategies have six cells each."""
    return NormalDist().inv_cdf(1 - CHANCE / max(1, strategies * len(CELLS)))


def judge(c: Cell, older: Cell | None, z: float) -> tuple[Verdict, dict[str, bool | None]]:
    """The verdict and every condition: met, not met, or None when it cannot be told."""
    s, error = c.stats, c.error
    enough = s.trades >= MIN_TRADES and s.weeks >= MIN_WEEKS and c.periods >= MIN_PERIODS
    checks: dict[str, bool | None] = {
        "enough": enough,
        "double_cost": c.dear_r is not None and c.dear_r > 0,
        "both_halves": all(h is not None and h > 0 for h in c.halves),
        "better_than_random": None if c.random_r is None or s.low_r is None else s.low_r > c.random_r,
        "older_years": None
        if older is None or older.dear_r is None or older.stats.trades < MIN_OLDER
        else older.dear_r > 0,
        "not_luck": s.mean_r is not None and error is not None and s.mean_r - z * error > 0,
    }
    if not enough:
        return "few", checks
    if any(checks[k] is False for k in FIRST_FOUR):
        return "failed", checks
    return ("passed" if all(checks.values()) else "candidate"), checks


def row(
    market: str,
    key: str,
    side: str,
    period: str,
    c: Cell,
    older: Cell | None,
    z: float,
    span: tuple[int, int],
) -> dict[str, Any]:
    """A cell as it is stored."""
    verdict, checks = judge(c, older, z)
    return {
        "version": VERSION,
        "period": period,
        "market": market,
        "strategy_key": key,
        "side": side,
        "kind": c.kind,
        "regime": c.regime,
        "verdict": verdict,
        **c.stats.to_dict(),
        "random_r": c.random_r,
        "checks": checks,
        "details": {
            "periods": c.periods,
            "days": c.days,
            "double_cost_r": c.dear_r,
            "halves_r": list(c.halves),
            "random_trades": c.random_trades,
            "strict_low_r": None
            if c.stats.mean_r is None or c.error is None
            else c.stats.mean_r - z * c.error,
            "z": z,
            "older": None
            if older is None
            else {"trades": older.stats.trades, "mean_r": older.stats.mean_r, "double_cost_r": older.dear_r},
        },
        "from_ms": span[0],
        "to_ms": span[1],
    }


def from_modes(trades: Iterable[Any], cost: float) -> list[Result]:
    """Trades of a mode (``modes.ModeTrade``) in multiples of their risk. ``cost`` is what fees, spread and
    slippage of both fills take, as a share of the position."""
    return [
        Result(t.signal_ms, t.result / t.stop_distance, (t.result - cost) / t.stop_distance)
        for t in trades
        if t.filled and t.closed
    ]
