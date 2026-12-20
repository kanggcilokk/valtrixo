"""Indicator reference values (worked out by hand in the comments) and a no-look-ahead check for each."""

import math

import numpy as np
import pytest

from valtrixo.signals import indicators as ind


def a(*v: float) -> np.ndarray:
    return np.array(v, dtype=np.float64)


def same(x: np.ndarray, y: list[float]) -> bool:
    return bool(np.allclose(x, np.array(y, dtype=np.float64), equal_nan=True))


def test_sma() -> None:
    assert same(ind.sma(a(1, 2, 3, 4, 5), 3), [math.nan, math.nan, 2, 3, 4])
    assert same(ind.sma(a(1, 2), 3), [math.nan, math.nan])


def test_ema_seeded_with_sma() -> None:
    # n = 3: alpha = 0.5; seed = mean(2, 4, 6) = 4; then 0.5*8 + 0.5*4 = 6; 0.5*10 + 0.5*6 = 8; ...
    assert same(ind.ema(a(2, 4, 6, 8, 10, 12), 3), [math.nan, math.nan, 4, 6, 8, 10])
    assert same(ind.ema(a(5, 5, 5, 5), 2), [math.nan, 5, 5, 5])
    # leading NaNs are skipped: the EMA starts at the first valid value
    assert same(ind.ema(a(math.nan, 2, 4, 6), 2), [math.nan, math.nan, 3, 5])


def test_rsi_wilder_expected_values() -> None:
    # n = 2, closes alternate +1/-1. Seed at index 2: gains mean(1,0)=0.5, losses mean(0,1)=0.5 -> RSI 50.
    # idx3 (+1): gain (0.5+1)/2=0.75, loss 0.5/2=0.25 -> RS 3 -> 75.
    # idx4 (-1): gain 0.375, loss 0.625 -> RS 0.6 -> 37.5.  idx5 (+1): 0.6875 / 0.3125 = 2.2 -> 68.75.
    r = ind.rsi(a(10, 11, 10, 11, 10, 11), 2)
    assert same(r, [math.nan, math.nan, 50, 75, 37.5, 68.75])
    assert np.all(ind.rsi(a(1, 2, 3, 4, 5, 6), 3)[3:] == 100)
    assert np.all(ind.rsi(a(5, 5, 5, 5, 5), 2)[2:] == 50)


def test_true_range_and_atr() -> None:
    h, lo, c = a(10, 12, 15, 13), a(9, 10, 11, 12), a(9.5, 11, 14, 12.5)
    # TR: 1; max(2, |12-9.5|, |10-9.5|)=2.5; max(4, 4, 0)=4; max(1, |13-14|, |12-14|)=2
    assert same(ind.true_range(h, lo, c), [1, 2.5, 4, 2])
    # ATR(2): seed = mean(2.5, 4) = 3.25 at index 2; then (3.25 + 2) / 2 = 2.625
    assert same(ind.atr(h, lo, c, 2), [math.nan, math.nan, 3.25, 2.625])


def test_macd_relationships() -> None:
    close = np.linspace(100, 130, 60)
    line, sig, hist = ind.macd(close)
    assert np.allclose(line[25:], (ind.ema(close, 12) - ind.ema(close, 26))[25:])
    assert np.isnan(line[24]) and not np.isnan(line[25])
    assert np.isnan(sig[32]) and not np.isnan(sig[33])  # 26 - 1 + 9 - 1
    assert np.allclose(hist[33:], (line - sig)[33:])
    flat_line, _, _ = ind.macd(np.full(60, 7.0))
    assert np.allclose(flat_line[25:], 0)


def test_bollinger_population_std() -> None:
    low, mid, up = ind.bollinger(a(1, 2, 3), 3, 2)
    std = math.sqrt(2 / 3)  # population std of 1, 2, 3
    assert mid[2] == 2 and up[2] == pytest.approx(2 + 2 * std) and low[2] == pytest.approx(2 - 2 * std)


def test_highest_lowest() -> None:
    assert same(ind.highest(a(1, 3, 2, 5, 4), 3), [math.nan, math.nan, 3, 5, 5])
    assert same(ind.lowest(a(1, 3, 2, 5, 4), 3), [math.nan, math.nan, 1, 2, 2])


def test_swing_low_is_reported_only_when_confirmed() -> None:
    # Pivot low 3 at index 2 (k=2) needs two higher lows after it, so it is known from index 4.
    lows = a(5, 4, 3, 4, 5, 4, 6)
    assert same(ind.last_swing_low(lows, 2), [math.nan, math.nan, math.nan, math.nan, 3, 3, 3])
    highs = a(1, 2, 5, 2, 1, 2, 1)
    assert same(ind.last_swing_high(highs, 2), [math.nan, math.nan, math.nan, math.nan, 5, 5, 5])


def test_ratio_to_average() -> None:
    assert same(ind.ratio_to_average(a(1, 1, 1, 4), 3), [math.nan, math.nan, 1, 2])


@pytest.mark.parametrize(
    "fn",
    [
        lambda h, lo, c, v: ind.sma(c, 20),
        lambda h, lo, c, v: ind.ema(c, 20),
        lambda h, lo, c, v: ind.rsi(c, 14),
        lambda h, lo, c, v: ind.macd(c)[1],
        lambda h, lo, c, v: ind.atr(h, lo, c, 14),
        lambda h, lo, c, v: ind.bollinger(c)[2],
        lambda h, lo, c, v: ind.highest(h, 48),
        lambda h, lo, c, v: ind.last_swing_low(lo, 3),
        lambda h, lo, c, v: ind.ratio_to_average(v, 20),
    ],
)
def test_no_look_ahead(fn) -> None:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(7)
    c = 100 + np.cumsum(rng.normal(0, 1, 400))
    h, lo, v = c + rng.uniform(0, 1, 400), c - rng.uniform(0, 1, 400), rng.uniform(1, 10, 400)
    full = fn(h, lo, c, v)
    for t in (60, 150, 299):
        prefix = fn(h[: t + 1], lo[: t + 1], c[: t + 1], v[: t + 1])
        assert np.allclose(prefix[t], full[t], equal_nan=True), t
