"""Exit plans: where the stop goes, a take-profit ladder, break-even, trailing stop and maximum holding time.

The stop can be a percentage away from the entry (``pct``), a multiple of the ATR at the signal (``atr``), or
just beyond the setup itself (``structure``: below its low for a long, above its high for a short). Targets
are percentages in the trade's favour or multiples of the risk (R = distance from entry to stop) when
``targets_in_r`` is set. Longs (side +1) have the stop below and targets above; shorts (side -1) the reverse.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Literal

StopMode = Literal["pct", "atr", "structure"]
STOP_MODES: tuple[str, ...] = ("pct", "atr", "structure")
MIN_STOP_DISTANCE = 0.003  # a stop closer than 0.3% is inside normal noise
MAX_STOP_DISTANCE = 0.25
MAX_HOLD_HOURS = 24 * 365  # long-term spot plans may hold up to a year
STRUCTURE_BUFFER = 0.001  # stop goes 0.1% below the setup's low


@dataclass(frozen=True)
class TakeProfit:
    pct: float  # 0.05 = +5% from entry, or the R multiple (1.5 = 1.5R) when the plan's targets are in R
    fraction: float  # share of the original quantity sold here


@dataclass(frozen=True)
class ExitPlan:
    stop_pct: float  # 0.05 = stop 5% below entry (used when stop_mode is "pct")
    take_profits: tuple[TakeProfit, ...]
    trail_pct: float | None = None  # trailing distance for whatever remains after the last take-profit
    breakeven_after_tp1: bool = True  # move the stop to the entry price once TP1 fills
    max_hold_hours: float = 48.0  # exit anything left at the close after this long
    stop_mode: StopMode = "pct"
    atr_mult: float = 2.0  # stop = entry - atr_mult x ATR (stop_mode "atr")
    targets_in_r: bool = False
    # trailing distance as a multiple of the ATR at the signal (a chandelier stop); instead of trail_pct
    trail_atr_mult: float | None = None

    def __post_init__(self) -> None:
        if self.stop_mode not in STOP_MODES:
            raise ValueError(f"stop_mode must be one of {', '.join(STOP_MODES)}")
        if not 0 < self.stop_pct < 1:
            raise ValueError("stop_pct must be between 0 and 1 (e.g. 0.05 for 5%)")
        if not 0.2 <= self.atr_mult <= 10:
            raise ValueError("atr_mult must be between 0.2 and 10")
        pcts = [tp.pct for tp in self.take_profits]
        if any(p <= 0 for p in pcts) or pcts != sorted(pcts) or len(set(pcts)) != len(pcts):
            raise ValueError("take-profit levels must be positive and strictly ascending")
        if self.targets_in_r and any(p > 20 for p in pcts):
            raise ValueError("take-profits in R must be at most 20R")
        fractions = [tp.fraction for tp in self.take_profits]
        if any(not 0 < f <= 1 for f in fractions) or sum(fractions) > 1 + 1e-9:
            raise ValueError("take-profit fractions must be in (0, 1] and add up to at most 1")
        if self.trail_pct is not None and not 0 < self.trail_pct < 1:
            raise ValueError("trail_pct must be between 0 and 1")
        if self.trail_atr_mult is not None:
            if not 0.5 <= self.trail_atr_mult <= 20:
                raise ValueError("trail_atr_mult must be between 0.5 and 20")
            if self.trail_pct is not None:
                raise ValueError("use either trail_pct or trail_atr_mult, not both")
        if not 0 < self.max_hold_hours <= MAX_HOLD_HOURS:
            raise ValueError(f"max_hold_hours must be between 0 and {MAX_HOLD_HOURS}")

    @property
    def trails(self) -> bool:
        return self.trail_pct is not None or self.trail_atr_mult is not None

    @property
    def remainder(self) -> float:
        return max(0.0, 1.0 - sum(tp.fraction for tp in self.take_profits))

    def levels(
        self, entry: float, *, atr: float | None = None, structure_stop: float | None = None, side: int = 1
    ) -> tuple[float, list[float]] | None:
        """Stop and target prices for a fill at ``entry``; None when the stop cannot be placed sensibly.
        ``structure_stop`` is the setup's low for a long and its high for a short."""
        if self.stop_mode == "pct":
            stop = entry * (1 - side * self.stop_pct)
        elif self.stop_mode == "atr":
            if atr is None or not math.isfinite(atr) or atr <= 0:
                return None
            stop = entry - side * self.atr_mult * atr
        else:
            if structure_stop is None or not math.isfinite(structure_stop) or structure_stop <= 0:
                return None
            stop = structure_stop * (1 - side * STRUCTURE_BUFFER)
        distance = side * (entry - stop) / entry
        # A percentage stop is the user's explicit choice; ATR and structure stops are checked for sanity.
        if self.stop_mode != "pct" and not MIN_STOP_DISTANCE <= distance <= MAX_STOP_DISTANCE:
            return None
        if distance <= 0:
            return None
        risk = abs(entry - stop)
        targets = [
            entry + side * tp.pct * risk if self.targets_in_r else entry * (1 + side * tp.pct)
            for tp in self.take_profits
        ]
        if side < 0 and any(t <= 0 for t in targets):
            return None  # a short target cannot be at or below zero
        return stop, targets

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["take_profits"] = [asdict(tp) for tp in self.take_profits]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExitPlan:
        return cls(
            stop_pct=float(d.get("stop_pct", 0.05)),
            take_profits=tuple(
                TakeProfit(float(t["pct"]), float(t["fraction"])) for t in d.get("take_profits", [])
            ),
            trail_pct=None if d.get("trail_pct") in (None, "") else float(d["trail_pct"]),
            breakeven_after_tp1=bool(d.get("breakeven_after_tp1", True)),
            max_hold_hours=float(d.get("max_hold_hours", 48)),
            stop_mode=str(d.get("stop_mode", "pct")),  # type: ignore[arg-type]
            atr_mult=float(d.get("atr_mult", 2.0)),
            targets_in_r=bool(d.get("targets_in_r", False)),
            trail_atr_mult=None if d.get("trail_atr_mult") in (None, "") else float(d["trail_atr_mult"]),
        )

    def label(self) -> str:
        def pc(x: float) -> str:
            return f"{x * 100:g}%"

        stop = {
            "pct": f"stop -{pc(self.stop_pct)}",
            "atr": f"stop {self.atr_mult:g}x ATR",
            "structure": "stop di bawah low setup",
        }[self.stop_mode]
        tps = ", ".join(
            (f"+{tp.pct:g}R" if self.targets_in_r else f"+{pc(tp.pct)}") + f" tutup {pc(tp.fraction)}"
            for tp in self.take_profits
        )
        trail = (
            f"trail {pc(self.trail_pct)}"
            if self.trail_pct
            else f"trail {self.trail_atr_mult:g}x ATR"
            if self.trail_atr_mult
            else ""
        )
        h = self.max_hold_hours
        hold = f"maks {h / 24:g} hari" if h >= 72 and h % 24 == 0 else f"maks {h:g} jam"
        return ", ".join(x for x in (stop, tps, trail, hold) if x)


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
    # Stop follows each coin's volatility: 2 ATR, targets at 1R and 2R.
    "atr": ExitPlan(
        0.05,
        (TakeProfit(1.0, 0.5), TakeProfit(2.0, 0.3)),
        trail_pct=0.04,
        max_hold_hours=48,
        stop_mode="atr",
        atr_mult=2.0,
        targets_in_r=True,
    ),
    # Stop just below the setup's own low (candle patterns, swing lows), targets at 1.5R and 3R.
    "structure": ExitPlan(
        0.05,
        (TakeProfit(1.5, 0.5), TakeProfit(3.0, 0.3)),
        trail_pct=0.04,
        max_hold_hours=48,
        stop_mode="structure",
        targets_in_r=True,
    ),
    # Mean reversion: quick exit near the mean, short holding time.
    "reversion": ExitPlan(
        0.05,
        (TakeProfit(1.0, 0.6), TakeProfit(2.0, 0.4)),
        max_hold_hours=24,
        stop_mode="atr",
        atr_mult=2.0,
        targets_in_r=True,
        breakeven_after_tp1=False,
    ),
    # Long-term spot: daily ATR stop, no target, a wide 4 x ATR trail, held up to six months.
    "long_term": ExitPlan(
        0.15,
        (),
        max_hold_hours=4320,
        stop_mode="atr",
        atr_mult=2.5,
        trail_atr_mult=4.0,
        breakeven_after_tp1=False,
    ),
    # Trend following: no fixed target; the stop trails 3 x ATR behind the best price, so winners can run.
    "trend": ExitPlan(
        0.05,
        (),
        max_hold_hours=336,
        stop_mode="atr",
        atr_mult=2.0,
        trail_atr_mult=3.0,
        breakeven_after_tp1=False,
    ),
}
