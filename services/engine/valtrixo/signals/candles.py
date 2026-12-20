"""Bullish candle patterns on closed bars. Each detector is causal: bar i is judged from bars up to i only.

Definitions (kept simple and explicit so they can be tested and backtested honestly):

* Bullish engulfing: a bearish bar followed by a bullish bar whose body covers the previous body.
* Hammer: after a short decline, a bar with a small body in the upper part of its range and a lower wick at
  least twice the body.
* Morning star: a long bearish bar, a small-bodied bar, then a bullish bar closing above the middle of the
  first bar's body.
* Inside-bar breakout: a bar inside the previous bar's range, then a close above that previous (mother) bar.

``pattern_low`` is the low of the whole pattern, the natural place for a stop just below.
"""

from __future__ import annotations

import numpy as np

from valtrixo.signals.bars import F64, Bars

ENGULFING, HAMMER, MORNING_STAR, INSIDE_BREAKOUT = 1, 2, 3, 4
PATTERN_NAMES = {
    ENGULFING: "bullish engulfing",
    HAMMER: "hammer",
    MORNING_STAR: "morning star",
    INSIDE_BREAKOUT: "inside-bar breakout",
}
PATTERN_KEYS = {
    ENGULFING: "engulfing",
    HAMMER: "hammer",
    MORNING_STAR: "morning_star",
    INSIDE_BREAKOUT: "inside_breakout",
}


def _shift(x: np.ndarray, k: int, fill: float = np.nan) -> np.ndarray:
    out = np.full(len(x), fill, dtype=np.float64)
    if k < len(x):
        out[k:] = x[: len(x) - k]
    return out


def bullish_engulfing(b: Bars) -> np.ndarray:
    o, c = b.open, b.close
    po, pc = _shift(o, 1), _shift(c, 1)
    with np.errstate(invalid="ignore"):
        out: np.ndarray = (pc < po) & (c > o) & (o <= pc) & (c >= po) & ((c - o) > (po - pc))
    return out


def hammer(b: Bars) -> np.ndarray:
    o, h, lo, c = b.open, b.high, b.low, b.close
    rng = h - lo
    body = np.abs(c - o)
    lower = np.minimum(o, c) - lo
    upper = h - np.maximum(o, c)
    declined = _shift(c, 1) < _shift(c, 4)
    with np.errstate(invalid="ignore", divide="ignore"):
        return (
            (rng > 0)
            & (lower >= 2 * np.maximum(body, rng * 0.02))
            & (upper <= 0.25 * rng)
            & (body <= 0.35 * rng)
            & declined
        )


def morning_star(b: Bars) -> np.ndarray:
    o, h, lo, c = b.open, b.high, b.low, b.close
    o2, c2, h2, l2 = _shift(o, 2), _shift(c, 2), _shift(h, 2), _shift(lo, 2)
    o1, c1 = _shift(o, 1), _shift(c, 1)
    body2 = o2 - c2
    with np.errstate(invalid="ignore"):
        long_bear = (c2 < o2) & (body2 >= 0.6 * (h2 - l2))
        small_mid = np.abs(c1 - o1) <= 0.3 * body2
        recovery = (c > o) & (c > (o2 + c2) / 2)
        out: np.ndarray = long_bear & small_mid & recovery
    return out


def inside_breakout(b: Bars) -> np.ndarray:
    h, lo, c = b.high, b.low, b.close
    h1, l1, h2, l2 = _shift(h, 1), _shift(lo, 1), _shift(h, 2), _shift(lo, 2)
    with np.errstate(invalid="ignore"):
        out: np.ndarray = (h1 <= h2) & (l1 >= l2) & (c > h2)
    return out


def detect(b: Bars) -> tuple[np.ndarray, F64]:
    """Pattern code per bar (0 = none; when several match, the one spanning more bars wins) and its low."""
    code = np.zeros(len(b), dtype=np.int64)
    low = np.full(len(b), np.nan)
    lo = b.low
    found = [
        (HAMMER, hammer(b), lo.astype(np.float64)),
        (ENGULFING, bullish_engulfing(b), np.fmin(_shift(lo, 1), lo)),
        (INSIDE_BREAKOUT, inside_breakout(b), np.fmin(_shift(lo, 1), lo)),
        (MORNING_STAR, morning_star(b), np.fmin(np.fmin(_shift(lo, 2), _shift(lo, 1)), lo)),
    ]
    for pattern, mask, plow in found:  # later entries override earlier ones on the same bar
        code[mask] = pattern
        low[mask] = plow[mask]
    return code, low
