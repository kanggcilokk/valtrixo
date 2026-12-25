"""Support levels and ranges from daily candles. Pure functions; a value is known when its day has ended."""

from __future__ import annotations

import numpy as np

from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import F64

NAN = float("nan")
RANGE_DAYS = 20
LEVEL_DAYS, SWING_DAYS, APART_DAYS = 90, 3, 5
MEMORY_DAYS = 180


def tested_support(low: F64, close: F64, atr: F64) -> F64:
    """Per day the nearest support at or below the close: a price that two or more swing lows of the last 90
    days share within half an ATR, at least five days apart, and below which no day has clearly closed since.
    A swing low is lower than the three days on either side, so it is known three days later."""
    n, k = len(low), SWING_DAYS
    out = np.full(n, NAN)
    swings = [
        i for i in range(k, n - k) if low[i] < low[i - k : i].min() and low[i] < low[i + 1 : i + 1 + k].min()
    ]
    for t in range(n):
        band = 0.5 * float(atr[t])
        if not band > 0:
            continue
        known = [i for i in swings if t - LEVEL_DAYS < i <= t - k]
        for j in known:
            same = [i for i in known if abs(low[i] - low[j]) <= band]
            if same[-1] - same[0] < APART_DAYS:
                continue
            level = float(np.mean(low[same]))
            if level > close[t] or close[same[0] : t + 1].min() < level - band:
                continue
            if not out[t] >= level:
                out[t] = level
    return out


def lost_support(low: F64, close: F64, atr: F64) -> F64:
    """Per day a support that a day has closed below by a quarter of an ATR, for the ten days from then on, or
    until a day closes above it again by half an ATR."""
    support = tested_support(low, close, atr)
    out = np.full(len(close), NAN)
    level, left = NAN, 0
    for t in range(1, len(close)):
        if close[t] < support[t - 1] - 0.25 * atr[t]:
            level, left = float(support[t - 1]), 10
        elif left and close[t] > level + 0.5 * atr[t]:
            left = 0
        if left:
            out[t] = level
            left -= 1
    return out


def flat_range(high: F64, low: F64, close: F64, atr: F64, straight: float) -> tuple[F64, F64]:
    """(floor, top) of the last 20 days, on days after which a coin went nowhere: the way from the first to
    the last close is at most ``straight`` of all the way it went, and the range is 3 to 10 ATR high."""
    n = RANGE_DAYS
    floor, top = ind.lowest(low, n), ind.highest(high, n)
    away = np.full(len(close), NAN)
    away[n:] = np.abs(close[n:] - close[:-n])
    with np.errstate(invalid="ignore", divide="ignore"):
        path = ind.sma(np.nan_to_num(np.abs(np.diff(close, prepend=NAN))), n) * n
        height = (top - floor) / atr
        flat = (away / path <= straight) & (height >= 3) & (height <= 10)
    return np.where(flat, floor, NAN), np.where(flat, top, NAN)


def narrow_range(high: F64, low: F64, close: F64, narrowest: float) -> F64:
    """The top of the last 20 days, on days after which that range is among the ``narrowest`` percent of the
    last 180 days, as a share of the price."""
    top = ind.highest(high, RANGE_DAYS)
    width = (top - ind.lowest(low, RANGE_DAYS)) / close
    narrow = np.zeros(len(close), dtype=bool)
    if len(close) >= MEMORY_DAYS:
        past = np.lib.stride_tricks.sliding_window_view(width, MEMORY_DAYS)
        with np.errstate(invalid="ignore"):
            share = (past <= past[:, -1:]).mean(axis=1) * 100
        narrow[MEMORY_DAYS - 1 :] = (share <= narrowest) & np.isfinite(past).all(axis=1)
    return np.where(narrow, top, NAN)
