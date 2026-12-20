"""Candle pattern detectors on hand-made bars, and causality on random data."""

import numpy as np

from tests.synthetic import manual_bars, trending_15m
from valtrixo.signals import candles

DOWN = [
    (12.0, 12.1, 11.4, 11.5),
    (11.5, 11.6, 11.0, 11.1),
    (11.1, 11.2, 10.5, 10.6),
    (10.6, 10.7, 10.1, 10.2),
]


def test_bullish_engulfing() -> None:
    b = manual_bars([*DOWN, (10.2, 10.3, 9.4, 9.5), (9.4, 10.5, 9.3, 10.3)])
    assert candles.bullish_engulfing(b).tolist()[-2:] == [False, True]
    code, low = candles.detect(b)
    assert code[-1] == candles.ENGULFING and low[-1] == 9.3


def test_hammer_needs_a_prior_decline() -> None:
    bar = (10.0, 10.05, 9.0, 10.02)
    assert candles.hammer(manual_bars([*DOWN, bar])).tolist()[-1]
    up = [(9.0, 9.1, 8.9, 9.05), (9.05, 9.3, 9.0, 9.25), (9.25, 9.6, 9.2, 9.55), (9.55, 9.9, 9.5, 9.85)]
    assert not candles.hammer(manual_bars([*up, bar])).tolist()[-1]
    code, low = candles.detect(manual_bars([*DOWN, bar]))
    assert code[-1] == candles.HAMMER and low[-1] == 9.0


def test_morning_star() -> None:
    b = manual_bars([*DOWN, (11.0, 11.05, 9.95, 10.0), (9.9, 10.0, 9.7, 9.95), (9.95, 10.8, 9.9, 10.7)])
    assert candles.morning_star(b).tolist()[-1]
    code, low = candles.detect(b)
    assert code[-1] == candles.MORNING_STAR and low[-1] == 9.7


def test_inside_bar_breakout() -> None:
    b = manual_bars([*DOWN, (10.0, 11.0, 9.0, 10.5), (10.4, 10.8, 9.5, 10.2), (10.2, 11.3, 10.1, 11.2)])
    assert candles.inside_breakout(b).tolist()[-1]
    code, low = candles.detect(b)
    assert code[-1] == candles.INSIDE_BREAKOUT and low[-1] == 9.5
    assert candles.PATTERN_NAMES[candles.INSIDE_BREAKOUT] == "inside-bar breakout"


def test_detectors_are_causal() -> None:
    b = trending_15m(3000, noise=0.01, seed=4)
    full_code, full_low = candles.detect(b)
    assert (full_code > 0).sum() > 50
    for k in (100, 1200, 2999):
        part = b.until(int(b.close_time[k]))
        code, low = candles.detect(part)
        assert code[k] == full_code[k]
        assert np.allclose(low[k], full_low[k], equal_nan=True)
