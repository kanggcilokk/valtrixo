"""Exit plans: stop loss, take-profit ladder, break-even, trailing stop and maximum holding time, all in
percent of the entry price so they can be set as presets (for example stop 5%, TP 5% and 10%)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class TakeProfit:
    pct: float  # 0.05 = +5% from entry
    fraction: float  # share of the original quantity sold here


@dataclass(frozen=True)
class ExitPlan:
    stop_pct: float  # 0.05 = stop 5% below entry
    take_profits: tuple[TakeProfit, ...]
    trail_pct: float | None = None  # trailing distance for whatever remains after the last take-profit
    breakeven_after_tp1: bool = True  # move the stop to the entry price once TP1 fills
    max_hold_hours: float = 48.0  # exit anything left at the close after this long

    def __post_init__(self) -> None:
        if not 0 < self.stop_pct < 1:
            raise ValueError("stop_pct must be between 0 and 1 (e.g. 0.05 for 5%)")
        pcts = [tp.pct for tp in self.take_profits]
        if any(p <= 0 for p in pcts) or pcts != sorted(pcts) or len(set(pcts)) != len(pcts):
            raise ValueError("take-profit percentages must be positive and strictly ascending")
        fractions = [tp.fraction for tp in self.take_profits]
        if any(not 0 < f <= 1 for f in fractions) or sum(fractions) > 1 + 1e-9:
            raise ValueError("take-profit fractions must be in (0, 1] and add up to at most 1")
        if self.trail_pct is not None and not 0 < self.trail_pct < 1:
            raise ValueError("trail_pct must be between 0 and 1")
        if not 0 < self.max_hold_hours <= 24 * 60:
            raise ValueError("max_hold_hours must be between 0 and 1440")

    @property
    def remainder(self) -> float:
        return max(0.0, 1.0 - sum(tp.fraction for tp in self.take_profits))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["take_profits"] = [asdict(tp) for tp in self.take_profits]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExitPlan:
        return cls(
            stop_pct=float(d["stop_pct"]),
            take_profits=tuple(
                TakeProfit(float(t["pct"]), float(t["fraction"])) for t in d.get("take_profits", [])
            ),
            trail_pct=None if d.get("trail_pct") in (None, "") else float(d["trail_pct"]),
            breakeven_after_tp1=bool(d.get("breakeven_after_tp1", True)),
            max_hold_hours=float(d.get("max_hold_hours", 48)),
        )


PRESETS: dict[str, ExitPlan] = {
    # Tight: small, frequent profits; everything is closed within two days.
    "quick": ExitPlan(
        0.03, (TakeProfit(0.03, 0.5), TakeProfit(0.06, 0.3)), trail_pct=0.025, max_hold_hours=48
    ),
    # Default: 1R first target, 2R second, the rest trails.
    "standard": ExitPlan(
        0.05, (TakeProfit(0.05, 0.5), TakeProfit(0.10, 0.3)), trail_pct=0.04, max_hold_hours=48
    ),
    # Wider stop with smaller size (sizing is risk-based), room to bounce, held up to a week.
    "patient": ExitPlan(
        0.10, (TakeProfit(0.05, 0.4), TakeProfit(0.12, 0.3)), trail_pct=0.06, max_hold_hours=168
    ),
}
