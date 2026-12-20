"""Synthetic OHLCV generator for strategy and backtester tests. Test fixture only, never market data."""

from __future__ import annotations

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.bars import Bars, aggregate

T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC


def trending_15m(
    n: int = 7000,
    *,
    drift: float = 0.0004,
    wave: float = 0.02,
    noise: float = 0.004,
    seed: int = 1,
    start: int = T0,
    period: int = 64,
) -> Bars:
    """A trend with regular pullbacks (a wave of ``period`` bars), bar noise and occasional volume spikes."""
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    base = 100 * np.exp(drift * t) * (1 + wave * np.sin(2 * np.pi * t / period))
    close = base * (1 + rng.normal(0, noise, n))
    open_ = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, noise * 1.5, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, noise * 1.5, n))
    volume = rng.uniform(80, 120, n) * np.where(rng.random(n) < 0.1, 2.5, 1.0)
    open_time = start + t.astype(np.int64) * Timeframe.M15.milliseconds
    return Bars(Timeframe.M15, open_time, open_, high, low, close, volume)


def frames_from_15m(m15: Bars) -> dict[Timeframe, Bars]:
    return {
        tf: (m15 if tf is Timeframe.M15 else aggregate(m15, tf))
        for tf in (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
    }


def manual_bars(
    rows: list[tuple[float, float, float, float]], start: int = T0, tf: Timeframe = Timeframe.M15
) -> Bars:
    """Bars from (open, high, low, close) tuples, volume 100."""
    arr = np.array(rows, dtype=np.float64)
    open_time = start + np.arange(len(rows), dtype=np.int64) * tf.milliseconds
    return Bars(tf, open_time, arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], np.full(len(rows), 100.0))
