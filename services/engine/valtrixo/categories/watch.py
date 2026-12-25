"""Setups that lack one thing, and that is a price. Pure functions.

A setup is on the watchlist when every condition of its strategy holds but one, that one is the price passing
a level, and the price is at most ``NEAR_ATR`` ATR away from it. Setups that lack something else (a volume, an
RSI that has to turn) are left out: nobody can watch for that, and it says nothing about the next hours.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import HourlyBreakout, _Hourly, any_strategy, context_features

NEAR_ATR = 1.5
Frames = Mapping[Timeframe, Bars]


@dataclass(frozen=True, slots=True)
class Near:
    """What is missing, and where the price has to go for it."""

    condition: str
    level: float
    price: float
    atr: float

    @property
    def distance_atr(self) -> float:
        return abs(self.level - self.price) / self.atr

    @property
    def away_pct(self) -> float:
        return abs(self.level / self.price - 1) * 100


def _extreme(b: Bars, n: int, side: int) -> float:
    """The highest high (long) or lowest low (short) of the last ``n`` closed candles: the next one has to
    pass it."""
    return float(b.high[-n:].max() if side > 0 else b.low[-n:].min())


def near(strategy: str, frames: Frames, btc: Frames | None) -> Near | None:
    """How ``strategy`` stands at the newest close of ``frames``; None when it is complete, or too far."""
    s = any_strategy(strategy)
    tf, side = s.spec.entry_timeframe, s.spec.sign
    b, d1 = frames[tf], frames[Timeframe.D1]
    if len(b) < 60 or len(d1) < 60:
        return None
    if isinstance(s, _Hourly):
        got = s.evaluate(frames, btc)
        conditions, features = got.conditions, got.features
    else:
        features = context_features(frames, btc, tf)
        s.extra_features(b, features)
        conditions = s.rules(features)
    price, atr = float(frames[Timeframe.M15].close[-1]), float(features["atr"][-1])
    lacks = [k for k, v in conditions.items() if k != "just_now" and not bool(v[-1])]
    if len(lacks) != 1 or not atr > 0 or not price > 0:
        return None
    what, level, up = lacks[0], math.nan, side > 0  # up: whether the price has to rise to it
    if what in ("breakout", "breakdown"):
        n = int(s.spec.params["breakout_bars"])
        level = _extreme(d1 if isinstance(s, HourlyBreakout) else b, n, side)
    elif what == "bounces":  # a coin that fell has to win some of it back first
        level, up = float(d1.close[-7]) * (1 + s.spec.params["bounce"]), True
        if level / float(d1.close[-30]) - 1 >= -s.spec.params["fell"]:
            return None  # at that price it would no longer have fallen enough
    elif what in ("above_upper_band", "below_lower_band"):
        level = float(features["bb_upper" if side < 0 else "bb_lower"][-1])
        up = side < 0
    if not np.isfinite(level) or level <= 0 or (level > price) != up:
        return None
    found = Near(what, level, price, atr)
    return found if found.distance_atr <= NEAR_ATR else None
