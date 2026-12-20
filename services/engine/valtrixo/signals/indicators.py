"""Technical indicators on float64 NumPy arrays.

Every function is causal: the value at index t uses only inputs at indices <= t (tested). Values that are
not yet defined (warm-up) are NaN, never extrapolated. Smoothing follows the common reference definitions:

* EMA: seeded with the SMA of the first n values, alpha = 2 / (n + 1)
* RSI, ATR: Wilder smoothing (alpha = 1 / n), seeded with simple means
* MACD: EMA(fast) - EMA(slow); signal = EMA of the MACD line; histogram = MACD - signal
* Bollinger: SMA +/- k x population standard deviation
* Swing lows/highs: fractal pivots with k bars each side, reported only k bars later (when confirmed)
"""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

Array = NDArray[np.float64]


def _nan(n: int) -> Array:
    return np.full(n, np.nan, dtype=np.float64)


def sma(x: Array, n: int) -> Array:
    out = _nan(len(x))
    if n <= 0 or len(x) < n:
        return out
    c = np.cumsum(np.insert(x.astype(np.float64), 0, 0.0))
    out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def ema(x: Array, n: int) -> Array:
    """EMA of ``x``; leading NaNs in ``x`` are skipped (the EMA starts after the first valid value)."""
    out = _nan(len(x))
    valid = np.flatnonzero(~np.isnan(x))
    if n <= 0 or len(valid) < n:
        return out
    start = int(valid[0])
    alpha = 2.0 / (n + 1)
    seed = start + n - 1
    out[seed] = float(np.mean(x[start : seed + 1]))
    prev = out[seed]
    for i in range(seed + 1, len(x)):
        prev = alpha * x[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def _wilder(values: Array, n: int, first: int) -> Array:
    """Wilder smoothing of ``values``: seed = mean(values[first-n+1 .. first]), then (prev*(n-1)+v)/n."""
    out = _nan(len(values))
    if first >= len(values):
        return out
    prev = float(np.mean(values[first - n + 1 : first + 1]))
    out[first] = prev
    for i in range(first + 1, len(values)):
        prev = (prev * (n - 1) + values[i]) / n
        out[i] = prev
    return out


def rsi(close: Array, n: int = 14) -> Array:
    out = _nan(len(close))
    if len(close) <= n:
        return out
    delta = np.diff(close, prepend=close[0])
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = _wilder(gain, n, n)  # mean of changes 1..n, first value at index n
    avg_loss = _wilder(loss, n, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = avg_gain / avg_loss
        out = 100.0 - 100.0 / (1.0 + rs)
    out = np.where((avg_loss == 0) & ~np.isnan(avg_gain), np.where(avg_gain == 0, 50.0, 100.0), out)
    out[:n] = np.nan
    return out


def macd(close: Array, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[Array, Array, Array]:
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def true_range(high: Array, low: Array, close: Array) -> Array:
    prev_close = np.concatenate(([np.nan], close[:-1]))
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    if len(tr):
        tr[0] = high[0] - low[0]
    return tr


def atr(high: Array, low: Array, close: Array, n: int = 14) -> Array:
    tr = true_range(high, low, close)
    if len(tr) <= n:
        return _nan(len(tr))
    return _wilder(tr, n, n)  # mean of TR[1..n], first value at index n


def bollinger(close: Array, n: int = 20, k: float = 2.0) -> tuple[Array, Array, Array]:
    mid = sma(close, n)
    sq = sma(close * close, n)
    std = np.sqrt(np.maximum(sq - mid * mid, 0.0))
    return mid - k * std, mid, mid + k * std


def highest(x: Array, n: int) -> Array:
    out = _nan(len(x))
    if len(x) >= n > 0:
        out[n - 1 :] = sliding_window_view(x, n).max(axis=1)
    return out


def lowest(x: Array, n: int) -> Array:
    out = _nan(len(x))
    if len(x) >= n > 0:
        out[n - 1 :] = sliding_window_view(x, n).min(axis=1)
    return out


def _confirmed_pivots(values: Array, k: int, lows: bool) -> Array:
    """Price of the most recent pivot known at each index (a pivot at i becomes known at i + k)."""
    n = len(values)
    out = _nan(n)
    if n < 2 * k + 1 or k <= 0:
        return out
    windows = sliding_window_view(values, 2 * k + 1)  # window w covers i-k..i+k for centre i = w + k
    centre = windows[:, k]
    left = windows[:, :k]
    right = windows[:, k + 1 :]
    if lows:
        is_pivot = (centre < left.min(axis=1)) & (centre <= right.min(axis=1))
    else:
        is_pivot = (centre > left.max(axis=1)) & (centre >= right.max(axis=1))
    known_at = np.flatnonzero(is_pivot) + 2 * k  # centre index + k
    prices = centre[is_pivot]
    marks = _nan(n)
    marks[known_at] = prices
    # forward-fill the last known pivot price
    idx = np.where(~np.isnan(marks), np.arange(n), -1)
    np.maximum.accumulate(idx, out=idx)
    has = idx >= 0
    out[has] = marks[idx[has]]
    return out


def last_swing_low(low: Array, k: int = 3) -> Array:
    return _confirmed_pivots(low, k, lows=True)


def last_swing_high(high: Array, k: int = 3) -> Array:
    return _confirmed_pivots(high, k, lows=False)


def ratio_to_average(x: Array, n: int = 20) -> Array:
    """x divided by its own n-period SMA (e.g. volume vs average volume)."""
    avg = sma(x, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(avg > 0, x / avg, np.nan)
