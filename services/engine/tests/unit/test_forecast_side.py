"""Higher or lower: the model finds what is there, claims nothing where nothing is, never sees the future."""

from __future__ import annotations

import json

import numpy as np
import pytest

from tests.unit.test_forecast_model import END, FEATURES, START, world
from valtrixo.core.timeframes import DAY_MS, HOUR_MS
from valtrixo.forecast import side as sd
from valtrixo.forecast.baseline import Horizon
from valtrixo.forecast.model import Samples, TooFewRowsError


def verdict(samples: Samples) -> sd.SideVerdict:
    return sd.judge(sd.walk_forward(samples, Horizon.H4, FEATURES, END, count=3), Horizon.H4, "spot")


def test_noise_is_not_called_proven() -> None:
    v = verdict(world(11))
    assert not v.passed and "not_right_enough" in v.reasons
    assert v.right == pytest.approx(0.5, abs=0.02)
    assert abs(v.skill_pct) < 0.5  # it answers close to 50% instead of inventing something


def test_a_real_pattern_is_proven_and_stronger_answers_are_right_more_often() -> None:
    v = verdict(world(12, direction=0.4))
    assert v.passed and not v.reasons
    assert v.right_low > 0.55 and v.right > v.always_one_way and v.skill_low_pct > 0
    rights = [b.right for b in v.bands]
    assert len(rights) >= 3 and rights == sorted(rights)
    assert all(b.right > b.low for b in v.bands)  # it does not claim more than it delivers
    assert v.bands[-1].gain_pct > v.cost_pct > 0.29


def test_a_market_that_only_falls_proves_nothing() -> None:
    """Always saying "lower" is right often in a falling market, and is not a prediction."""
    s = world(13)
    falling = Samples(s.x, s.y - 0.4 * s.sigma, s.sigma, s.ref)
    v = verdict(falling)
    assert v.right > 0.6 and not v.passed and "one_way_better" in v.reasons


def test_later_outcomes_cannot_change_an_earlier_answer() -> None:
    s = world(14, direction=0.4)
    whole = sd.walk_forward(s, Horizon.H4, FEATURES, END, count=3)
    first_end = END - 2 * 90 * DAY_MS
    changed = s.y.copy()
    # everything that ends after the first test period begins, the period itself included
    changed[s.ref + 4 * HOUR_MS > first_end - 90 * DAY_MS] *= -1
    other = sd.walk_forward(Samples(s.x, changed, s.sigma, s.ref), Horizon.H4, FEATURES, END, count=3)
    first = whole.ref < first_end
    assert first.sum() > 1000
    np.testing.assert_array_equal(whole.p[first], other.p[first])
    assert not np.array_equal(whole.p[~first], other.p[~first])


def test_a_saved_model_answers_the_same_and_says_what_moved_it() -> None:
    s = world(15, direction=0.4)
    model, data_from, data_to = sd.final_fit(s, Horizon.H4, FEATURES, END)
    again = sd.SideModel.restore(json.loads(json.dumps(model.dump())))
    p = model.predict(s.x[:300])
    np.testing.assert_array_equal(p, again.predict(s.x[:300]))
    assert ((p > 0) & (p < 1)).all()
    assert data_from == START and data_to + 2 * 4 * HOUR_MS < END
    pushed = model.contributions(s.x[:300])
    assert pushed.shape == (300, 6)
    assert np.abs(pushed[:, 0]).mean() > 3 * np.abs(pushed[:, 1:]).mean()
    assert np.corrcoef(pushed[:, 0], p)[0, 1] > 0.9  # its reasons point where its answer does
    broken = model.dump() | {"weights": [0.0]}
    with pytest.raises(ValueError, match="rusak"):
        sd.SideModel.restore(broken)


def test_missing_inputs_count_as_normal() -> None:
    s = world(16, direction=0.4)
    x = s.x.copy()
    x[:, 5] = np.nan
    model = sd.fit(Samples(x, s.y, s.sigma, s.ref), FEATURES)
    assert np.isfinite(model.predict(x[:50])).all()


def test_the_answer_does_not_depend_on_how_the_rows_are_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    s = world(17, direction=0.4)
    whole = sd.fit(s, FEATURES)
    monkeypatch.setattr(sd, "PIECE", 777)
    np.testing.assert_allclose(sd.fit(s, FEATURES).weights, whole.weights, rtol=1e-8)


def test_too_little_history_is_refused() -> None:
    s = world(18)
    with pytest.raises(TooFewRowsError):
        sd.fit(s.where(np.arange(len(s)) < 500), FEATURES)
    with pytest.raises(TooFewRowsError):
        sd.fit(Samples(s.x, np.abs(s.y), s.sigma, s.ref), FEATURES)  # up every single time


def test_the_bound_counts_times_not_coins() -> None:
    rng = np.random.default_rng(19)
    ref = START + np.arange(40, dtype=np.int64) * 7 * DAY_MS
    y, p = rng.normal(0.001, 0.02, 40), rng.uniform(0.4, 0.6, 40)
    alone = sd.judge(sd.OutOfSample(ref, y, p), Horizon.H4, "spot")
    copied = sd.judge(
        sd.OutOfSample(np.repeat(ref, 50), np.repeat(y, 50), np.repeat(p, 50)), Horizon.H4, "spot"
    )
    assert copied.right == pytest.approx(alone.right) and copied.right_low == pytest.approx(alone.right_low)
    assert "few_cases" in alone.reasons and "few_cases" not in copied.reasons
