"""What kind of market it is, from BTC's daily candles. Pure functions.

Two questions that are answered apart, once per daily close (00:00 UTC, 07:00 WIB):

- trend: ``bullish`` when the close is above its 50-day EMA and the 20-day EMA is above the 50-day one,
  ``bearish`` when both are the other way round, ``sideways`` otherwise;
- volatility: the standard deviation of the last 14 daily returns against its own median over 180 days,
  ``high`` from 1.3 times and ``low`` up to 0.75 times that median. From twice the median the day is marked
  ``unstable``.

The regime is recorded with every opportunity. No strategy, filter or live signal reads it; the signal
categories (``valtrixo.categories``) do.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from valtrixo.core.timeframes import DAY_MS
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars

VERSION = "1"
WINDOW = 400  # days a verdict looks at, always the same number, so that it can be repeated exactly
VOL_DAYS, MEDIAN_DAYS = 14, 180
MIN_DAYS = VOL_DAYS + MEDIAN_DAYS + 1
HIGH, LOW, UNSTABLE = 1.3, 0.75, 2.0


@dataclass(frozen=True, slots=True)
class Regime:
    closes_ms: int
    close: float
    ema20: float
    ema50: float
    sma200: float | None
    volatility_14d: float
    volatility_ratio: float
    trend: str
    volatility: str
    unstable: bool


def classify(btc_d1: Bars) -> Regime | None:
    """The regime after the newest candle of ``btc_d1``. None with too few days, or a gap among those used."""
    b = btc_d1
    if len(b) < MIN_DAYS:
        return None
    days = b.open_time[-WINDOW:]
    if int(days[-1] - days[0]) != (len(days) - 1) * DAY_MS:
        return None
    close = b.close[-WINDOW:]
    ema20, ema50 = float(ind.ema(close, 20)[-1]), float(ind.ema(close, 50)[-1])
    sma200 = float(ind.sma(close, 200)[-1]) if len(close) >= 200 else None
    moves = np.diff(np.log(close))
    each = np.array([moves[i - VOL_DAYS : i].std() for i in range(VOL_DAYS, len(moves) + 1)])
    now, usual = float(each[-1]), float(np.median(each[-MEDIAN_DAYS:]))
    ratio = now / usual if usual > 0 else 1.0
    last = float(close[-1])
    if last > ema50 and ema20 > ema50:
        trend = "bullish"
    elif last < ema50 and ema20 < ema50:
        trend = "bearish"
    else:
        trend = "sideways"
    volatility = "high" if ratio >= HIGH else "low" if ratio <= LOW else "normal"
    return Regime(
        int(b.open_time[-1]) + DAY_MS,
        last,
        ema20,
        ema50,
        sma200,
        now,
        ratio,
        trend,
        volatility,
        ratio >= UNSTABLE,
    )


def days_since(btc_d1: Bars, after_ms: int) -> list[Regime]:
    """The regime of every day that ended after ``after_ms``, each from the days up to its own close only."""
    ends = btc_d1.open_time + DAY_MS
    found = (classify(btc_d1.until(int(e) - 1)) for e in ends[ends > after_ms].tolist())
    return [r for r in found if r is not None]
