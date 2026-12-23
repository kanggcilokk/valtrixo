"""The trained forecast model: LightGBM quantile regression with a calibrated range, and how it is judged.

One model per market and horizon learns from all coins together. It predicts the 10%, 50% and 90% quantiles of
the return *divided by the coin's current volatility*, so without any pattern in the data it falls back to
about what the random-walk baseline says. The range is then stretched or shrunk by one factor, measured on
data the trees have not seen, until it holds 80% of outcomes (conformal calibration).

Validation is a walk-forward: for each test period the model is trained only on outcomes that were known well
before the period starts (purge and embargo of one horizon each), calibrated on the months just before it, and
then scored on the period. The settings below were fixed beforehand and are not tuned on test results.

Two separate questions are asked of the out-of-sample forecasts:

- Is the *direction* any good? The model's median must beat "no change", and the forecasts that claim a
  direction must be right more often than always naming the commoner direction.
- Is the *forecast as published* better than the baseline? When the direction fails, the published median is
  "no change" and only the range comes from the model.

Both need an improvement whose lower 95% bound is above zero, from resampling whole blocks of time: coins move
together, so thousands of forecasts in one week are far fewer independent results. The published forecast must
also be better by an amount that matters.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from typing import Any

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray

from valtrixo.core.timeframes import DAY_MS, HOUR_MS
from valtrixo.forecast.baseline import QUANTILES, ROUND_TRIP_COST, VOL_SHARE, Z80, Horizon

F64 = NDArray[np.float64]
F32 = NDArray[np.float32]
I64 = NDArray[np.int64]
Bool = NDArray[np.bool_]

SPEC_VERSION = (
    "1"  # raise when features, settings or gates change: results before and after are not comparable
)

ROUNDS = 150
PARAMS: dict[str, Any] = {
    "objective": "quantile",
    "learning_rate": 0.05,
    "num_leaves": 15,
    "feature_fraction": 0.5,
    "bagging_fraction": 0.5,
    "bagging_freq": 1,
    "lambda_l2": 10.0,
    "max_bin": 63,
    "force_row_wise": True,
    "deterministic": True,
    "seed": 7,
    "verbosity": -1,
}
MIN_LEAF_SHARE = 0.005  # a leaf holds at least this share of the training rows ...
MIN_LEAF = 50  # ... and never fewer than this

CALIBRATION_DAYS = 90
TEST_DAYS = 90
FOLDS = 6
MIN_TRAIN_ROWS = 2000
MIN_CALIBRATION_ROWS = 300
SCALE_LIMITS = (0.5, 2.0)  # the calibration factor is not allowed to rescue a broken model

MIN_FORECASTS = 300  # out-of-sample forecasts, the owner's minimum
MIN_TIMES = 30  # distinct reference times
MIN_SKILL_PCT = 0.5  # a smaller improvement can be real and still make no difference to anyone
COVERAGE_LIMITS = (0.74, 0.86)  # of an 80% range
BLOCK_DAYS = 7
RESAMPLES = 2000


@dataclass(frozen=True, slots=True)
class Samples:
    """Training rows of one market and horizon, any order."""

    x: F32
    y: F64  # log return over the horizon
    sigma: F64  # the baseline's volatility over the horizon, known at the reference time
    ref: I64  # reference time, ms

    def __len__(self) -> int:
        return len(self.y)

    def where(self, mask: Bool) -> Samples:
        return Samples(self.x[mask], self.y[mask], self.sigma[mask], self.ref[mask])


class TooFewRowsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class QuantileModel:
    """Three boosters and the calibration factors, everything needed to issue a forecast."""

    boosters: tuple[lgb.Booster, lgb.Booster, lgb.Booster]
    scale_centered: float  # range factor around the model's own median
    scale_flat: float  # range factor around "no change"

    def raw(self, x: F32) -> F64:
        """Sorted quantiles in units of volatility, one row per input row, before calibration."""
        q = np.stack([np.asarray(b.predict(x, num_threads=1)) for b in self.boosters], axis=1)
        return np.sort(q, axis=1)

    def predict(self, x: F32, sigma: F64, *, directional: bool) -> F64:
        """q10, q50, q90 as log returns. Without a proven direction the median is "no change"."""
        return publish(
            self.raw(x), sigma, self.scale_centered if directional else self.scale_flat, directional
        )

    def contributions(self, x: F32) -> F64:
        """Per feature, how far it moved the median (in units of volatility)."""
        out = np.asarray(self.boosters[1].predict(x, pred_contrib=True, num_threads=1))
        return out[:, :-1]  # the last column is the average forecast

    def dump(self) -> dict[str, Any]:
        return {
            "boosters": [b.model_to_string() for b in self.boosters],
            "scale_centered": self.scale_centered,
            "scale_flat": self.scale_flat,
        }

    @classmethod
    def restore(cls, data: dict[str, Any]) -> QuantileModel:
        low, mid, high = (lgb.Booster(model_str=s) for s in data["boosters"])
        return cls((low, mid, high), float(data["scale_centered"]), float(data["scale_flat"]))


SPREAD_FLOOR = 0.05  # in units of volatility: a range edge is never closer to the median than this


def _around(raw: F64, directional: bool) -> tuple[F64, F64, F64]:
    """Median and the distances down and up, in units of volatility."""
    mid = raw[:, 1] if directional else np.zeros(len(raw))
    return mid, np.maximum(mid - raw[:, 0], SPREAD_FLOOR), np.maximum(raw[:, 2] - mid, SPREAD_FLOOR)


def publish(raw: F64, sigma: F64, scale: float, directional: bool) -> F64:
    mid, down, up = _around(raw, directional)
    return np.asarray(np.stack([mid - scale * down, mid, mid + scale * up], axis=1) * sigma[:, None])


def range_factor(raw: F64, z: F64, directional: bool) -> float:
    """The factor with which 80% of the calibration outcomes fall inside the range."""
    mid, down, up = _around(raw, directional)
    needed = np.where(z >= mid, (z - mid) / up, (mid - z) / down)
    share = QUANTILES[2] - QUANTILES[0]
    level = min(1.0, math.ceil((len(z) + 1) * share) / len(z))
    return float(np.clip(np.quantile(needed, level, method="higher"), *SCALE_LIMITS))


def fit(
    train: Samples, calibration: Samples, features: tuple[str, ...], *, threads: int = 0
) -> QuantileModel:
    if len(train) < MIN_TRAIN_ROWS or len(calibration) < MIN_CALIBRATION_ROWS:
        raise TooFewRowsError(f"{len(train)} training and {len(calibration)} calibration rows")
    params = PARAMS | {"min_data_in_leaf": max(MIN_LEAF, int(MIN_LEAF_SHARE * len(train)))}
    if threads:
        params["num_threads"] = threads
    data = lgb.Dataset(
        train.x,
        label=(train.y / train.sigma).astype(np.float32),
        feature_name=list(features),
        params=params,
        free_raw_data=True,
    )
    low, mid, high = (lgb.train(params | {"alpha": q}, data, num_boost_round=ROUNDS) for q in QUANTILES)
    draft = QuantileModel((low, mid, high), 1.0, 1.0)
    raw, z = draft.raw(calibration.x), calibration.y / calibration.sigma
    return QuantileModel(draft.boosters, range_factor(raw, z, True), range_factor(raw, z, False))


# ------------------------------------------------------------------------------------------ walk-forward
@dataclass(frozen=True, slots=True)
class Fold:
    train: Bool
    calibration: Bool
    test: Bool
    test_from: int
    test_to: int


def split(ref: I64, horizon: Horizon, test_from: int, test_to: int) -> Fold:
    """Rows for one test period. An outcome is known one horizon after its reference time (purge); one more
    horizon is left out on top (embargo)."""
    gap = 2 * horizon.spec.hours * HOUR_MS
    calibration_from = test_from - gap - CALIBRATION_DAYS * DAY_MS
    return Fold(
        train=ref < calibration_from - gap,
        calibration=(ref >= calibration_from) & (ref < test_from - gap),
        test=(ref >= test_from) & (ref < test_to),
        test_from=test_from,
        test_to=test_to,
    )


def folds(ref: I64, horizon: Horizon, end: int, count: int = FOLDS) -> Iterator[Fold]:
    """The last ``count`` periods of ``TEST_DAYS`` before ``end``, oldest first."""
    for i in range(count, 0, -1):
        test_from = end - i * TEST_DAYS * DAY_MS
        yield split(ref, horizon, test_from, test_from + TEST_DAYS * DAY_MS)


@dataclass(frozen=True, slots=True)
class OutOfSample:
    """Forecasts for periods the model had not seen, with the outcome."""

    ref: I64
    y: F64
    sigma: F64
    centered: F64  # quantiles around the model's median
    flat: F64  # quantiles around "no change"
    fold: NDArray[np.int32]


def walk_forward(
    samples: Samples,
    horizon: Horizon,
    features: tuple[str, ...],
    end: int,
    *,
    count: int = FOLDS,
    threads: int = 0,
    progress: Callable[[str], None] = lambda _t: None,
) -> OutOfSample:
    parts: list[OutOfSample] = []
    for i, f in enumerate(folds(samples.ref, horizon, end, count)):
        progress(f"uji {i + 1}/{count}")
        test = samples.where(f.test)
        if len(test) == 0:
            continue
        try:
            model = fit(samples.where(f.train), samples.where(f.calibration), features, threads=threads)
        except TooFewRowsError:
            continue  # not enough history before this period
        raw = model.raw(test.x)
        parts.append(
            OutOfSample(
                test.ref,
                test.y,
                test.sigma,
                publish(raw, test.sigma, model.scale_centered, True),
                publish(raw, test.sigma, model.scale_flat, False),
                np.full(len(test), i, dtype=np.int32),
            )
        )
    if not parts:
        raise TooFewRowsError("no test period has enough history before it")
    return OutOfSample(
        *(
            np.concatenate([getattr(p, name) for p in parts])
            for name in ("ref", "y", "sigma", "centered", "flat", "fold")
        )
    )


# -------------------------------------------------------------------------------------------- judgement
def pinball(q: F64, y: F64) -> F64:
    """Mean pinball loss over the three quantiles, per forecast; same measure as baseline.score."""
    levels = np.array(QUANTILES)
    diff = y[:, None] - q
    return np.asarray(np.maximum(levels * diff, (levels - 1) * diff).mean(axis=1))


@dataclass(frozen=True, slots=True)
class Skill:
    pct: float  # how much lower the loss is than the baseline's
    low_pct: float  # lower 95% bound


def skill(loss: F64, base: F64, ref: I64, horizon: Horizon, seed: int = 7) -> Skill:
    """Improvement over the baseline on the same forecasts, with a bound from resampling blocks of time."""
    block = max(BLOCK_DAYS * DAY_MS, 2 * horizon.spec.hours * HOUR_MS)
    _, group = np.unique(ref // block, return_inverse=True)
    own_sum, base_sum = np.bincount(group, loss), np.bincount(group, base)
    pct = (1 - own_sum.sum() / base_sum.sum()) * 100
    draws = np.random.default_rng(seed).integers(0, len(own_sum), (RESAMPLES, len(own_sum)))
    sampled = (1 - own_sum[draws].sum(axis=1) / base_sum[draws].sum(axis=1)) * 100
    return Skill(float(pct), float(np.quantile(sampled, 0.05)))


@dataclass(frozen=True, slots=True)
class Verdict:
    """Out-of-sample results of one model. ``reasons`` says why it is not used, in codes."""

    passed: bool
    direction_passed: bool
    reasons: list[str]
    direction_reasons: list[str]
    forecasts: int
    times: int
    test_from: int
    test_to: int
    skill_pct: float
    skill_low_pct: float
    coverage: float
    base_coverage: float
    median_skill_pct: float
    median_skill_low_pct: float
    claims: int
    claim_times: int
    direction_accuracy: float | None
    always_one_way: float | None
    folds: list[dict[str, float]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def baseline_quantiles(sigma: F64) -> F64:
    return np.stack([-Z80 * sigma, np.zeros(len(sigma)), Z80 * sigma], axis=1)


def judge(oos: OutOfSample, horizon: Horizon, market: str) -> Verdict:
    base_q = baseline_quantiles(oos.sigma)
    times = len(np.unique(oos.ref))
    enough = len(oos.y) >= MIN_FORECASTS and times >= MIN_TIMES

    # direction
    mid = oos.centered[:, 1]
    median = skill(np.abs(oos.y - mid), np.abs(oos.y), oos.ref, horizon)
    claim = np.abs(mid) > np.maximum(ROUND_TRIP_COST[market], VOL_SHARE * oos.sigma)
    claims, claim_times = int(claim.sum()), len(np.unique(oos.ref[claim]))
    accuracy = one_way = None
    if claims:
        moved = oos.y[claim]
        accuracy = float((np.sign(mid[claim]) == np.sign(moved)).mean())
        one_way = float(max((moved > 0).mean(), (moved < 0).mean()))
    why_not: list[str] = []
    if not enough:
        why_not.append("few_forecasts")
    if median.low_pct <= 0:
        why_not.append("median_not_better")
    if claims < MIN_FORECASTS or claim_times < MIN_TIMES:
        why_not.append("few_claims")
    elif accuracy is not None and one_way is not None and accuracy <= max(one_way, 0.5):
        why_not.append("claims_not_better")

    # the forecast as it would be published: with the direction if that is proven, else around "no change"
    base_loss = pinball(base_q, oos.y)
    base_inside = (oos.y >= base_q[:, 0]) & (oos.y <= base_q[:, 2])
    directional = not why_not
    while True:
        published = oos.centered if directional else oos.flat
        own_loss = pinball(published, oos.y)
        total = skill(own_loss, base_loss, oos.ref, horizon)
        inside = (oos.y >= published[:, 0]) & (oos.y <= published[:, 2])
        coverage = float(inside.mean())
        reasons: list[str] = []
        if not enough:
            reasons.append("few_forecasts")
        if total.low_pct <= 0 or total.pct < MIN_SKILL_PCT:
            reasons.append("not_better")
        if not COVERAGE_LIMITS[0] <= coverage <= COVERAGE_LIMITS[1]:
            reasons.append("coverage")
        if not (directional and reasons):
            break
        directional = False
        why_not.append("forecast_failed")
    per_fold = []
    for i in np.unique(oos.fold):
        m = oos.fold == i
        per_fold.append(
            {
                "from": float(oos.ref[m].min()),
                "to": float(oos.ref[m].max()),
                "forecasts": float(m.sum()),
                "skill_pct": float((1 - own_loss[m].sum() / base_loss[m].sum()) * 100),
                "coverage": float(inside[m].mean()),
                "median_skill_pct": float((1 - np.abs(oos.y - mid)[m].sum() / np.abs(oos.y)[m].sum()) * 100),
            }
        )
    return Verdict(
        passed=not reasons,
        direction_passed=directional,
        reasons=reasons,
        direction_reasons=why_not,
        forecasts=len(oos.y),
        times=times,
        test_from=int(oos.ref.min()),
        test_to=int(oos.ref.max()),
        skill_pct=total.pct,
        skill_low_pct=total.low_pct,
        coverage=coverage,
        base_coverage=float(base_inside.mean()),
        median_skill_pct=median.pct,
        median_skill_low_pct=median.low_pct,
        claims=claims,
        claim_times=claim_times,
        direction_accuracy=accuracy,
        always_one_way=one_way,
        folds=per_fold,
    )


def final_fit(
    samples: Samples, horizon: Horizon, features: tuple[str, ...], end: int, *, threads: int = 0
) -> tuple[QuantileModel, int, int]:
    """The model to use from ``end`` on, built exactly like one walk-forward fold. Also returns the first and
    last reference time it learned from."""
    f = split(samples.ref, horizon, end, end)
    train, calibration = samples.where(f.train), samples.where(f.calibration)
    model = fit(train, calibration, features, threads=threads)
    return model, int(train.ref.min()), int(calibration.ref.max())
