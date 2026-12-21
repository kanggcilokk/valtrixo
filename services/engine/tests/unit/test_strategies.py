import numpy as np
import pytest

from tests.synthetic import T0, frames_from_15m, manual_bars, trending_15m
from valtrixo.core.timeframes import HOUR_MS, MINUTE_MS, Timeframe
from valtrixo.signals.bars import Bars, aggregate, align, take
from valtrixo.signals.exits import PRESETS, ExitPlan, TakeProfit
from valtrixo.signals.strategies import STRATEGIES, PullbackV1, get_strategy

M15 = 15 * MINUTE_MS


def test_aggregate_ohlcv_and_drops_incomplete_buckets() -> None:
    rows = [
        (10, 12, 9, 11),
        (11, 13, 10, 12),
        (12, 12.5, 8, 9),
        (9, 10, 8.5, 9.5),  # 00:00-00:45
        (9.5, 11, 9, 10.5),
        (10.5, 11, 10, 10.8),
    ]  # 01:00-01:15 only (incomplete hour)
    h1 = aggregate(manual_bars(rows), Timeframe.H1)
    assert len(h1) == 1
    assert (h1.open[0], h1.high[0], h1.low[0], h1.close[0], h1.volume[0]) == (10, 13, 8, 9.5, 400)
    assert h1.open_time[0] == T0 and h1.close_time[0] == T0 + HOUR_MS - 1
    with pytest.raises(ValueError, match="multiple"):
        aggregate(manual_bars(rows, tf=Timeframe.H1), Timeframe.M15)


def test_align_uses_only_closed_higher_bars() -> None:
    m15 = manual_bars([(1, 1, 1, 1)] * 8)
    h1 = aggregate(m15, Timeframe.H1)
    idx = align(h1, m15.close_time)
    # The first hour closes with the 4th 15m bar (00:45-00:59:59.999); bars before it see no closed hour.
    assert idx.tolist() == [-1, -1, -1, 0, 0, 0, 0, 1]
    assert np.isnan(take(h1.close, idx)[0]) and take(h1.close, idx)[3] == 1


def test_exit_plan_validation_and_presets() -> None:
    assert PRESETS["standard"].remainder == pytest.approx(0.2)
    plan = ExitPlan.from_dict(PRESETS["patient"].to_dict())
    assert plan == PRESETS["patient"]
    for bad in (
        {"stop_pct": 0},
        {"take_profits": (TakeProfit(0.1, 0.5), TakeProfit(0.05, 0.5))},
        {"take_profits": (TakeProfit(0.05, 0.7), TakeProfit(0.1, 0.5))},
        {"trail_pct": 1.5},
        {"max_hold_hours": 0},
    ):
        kwargs = {"stop_pct": 0.05, "take_profits": (TakeProfit(0.05, 0.5),), **bad}
        with pytest.raises(ValueError):
            ExitPlan(**kwargs)  # type: ignore[arg-type]


def series(n: int = 96 * 120, *, down: bool = False) -> Bars:
    """Uptrend (or downtrend) with 3-day waves: deep enough pullbacks for the 1H strategies as well."""
    return trending_15m(n, period=288, wave=0.05, noise=0.006, drift=-0.0002 if down else 0.0002)


def long_series(days: int = 600, seed: int = 4) -> Bars:
    """A bear market for the first third, then a long bull market with 30-day waves: golden crosses, 55-day
    breakouts and dips in the uptrend all happen."""
    n = days * 96
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    turn = n // 3
    drift = np.where(t < turn, -0.00004, 0.00006)
    trend = np.exp(np.cumsum(drift))
    close = 100 * trend * (1 + 0.12 * np.sin(2 * np.pi * t / (30 * 96))) * (1 + rng.normal(0, 0.004, n))
    open_ = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.006, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.006, n))
    volume = rng.uniform(80, 120, n)
    open_time = T0 + t.astype(np.int64) * Timeframe.M15.milliseconds
    return Bars(Timeframe.M15, open_time, open_, high, low, close, volume)


def series_for(key: str) -> Bars:
    if STRATEGIES[key].spec.horizon == "long":
        return long_series()
    return series(down=STRATEGIES[key].spec.side == "short")


@pytest.mark.parametrize("key", sorted(STRATEGIES))
def test_strategies_produce_signals_on_a_trending_series(key: str) -> None:
    frames = frames_from_15m(series_for(key))
    strategy = get_strategy(key)
    s = strategy.evaluate(frames, btc=frames)
    assert s.entry.dtype == bool and len(s.entry) == len(frames[Timeframe.M15])
    assert s.entry.sum() > 0, "expected at least one entry on this series"
    first = int(np.flatnonzero(s.entry)[0])
    assert all(bool(c[first]) for c in s.conditions.values())
    assert s.reasons(first), "every signal carries its reasons"
    if "daily_uptrend" in s.conditions:
        assert any("1D close" in r for r in s.reasons(first))
        # No signal during warm-up: the daily EMA50 needs 50 closed days (4,800 bars of 15m).
        assert not s.entry[: 50 * 96].any()
    if strategy.spec.horizon == "long":
        # No decision before 200 daily closes, and only at the close of a day.
        assert not s.entry[: 200 * 96].any()
        closes = frames[Timeframe.M15].close_time[s.entry]
        assert np.all((closes + 1) % 86_400_000 == 0)
        assert strategy.spec.category == "spot_long" and strategy.spec.warmup_days >= 200
    if strategy.spec.entry_timeframe is Timeframe.H1:
        closes = frames[Timeframe.M15].close_time[s.entry]
        assert np.all((closes + 1) % 3_600_000 == 0), "1H decisions sit on the 15m bar that closes the hour"


@pytest.mark.parametrize("key", sorted(STRATEGIES))
def test_no_look_ahead(key: str) -> None:
    m15 = series_for(key)
    full = get_strategy(key).evaluate(frames_from_15m(m15), btc=frames_from_15m(m15))
    candidates = [*np.flatnonzero(full.entry)[:5].tolist(), 6000, 9000]
    for k in candidates:
        cut = m15.until(int(m15.close_time[k]))
        part = get_strategy(key).evaluate(frames_from_15m(cut), btc=frames_from_15m(cut))
        assert bool(part.entry[k]) == bool(full.entry[k]), k


def test_falling_market_gives_no_longs() -> None:
    frames = frames_from_15m(trending_15m(96 * 120, drift=-0.0004, period=288, wave=0.05, noise=0.006))
    for key in (
        "pullback",
        "breakout",
        "pullback_1h",
        "mean_reversion",
        "candle_trend",
        "trend_4h",
        "trend_1d",
    ):
        assert not get_strategy(key).evaluate(frames, btc=frames).entry.any(), key


def test_rising_market_gives_no_shorts_and_short_signals_point_down() -> None:
    frames = frames_from_15m(trending_15m(96 * 120, drift=0.0004, period=288, wave=0.05, noise=0.006))
    for key in ("pullback_1h_short", "mean_reversion_short", "trend_4h_short", "trend_1d_short"):
        assert not get_strategy(key).evaluate(frames, btc=frames).entry.any(), key
    down = frames_from_15m(series(down=True))
    s = get_strategy("pullback_1h_short").evaluate(down, btc=down)
    i = int(np.flatnonzero(s.entry)[0])
    assert s.side == -1 and s.features["structure_stop"][i] >= s.features["close"][i]
    assert any("di bawah EMA50" in r for r in s.reasons(i))


def test_btc_regime_filter_blocks_entries() -> None:
    up = frames_from_15m(trending_15m())
    down_btc = frames_from_15m(trending_15m(drift=-0.0004, seed=3))
    with_btc_up = PullbackV1().evaluate(up, btc=up).entry.sum()
    with_btc_down = PullbackV1().evaluate(up, btc=down_btc).entry.sum()
    assert with_btc_up > 0 and with_btc_down == 0


def test_missing_timeframe_is_rejected() -> None:
    frames = frames_from_15m(trending_15m(2000))
    del frames[Timeframe.D1]
    with pytest.raises(ValueError, match="missing timeframes"):
        PullbackV1().evaluate(frames)
    with pytest.raises(ValueError, match="unknown strategy"):
        get_strategy("martingale")
    assert Timeframe.M15.milliseconds == M15
