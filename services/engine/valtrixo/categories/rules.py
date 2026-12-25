"""Which category a setup belongs to. Pure functions.

A category comes from evidence, never from a score. The evidence is the weekly regime test
(``decision.permits``): how the strategy did in the trend and in the volatility that the market has now, two
cells. Written down on 25 December 2026, before any setup was judged by it:

- **OPPORTUNITY**: in at least one of the two cells the strategy earned (``candidate`` or ``passed``: enough
  trades, still a profit at double cost, in both halves of the test, better than random entries), and in the
  other one its average trade did not lose. While volatility is high that cell itself has to be one it earned
  in. It is not proven: the message says so.
- **HIGH CONVICTION**: both cells ``passed`` every condition of the test, and the PAPER mode that took the
  setup meets every condition for real money (``decision.ready``).
- anything else is **rejected**: written down with its reasons, never sent.

A detector (``signals.strategies.DETECTORS``) was chosen from forty variants, so good recent years say less
for it: one of its cells only counts as earned when it earned in 2020 to 2023 too.

On top of that a setup of either category has to be liquid, sized and within the Risk Engine's limits
(``categories.service``). No number here is a chance of winning.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, Protocol

from valtrixo.decision import modes as mo
from valtrixo.decision import rules as dr
from valtrixo.decision.permits import CELLS
from valtrixo.signals.strategies import DETECTORS

VERSION = "2"  # of these rules; a change gets a new one. 2: detectors, nothing changed for the others
MAX_AGE = timedelta(days=15)  # of the regime test: it runs every week, so twice missed is too old
HIGH, OPPORTUNITY, REJECTED = "high", "opportunity", "rejected"
Category = Literal["high", "opportunity", "rejected"]
EARNED = ("candidate", "passed")
CHECKS = ("enough", "double_cost", "both_halves", "better_than_random", "older_years", "not_luck")
RANK = {REJECTED: 0, OPPORTUNITY: 1, HIGH: 2}
# refusals of a PAPER mode that say its rule does not apply here. Others (its account is full, it has not
# passed its own test) say nothing about the setup
NOT_ITS_RULE = frozenset({"market_filter", "not_liquid", "late_trend", "held_back", "off"})


class CellRow(Protocol):
    """What is used of a row of ``strategy_permits``."""

    kind: str
    regime: str
    verdict: str
    trades: int
    mean_r: float | None
    low_r: float | None
    win_rate: float | None
    checks: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Seen:
    """How a strategy did in one kind of market."""

    kind: str
    regime: str
    verdict: str
    trades: int
    mean_r: float | None
    low_r: float | None
    win_rate: float | None
    missed: tuple[str, ...]  # conditions that are not met, or cannot be told
    earned: bool  # whether it speaks for the strategy

    @classmethod
    def of(cls, r: CellRow, detector: bool = False) -> Seen:
        missed = tuple(k for k in CHECKS if k in r.checks and not r.checks[k])  # JSONB keeps no order
        earned = r.verdict in EARNED and not (detector and "older_years" in missed)
        return cls(r.kind, r.regime, r.verdict, r.trades, r.mean_r, r.low_r, r.win_rate, missed, earned)

    def to_dict(self) -> dict[str, Any]:
        return {n: getattr(self, n) for n in self.__slots__} | {"missed": list(self.missed)}


@dataclass(frozen=True, slots=True)
class Proof:
    """What the regime test says of one strategy, or of the PAPER mode that uses it, in the market of now."""

    key: str  # in ``strategy_permits``: a strategy, or mode:<key>
    category: Category
    why: str  # not_tested, volatile, not_proven or loses; empty when it is not rejected
    cells: tuple[Seen, ...] = ()

    @property
    def lead(self) -> Seen | None:
        """The cell that speaks for it most."""
        good = [c for c in self.cells if c.earned]
        return max(good, key=lambda c: (c.verdict == "passed", c.low_r or 0.0)) if good else None

    @property
    def rank(self) -> tuple[int, float]:
        lead = self.lead
        return RANK[self.category], (lead.low_r or 0.0) if lead is not None else 0.0

    @property
    def missed(self) -> tuple[str, ...]:
        """Conditions of the test that the cell that speaks for it has not met."""
        return self.lead.missed if self.lead is not None else ()

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "why": self.why, "cells": [c.to_dict() for c in self.cells]}


Cells = Mapping[tuple[str, str], CellRow]  # of one strategy, by kind and regime


def prove(key: str, cells: Cells, trend: str | None, volatility: str | None) -> Proof:
    """The category that the evidence alone allows. ``cells`` are the newest ones of the strategy."""
    assert trend is None or ("trend", trend) in CELLS
    rows = [cells.get(("trend", trend or "")), cells.get(("volatility", volatility or ""))]
    if any(r is None for r in rows):
        return Proof(key, "rejected", "not_tested")
    a, b = (Seen.of(r, key in DETECTORS) for r in rows if r is not None)
    both = (a, b)
    if a.verdict == b.verdict == "passed":
        return Proof(key, "high", "", both)
    if volatility == "high" and not b.earned:
        return Proof(key, "rejected", "volatile", both)
    if not (a.earned or b.earned):
        return Proof(key, "rejected", "not_proven", both)
    if any(c.mean_r is None or c.mean_r <= 0 for c in both):
        return Proof(key, "rejected", "loses", both)
    return Proof(key, "opportunity", "", both)


def keys_of(market: str, strategy: str, modes: Iterable[str]) -> list[str]:
    """Under which names the regime test knows a setup: its strategy, and the PAPER modes whose own rule it
    meets."""
    by_key = {m.key: m for m in mo.MODES}
    own = [strategy] if strategy in (*dr.sources(market), *dr.detectors(market)) else []
    return [*own, *(mo.row_key(by_key[k]) for k in modes)]


def modes_met(refs: Sequence[Mapping[str, Any]], reasons: Sequence[Mapping[str, Any]]) -> list[str]:
    """The PAPER modes whose rule a recorded setup meets: they took it, or refused it for a reason that lies
    with them and not with the setup. The trials without the market filter are left out."""
    took = [r["mode"] for r in refs if r.get("kind") == "mode_trade"]
    against: dict[str, set[str]] = {}
    for r in reasons:
        if r.get("by") == "paper" and r.get("mode"):
            against.setdefault(r["mode"], set()).add(r["code"])
    met = [*took, *(k for k, codes in against.items() if not codes & NOT_ITS_RULE)]
    return [k for k in dict.fromkeys(met) if k not in mo.TRIALS]


def best(proofs: Sequence[Proof]) -> Proof | None:
    return max(proofs, key=lambda p: p.rank) if proofs else None
