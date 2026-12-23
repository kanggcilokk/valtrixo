"""The trained forecast model: inputs without look-ahead, honest validation, gates that stay shut on noise."""

from __future__ import annotations

import numpy as np
import pytest

from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.forecast import baseline as bl
from valtrixo.forecast import features as ft
from valtrixo.forecast import model as fm
from valtrixo.forecast.baseline import Horizon
from valtrixo.signals.bars import Bars, aggregate

START = 1_700_006_400_000 // DAY_MS * DAY_MS
HOURS = 24 * 260


def hourly(seed: int, n: int = HOURS, start: int = START) -> Bars:
    rng = np.random.default_rng(seed)
    vol = 0.006 * np.exp(np.cumsum(rng.normal(0, 0.02, n)) * 0.3)
    close = 50 * np.exp(np.cumsum(rng.normal(0, 1, n) * vol))
    opened = np.concatenate([[50.0], close[:-1]])
    wick = np.abs(rng.normal(0, 0.5, (2, n))) * vol
    return Bars(
        Timeframe.H1,
        start + np.arange(n, dtype=np.int64) * HOUR_MS,
        opened,
        np.maximum(opened, close) * (1 + wick[0]),
        np.minimum(opened, close) * (1 - wick[1]),
        close,
        rng.lognormal(8, 1, n),
    )


COIN, BTC = hourly(1), hourly(2)
COIN_D, BTC_D = aggregate(COIN, Timeframe.D1), aggregate(BTC, Timeframe.D1)
FUNDING = ft.Funding(
    START + np.arange(260 * 3, dtype=np.int64) * 8 * HOUR_MS + 3,
    np.random.default_rng(3).normal(1e-4, 1e-4, 260 * 3),
)
REFS = START + np.sort(np.random.default_rng(4).choice(np.arange(400, HOURS), 40, False)) * HOUR_MS


def tail(b: Bars, ref: int, n: int) -> Bars:
    known = b.until(ref - 1)
    cols = (known.open_time, known.open, known.high, known.low, known.close, known.volume)
    return Bars(b.timeframe, *(c[-n:] for c in cols))


def drop(b: Bars, at: np.ndarray) -> Bars:
    keep = np.ones(len(b), dtype=bool)
    keep[at] = False
    cols = (b.open_time, b.open, b.high, b.low, b.close, b.volume)
    return Bars(b.timeframe, *(c[keep] for c in cols))


@pytest.mark.parametrize("market", ["spot", "futures"])
def test_a_live_row_equals_the_training_row(market: str) -> None:
    """Training reads years at once, the worker 1000 hourly and 400 daily candles. Same function, same row."""
    funding = FUNDING if market == "futures" else None
    batch = ft.build(market, COIN, COIN_D, BTC, BTC_D, REFS, funding=funding)
    assert batch.x.shape == (len(REFS), len(ft.names(market)))
    for i, ref in enumerate(REFS.tolist()):
        live = ft.build(
            market,
            tail(COIN, ref, 1000),
            tail(COIN_D, ref, 400),
            tail(BTC, ref, 1000),
            tail(BTC_D, ref, 400),
            np.array([ref]),
            funding=funding,
        )
        np.testing.assert_allclose(live.x[0], batch.x[i], rtol=2e-4, atol=2e-4, equal_nan=True)
        for h in Horizon:
            assert live.sigma[h][0] == pytest.approx(batch.sigma[h][i], rel=1e-9)


def test_later_candles_cannot_change_a_row() -> None:
    ref = int(REFS[20])
    known = ft.build("futures", COIN, COIN_D, BTC, BTC_D, np.array([ref]), funding=FUNDING)

    def spoil(b: Bars) -> Bars:
        later = b.close_time >= ref
        cols = (b.open, b.high, b.low, b.close, b.volume)
        return Bars(b.timeframe, b.open_time, *(np.where(later, c * 7, c) for c in cols))

    rates = np.where(FUNDING.time > ref - ft.FUNDING_DELAY_MS, 0.5, FUNDING.rate)
    spoiled = ft.build(
        "futures",
        spoil(COIN),
        spoil(COIN_D),
        spoil(BTC),
        spoil(BTC_D),
        np.array([ref]),
        funding=ft.Funding(FUNDING.time, rates),
    )
    np.testing.assert_array_equal(known.x, spoiled.x)
    assert known.close[0] == spoiled.close[0]


def test_volatility_is_the_same_as_the_baselines() -> None:
    """The model's range and the random walk's start from one number, so the comparison is about the model."""
    ref = int(REFS[-1])
    row = ft.build("spot", COIN, COIN_D, BTC, BTC_D, np.array([ref]))
    frames = {
        Timeframe.H1: tail(COIN, ref, bl.HISTORY_BARS),
        Timeframe.H4: tail(aggregate(COIN, Timeframe.H4), ref, 250),
        Timeframe.D1: tail(COIN_D, ref, 400),
    }
    context = bl.build_context(frames, ref)
    for h in Horizon:
        q = bl.forecast("random_walk", context, h, "spot")
        assert row.sigma[h][0] * bl.Z80 == pytest.approx(q.q90, rel=1e-6)


def test_known_values() -> None:
    ref = int(REFS[-1])
    at = (ref - START) // HOUR_MS - 1
    row = ft.build("futures", COIN, COIN_D, BTC, BTC_D, np.array([ref]), funding=FUNDING)
    got = dict(zip(ft.names("futures"), row.x[0].tolist(), strict=True))
    unit = row.sigma[Horizon.H24][0] / np.sqrt(24)
    assert got["ret_24h"] == pytest.approx(
        np.log(COIN.close[at] / COIN.close[at - 24]) / unit / np.sqrt(24), rel=1e-4
    )
    top, bottom = COIN.high[at - 167 : at + 1].max(), COIN.low[at - 167 : at + 1].min()
    assert got["pos_168h"] == pytest.approx((COIN.close[at] - bottom) / (top - bottom), rel=1e-4)
    assert got["hour"] == (ref // HOUR_MS) % 24
    known = ref - ft.FUNDING_DELAY_MS
    settled = FUNDING.rate[(FUNDING.time <= known) & (FUNDING.time > known - DAY_MS)]
    assert len(settled) == 3
    assert got["funding_24h"] == pytest.approx(settled.sum() * 100, rel=1e-4)


def test_every_feature_has_a_group_for_the_explanation() -> None:
    grouped = [f for g in ft.GROUPS.values() for f in g]
    assert sorted(grouped) == sorted(ft.names("futures"))
    assert ft.names("futures")[: len(ft.names("spot"))] == ft.names("spot")


def test_gaps() -> None:
    ref = int(REFS[-1])
    at = (ref - START) // HOUR_MS - 1
    one = np.array([ref])
    a_few = drop(COIN, np.array([at - 5, at - 90, at - 300]))
    assert len(ft.build("spot", a_few, COIN_D, BTC, BTC_D, one).refs) == 1
    too_many = drop(COIN, np.arange(at - 900, at - 1, 12))
    assert len(ft.build("spot", too_many, COIN_D, BTC, BTC_D, one).refs) == 0
    assert len(ft.build("spot", drop(COIN, np.array([at])), COIN_D, BTC, BTC_D, one).refs) == 0
    assert len(ft.build("spot", COIN, COIN_D, drop(BTC, np.array([at])), BTC_D, one).refs) == 0
    # a daily candle that is late must not be passed off as yesterday's
    stale = ft.build("spot", COIN, tail(COIN_D, ref - DAY_MS, 400), BTC, BTC_D, one)
    assert np.isnan(stale.x[0][ft.names("spot").index("sma_20d")])


def test_outcomes_need_both_candles() -> None:
    refs = START + np.array([500, 510, HOURS - 2, HOURS]) * HOUR_MS
    got = ft.outcomes(drop(COIN, np.array([513])), refs, Horizon.H4)
    assert got[0] == pytest.approx(np.log(COIN.close[503] / COIN.close[499]))
    assert np.isnan(got[1])  # the candle at the target is missing
    assert np.isnan(got[2:]).all()  # the horizon has not ended


# ------------------------------------------------------------------------------------------------ model
FEATURES = tuple(f"x{i}" for i in range(6))
END = START + 1000 * DAY_MS


def world(seed: int, direction: float = 0.0, spread: float = 0.0, market: float = 0.5) -> fm.Samples:
    """1000 days, a time every 4 hours, 8 coins that share part of every move."""
    rng = np.random.default_rng(seed)
    refs = START + np.arange(0, 1000 * 6, dtype=np.int64) * 4 * HOUR_MS
    ref = np.repeat(refs, 8)
    x = rng.normal(0, 1, (len(ref), 6)).astype(np.float32)
    shared = np.repeat(rng.normal(0, 1, len(refs)), 8)
    z = np.sqrt(market) * shared + np.sqrt(1 - market) * rng.normal(0, 1, len(ref))
    z = z * np.exp(spread * x[:, 1]) + direction * np.tanh(x[:, 0])
    sigma = rng.uniform(0.02, 0.05, len(ref))
    return fm.Samples(x, z * sigma, sigma, ref)


def verdict(samples: fm.Samples) -> fm.Verdict:
    return fm.judge(fm.walk_forward(samples, Horizon.H4, FEATURES, END, count=3), Horizon.H4, "spot")


def test_noise_does_not_pass() -> None:
    v = verdict(world(1))
    assert not v.passed and not v.direction_passed
    assert "not_better" in v.reasons and "median_not_better" in v.direction_reasons
    assert abs(v.skill_pct) < 1.5  # it stays close to the baseline instead of inventing something
    assert v.forecasts >= 300 and v.times >= 30


def test_a_real_directional_pattern_passes() -> None:
    v = verdict(world(2, direction=0.8))
    assert v.passed and v.direction_passed and not v.reasons and not v.direction_reasons
    assert v.direction_accuracy is not None and v.always_one_way is not None
    assert v.direction_accuracy > v.always_one_way + 0.05
    assert 0.76 < v.coverage < 0.84


def test_a_pattern_in_the_range_alone_gives_no_direction() -> None:
    v = verdict(world(3, spread=0.5))
    assert v.passed and not v.direction_passed
    assert v.skill_low_pct > 0 and 0.76 < v.coverage < 0.84


@pytest.mark.parametrize("horizon", list(Horizon))
def test_no_outcome_from_the_test_period_reaches_training(horizon: Horizon) -> None:
    ref = START + np.arange(0, 1000 * 24, dtype=np.int64) * HOUR_MS
    length = horizon.spec.hours * HOUR_MS
    seen = 0
    for f in fm.folds(ref, horizon, END):
        first_calibration, first_test = ref[f.calibration].min(), ref[f.test].min()
        assert ref[f.train].max() + 2 * length < first_calibration
        assert ref[f.calibration].max() + 2 * length < first_test
        assert not (f.train & f.calibration).any() and not (f.calibration & f.test).any()
        assert first_test > seen
        seen = int(ref[f.test].max())
    assert seen < END


def test_range_factor_covers_80_percent_and_is_bounded() -> None:
    rng = np.random.default_rng(5)
    raw = np.tile([-1.0, 0.1, 1.2], (4000, 1))
    z = rng.standard_t(4, 4000) * 1.3
    for directional in (True, False):
        k = fm.range_factor(raw, z, directional)
        q = fm.publish(raw, np.ones(4000), k, directional)
        assert ((z >= q[:, 0]) & (z <= q[:, 2])).mean() == pytest.approx(0.8, abs=0.005)
        assert (q[:, 1] == (0.1 if directional else 0.0)).all()
    assert fm.range_factor(raw, z * 50, True) == fm.SCALE_LIMITS[1]


def test_published_quantiles_never_cross() -> None:
    raw = np.sort(np.random.default_rng(6).normal(0, 0.4, (500, 3)), axis=1)  # often all on one side of zero
    for directional in (True, False):
        q = fm.publish(raw, np.full(500, 0.03), 0.7, directional)
        assert (q[:, 0] < q[:, 1]).all() and (q[:, 1] < q[:, 2]).all()


def test_the_bound_counts_times_not_coins() -> None:
    """The same week seen through 50 coins is not 50 times the evidence."""
    rng = np.random.default_rng(7)
    weeks = 40
    ref = START + np.arange(weeks, dtype=np.int64) * 7 * DAY_MS
    better = rng.normal(0.02, 0.1, weeks)
    alone = fm.skill(1 - better, np.ones(weeks), ref, Horizon.H4)
    copied = fm.skill(np.repeat(1 - better, 50), np.ones(weeks * 50), np.repeat(ref, 50), Horizon.H4)
    assert copied.pct == pytest.approx(alone.pct)
    assert copied.low_pct == pytest.approx(alone.low_pct)
    assert alone.low_pct < alone.pct


def test_a_saved_model_forecasts_the_same() -> None:
    samples = world(8, direction=0.5)
    model, data_from, data_to = fm.final_fit(samples, Horizon.H4, FEATURES, END)
    again = fm.QuantileModel.restore(model.dump())
    x, sigma = samples.x[:200], samples.sigma[:200]
    for directional in (True, False):
        np.testing.assert_array_equal(
            model.predict(x, sigma, directional=directional), again.predict(x, sigma, directional=directional)
        )
    assert data_from == START
    assert data_to + 2 * 4 * HOUR_MS < END
    pushed = model.contributions(x)
    assert pushed.shape == (200, 6)
    assert np.abs(pushed[:, 0]).mean() > 3 * np.abs(pushed[:, 1:]).mean()  # it found the planted feature


def test_too_little_history_is_refused() -> None:
    samples = world(9)
    with pytest.raises(fm.TooFewRowsError):
        fm.walk_forward(samples.where(samples.ref < START + 60 * DAY_MS), Horizon.H4, FEATURES, END)
