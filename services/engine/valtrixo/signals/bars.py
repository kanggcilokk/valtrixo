"""Columnar OHLCV bars and multi-timeframe alignment without look-ahead."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from valtrixo.core.models import Candle
from valtrixo.core.timeframes import FIRST_MONDAY_MS, WEEK_MS, Timeframe

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]


@dataclass(frozen=True)
class Bars:
    timeframe: Timeframe
    open_time: I64  # UTC ms, ascending, unique
    open: F64
    high: F64
    low: F64
    close: F64
    volume: F64

    def __len__(self) -> int:
        return len(self.open_time)

    @property
    def close_time(self) -> I64:
        return self.open_time + (self.timeframe.milliseconds - 1)

    @classmethod
    def from_candles(cls, timeframe: Timeframe, candles: Sequence[Candle]) -> Bars:
        rows = sorted(
            (c for c in candles if c.timeframe is timeframe and c.is_closed), key=lambda c: c.open_time
        )
        return cls(
            timeframe,
            np.array([c.open_time for c in rows], dtype=np.int64),
            np.array([float(c.open) for c in rows]),
            np.array([float(c.high) for c in rows]),
            np.array([float(c.low) for c in rows]),
            np.array([float(c.close) for c in rows]),
            np.array([float(c.volume) for c in rows]),
        )

    def until(self, close_time_ms: int) -> Bars:
        """Bars that had closed at ``close_time_ms``."""
        n = int(np.searchsorted(self.close_time, close_time_ms, side="right"))
        return Bars(
            self.timeframe,
            self.open_time[:n],
            self.open[:n],
            self.high[:n],
            self.low[:n],
            self.close[:n],
            self.volume[:n],
        )


def _bucket_starts(open_time: I64, tf: Timeframe) -> I64:
    if tf is Timeframe.W1:
        return ((open_time - FIRST_MONDAY_MS) // WEEK_MS) * WEEK_MS + FIRST_MONDAY_MS
    ms = tf.milliseconds
    return (open_time // ms) * ms


def aggregate(bars: Bars, tf: Timeframe) -> Bars:
    """Build ``tf`` bars from smaller bars. Only complete buckets are kept, so a gap in the source never
    produces a higher-timeframe candle with missing minutes."""
    if tf.milliseconds % bars.timeframe.milliseconds:
        raise ValueError(f"{tf.value} is not a multiple of {bars.timeframe.value}")
    if len(bars) == 0:
        empty = np.array([], dtype=np.float64)
        return Bars(tf, np.array([], dtype=np.int64), empty, empty, empty, empty, empty)
    buckets = _bucket_starts(bars.open_time, tf)
    starts, first_idx, counts = np.unique(buckets, return_index=True, return_counts=True)
    last_idx = first_idx + counts - 1
    complete = counts == tf.milliseconds // bars.timeframe.milliseconds
    out = Bars(
        tf,
        starts,
        bars.open[first_idx],
        np.maximum.reduceat(bars.high, first_idx),
        np.minimum.reduceat(bars.low, first_idx),
        bars.close[last_idx],
        np.add.reduceat(bars.volume, first_idx),
    )
    return Bars(
        tf,
        out.open_time[complete],
        out.open[complete],
        out.high[complete],
        out.low[complete],
        out.close[complete],
        out.volume[complete],
    )


def align(higher: Bars, lower_close_time: I64) -> I64:
    """For each lower-timeframe close time, the index of the newest higher bar closed by then (-1 if none)."""
    return np.searchsorted(higher.close_time, lower_close_time, side="right").astype(np.int64) - 1


def take(values: F64, index: I64) -> F64:
    """values[index] with NaN where index is -1."""
    out = np.full(len(index), np.nan)
    ok = index >= 0
    out[ok] = values[index[ok]]
    return out
