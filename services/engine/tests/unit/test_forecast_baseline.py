"""Baseline forecasts: closed candles only, honest ranges, schedule and scoring."""

import math

import numpy as np
import pytest

from tests.factories import T0
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe
from valtrixo.forecast.baseline import (
    SPECS,
    Z80,
    Context,
    Direction,
    Horizon,
    NotEnoughHistoryError,
    Regime,
    Uncertainty,
    build_context,
    due_horizons,
    forecast,
    pinball_loss,
    score,
    uncertainty,
)
from valtrixo.signals.bars import Bars

REF = T0 + 400 * DAY_MS  # 00:00 UTC


def bars(tf: Timeframe, closes: np.ndarray, end_ms: int) -> Bars:
    """Bars whose last candle closes at ``end_ms``."""
    n = len(closes)
    times = np.array([end_ms - (n - i) * tf.milliseconds for i in range(n)], dtype=np.int64)
    return Bars(tf, times, closes, closes * 1.001, closes * 0.999, closes, np.ones(n))


def walk(n: int, sigma: float, seed: int = 1, drift: float = 0.0) -> np.ndarray:
    steps = np.random.default_rng(seed).normal(drift, sigma, n)
    return 100 * np.exp(np.cumsum(steps))


def frames(sigma: float = 0.01, *, h1: np.ndarray | None = None, d1: np.ndarray | None = None) -> dict:
    return {
        Timeframe.H1: bars(Timeframe.H1, walk(1000, sigma) if h1 is None else h1, REF),
        Timeframe.H4: bars(Timeframe.H4, walk(250, sigma * 2, 2), REF),
        Timeframe.D1: bars(Timeframe.D1, walk(300, sigma * 5, 3) if d1 is None else d1, REF),
    }


def test_schedule_follows_each_horizon_and_refuses_late_forecasts() -> None:
    assert due_horizons(REF, REF + MINUTE_MS) == list(Horizon)  # midnight: all five
    assert due_horizons(REF + HOUR_MS, REF + HOUR_MS) == [Horizon.H1, Horizon.H4]
    assert due_horizons(REF + 4 * HOUR_MS, REF + 4 * HOUR_MS) == [Horizon.H1, Horizon.H4, Horizon.H24]
    assert due_horizons(REF + 12 * HOUR_MS, REF + 12 * HOUR_MS)[-1] is Horizon.D3
    # 20 minutes after the hour a 1H forecast would mostly describe the past
    assert due_horizons(REF, REF + 20 * MINUTE_MS) == [Horizon.H4, Horizon.H24, Horizon.D3, Horizon.D7]
    assert due_horizons(REF, REF + 61 * MINUTE_MS) == []
    with pytest.raises(ValueError, match="full hour"):
        due_horizons(REF + 1, REF)


def test_random_walk_claims_no_direction_and_widens_with_the_horizon() -> None:
    ctx = build_context(frames(0.01), REF)
    widths = []
    for h in Horizon:
        q = forecast("random_walk", ctx, h, "spot")
        assert q.q50 == 0 and q.direction is Direction.NEUTRAL
        assert q.q10 == pytest.approx(-q.q90)
        widths.append(q.q90 - q.q10)
    assert widths == sorted(widths)
    one_hour = forecast("random_walk", ctx, Horizon.H1, "spot")
    assert one_hour.q90 == pytest.approx(Z80 * 0.01, rel=0.15)  # hourly volatility of 1% recovered


def test_later_candles_cannot_change_a_forecast() -> None:
    base = frames()
    before = build_context(base, REF)
    longer = {
        tf: Bars(
            tf,
            np.append(b.open_time, [b.open_time[-1] + tf.milliseconds * k for k in (1, 2, 3)]),
            np.append(b.open, [500.0, 1.0, 900.0]),
            np.append(b.high, [900.0, 900.0, 900.0]),
            np.append(b.low, [1.0, 1.0, 1.0]),
            np.append(b.close, [500.0, 1.0, 900.0]),
            np.append(b.volume, [9.0, 9.0, 9.0]),
        )
        for tf, b in base.items()
    }
    assert build_context(longer, REF, btc_d1=longer[Timeframe.D1]) == build_context(
        base, REF, btc_d1=base[Timeframe.D1]
    )
    assert build_context(longer, REF).sigma_1h == before.sigma_1h


def test_momentum_leans_with_the_last_window_and_is_capped() -> None:
    sigma = 0.01
    ctx = Context({h: sigma for h in Horizon}, sigma, {h: 0.5 for h in Horizon}, None)
    up = forecast("momentum", ctx, Horizon.H24, "spot")
    horizon_sigma = sigma * math.sqrt(24)
    assert up.direction is Direction.BULLISH
    assert up.q50 == pytest.approx(0.5 * horizon_sigma, rel=1e-3)  # never more than half a sigma
    assert up.q90 - up.q10 == pytest.approx(2 * Z80 * horizon_sigma)
    down = Context({h: sigma for h in Horizon}, sigma, {h: -0.5 for h in Horizon}, None)
    assert forecast("momentum", down, Horizon.H24, "spot").direction is Direction.BEARISH


def test_a_move_smaller_than_the_costs_is_neutral() -> None:
    sigma = 0.002  # quiet coin: half a sigma over one hour is 0.1%, less than a round trip on Spot
    ctx = Context({h: sigma for h in Horizon}, sigma, {h: 0.5 for h in Horizon}, None)
    assert forecast("momentum", ctx, Horizon.H1, "spot").direction is Direction.NEUTRAL


def test_volatility_reacts_faster_on_short_horizons() -> None:
    calm, wild = np.full(952, 0.003), np.full(48, 0.02)
    signs = np.where(np.arange(1000) % 2, 1, -1)
    closes = 100 * np.exp(np.cumsum(np.concatenate([calm, wild]) * signs))
    ctx = build_context(frames(h1=closes), REF)
    values = [ctx.sigma_1h[h] for h in Horizon]
    assert values == sorted(values, reverse=True)
    assert uncertainty(ctx, Horizon.H1) is Uncertainty.HIGH
    assert ctx.regime is Regime.VOLATILE


def test_regime_and_evidence_describe_the_daily_trend() -> None:
    rising = 100 * np.exp(np.linspace(0, 1.5, 300))
    ctx = build_context(
        frames(d1=rising), REF, btc_d1=bars(Timeframe.D1, rising[::-1].copy(), REF), funding_rate=0.001
    )
    assert ctx.regime is Regime.UP
    leans = {str(e["code"]): e["lean"] for e in ctx.evidence}
    assert leans["d1_vs_ema200"] == "up" and leans["btc_d1_vs_ema200"] == "down"
    assert leans["funding_crowded"] == "down"  # longs pay a lot: crowded


def test_thin_late_or_patchy_history_is_refused() -> None:
    with pytest.raises(NotEnoughHistoryError, match="needed"):
        build_context(frames(h1=walk(200, 0.01)), REF)
    with pytest.raises(NotEnoughHistoryError, match="reference time"):
        build_context(frames(), REF + HOUR_MS)
    full = frames()
    h1 = full[Timeframe.H1]
    keep = np.arange(len(h1)) % 10 != 0
    keep[-1] = True
    full[Timeframe.H1] = Bars(
        h1.timeframe, *(getattr(h1, f)[keep] for f in ("open_time", "open", "high", "low", "close", "volume"))
    )
    with pytest.raises(NotEnoughHistoryError, match="usable"):
        build_context(full, REF)
    with pytest.raises(NotEnoughHistoryError, match="not moved"):
        build_context(frames(h1=np.full(1000, 5.0)), REF)


def test_scoring() -> None:
    s = score(-0.02, 0.01, 0.04, "BULLISH", 0.03)
    assert s.in_range and s.direction_correct is True and s.abs_error == pytest.approx(0.02)
    assert s.pinball == pytest.approx((0.1 * 0.05 + 0.5 * 0.02 + 0.1 * 0.01) / 3)
    miss = score(-0.02, 0.0, 0.02, "NEUTRAL", 0.05)
    assert not miss.in_range and miss.direction_correct is None
    assert score(-0.02, -0.01, 0.0, "BEARISH", 0.0).direction_correct is False  # flat is not a fall
    assert pinball_loss(0.9, 1.0, 0.0) == pytest.approx(0.1)
    # an honest range beats both a too narrow and a too wide one on average
    moves = np.random.default_rng(5).normal(0, 1, 20_000)
    loss = {
        k: np.mean([score(-k, 0, k, "NEUTRAL", float(a)).pinball for a in moves]) for k in (0.4, Z80, 4.0)
    }
    assert loss[Z80] < loss[0.4] and loss[Z80] < loss[4.0]


def test_range_covers_about_80_percent_of_a_random_walk() -> None:
    closes = walk(3000, 0.01, seed=11)
    hits = total = 0
    for i in range(1000, 2990, 7):
        h1 = bars(Timeframe.H1, closes[i - 1000 : i], REF)
        ctx = build_context({**frames(), Timeframe.H1: h1}, REF)
        q = forecast("random_walk", ctx, Horizon.H4, "spot")
        actual = math.log(closes[i + 3] / closes[i - 1])
        hits += q.q10 <= actual <= q.q90
        total += 1
    assert 0.72 <= hits / total <= 0.88
    assert SPECS[Horizon.H4].hours == 4
