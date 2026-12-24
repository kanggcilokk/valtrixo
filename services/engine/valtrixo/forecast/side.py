"""Higher or lower: how likely a price is to end its horizon above the reference price, and how that is
judged.

The quantile model (``model.py``) answers this only through its median, which has to beat "no change" and pay
for a round trip, and it never did. Asked directly, there is a small answer for the next hours. One model per
market and horizon learns from all coins together; it is the average of two: a ridge logistic regression,
which can only add things up, and a few small boosted trees, which also see combinations. The
settings were chosen on test periods up to June 2025 (docs/FORECASTS.md) and are not tuned here.

A prediction is made for every horizon, proven or not. ``judge`` says which is which, from the same
walk-forward as the quantile model, and how often predictions of the same strength were right. Being right a
little more often than not is not the same as earning: ``gain_pct`` is what the called moves were worth on
average, to be held against what a purchase and a sale cost."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import lightgbm as lgb
import numpy as np

from valtrixo.core.timeframes import DAY_MS, HOUR_MS
from valtrixo.forecast.baseline import ROUND_TRIP_COST, Horizon
from valtrixo.forecast.model import (
    BLOCK_DAYS,
    F32,
    F64,
    FOLDS,
    I64,
    MIN_TRAIN_ROWS,
    RESAMPLES,
    Bool,
    Samples,
    TooFewRowsError,
    folds,
    split,
)

SPEC_VERSION = "1"  # raise when inputs, settings or gates change

RIDGE = 0.3  # per row: a pattern has to be there in all of the data to move a weight
CLIP = 4.0  # an input this many standard deviations from normal says no more than one at the edge
STEPS = 10  # of Newton's method; it settles in five or six
PIECE = 20_000  # rows
ROUNDS = 80
PARAMS: dict[str, Any] = {
    "objective": "binary",
    "learning_rate": 0.03,
    "num_leaves": 7,
    "feature_fraction": 0.4,
    "bagging_fraction": 0.5,
    "bagging_freq": 1,
    "lambda_l2": 50.0,
    "max_bin": 63,
    "force_row_wise": True,
    "deterministic": True,
    "seed": 7,
    "verbosity": -1,
}
MIN_LEAF_SHARE, MIN_LEAF = 0.02, 100

MIN_CASES = 300  # predictions, and distinct times among them, before a share is reported
MIN_TIMES = 30
# strength of a prediction: the larger of the two chances
BANDS: tuple[tuple[float, float], ...] = ((0.50, 0.52), (0.52, 0.55), (0.55, 0.60), (0.60, 1.01))


def _sigmoid(v: F64) -> F64:
    return np.asarray(1 / (1 + np.exp(-v)))


@dataclass(frozen=True, slots=True)
class SideModel:
    mean: F64
    spread: F64
    weights: F64  # the constant first
    booster: lgb.Booster

    def predict(self, x: F32) -> F64:
        """The chance of ending higher, one per row."""
        line = _sigmoid(_scaled(x, self.mean, self.spread) @ self.weights[1:] + self.weights[0])
        trees = np.asarray(self.booster.predict(x, num_threads=1), dtype=np.float64)
        return np.asarray((line + trees) / 2)

    def contributions(self, x: F32) -> F64:
        """Per input, how far it pushed the odds up (in log odds), averaged over the two halves."""
        trees = np.asarray(self.booster.predict(x, pred_contrib=True, num_threads=1))[:, :-1]
        return np.asarray((_scaled(x, self.mean, self.spread) * self.weights[1:] + trees) / 2)

    def dump(self) -> dict[str, Any]:
        return {
            "mean": self.mean.tolist(),
            "spread": self.spread.tolist(),
            "weights": self.weights.tolist(),
            "booster": self.booster.model_to_string(),
        }

    @classmethod
    def restore(cls, data: dict[str, Any]) -> SideModel:
        mean, spread, weights = (np.array(data[k], dtype=np.float64) for k in ("mean", "spread", "weights"))
        if len(weights) != len(mean) + 1 or len(spread) != len(mean):
            raise ValueError("model arah rusak")
        return cls(mean, spread, weights, lgb.Booster(model_str=data["booster"]))


def _filled(x: F32) -> F64:
    return np.nan_to_num(np.asarray(x, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)


def _scaled(x: F32, mean: F64, spread: F64) -> F64:
    return np.asarray(np.clip((_filled(x) - mean) / spread, -CLIP, CLIP))


def _ridge(x: F32, up: F64, mean: F64, spread: F64) -> F64:
    """Newton's method. The rows are taken in pieces, so half a million of them fit next to the scanner."""
    size = x.shape[1] + 1
    penalty = np.full(size, RIDGE * len(x))
    penalty[0] *= 4  # the past's own rise or fall is not a pattern to rely on
    w = np.zeros(size)
    for _ in range(STEPS):
        curvature, slope = np.diag(penalty), -penalty * w
        for i in range(0, len(x), PIECE):
            z = _scaled(x[i : i + PIECE], mean, spread)
            a = np.column_stack([np.ones(len(z)), z])
            p = _sigmoid(a @ w)
            curvature += (a * (p * (1 - p) + 1e-9)[:, None]).T @ a
            slope += a.T @ (up[i : i + PIECE] - p)
        w += np.linalg.solve(curvature, slope)
    return w


def fit(train: Samples, features: Sequence[str], *, threads: int = 0) -> SideModel:
    moved = train.where(train.y != 0)
    if len(moved) < MIN_TRAIN_ROWS:
        raise TooFewRowsError(f"{len(moved)} training rows")
    up = (moved.y > 0).astype(np.float64)
    if not 0.05 < up.mean() < 0.95:
        raise TooFewRowsError("prices went one way only")
    column = [(c.mean(), c.std()) for c in (_filled(moved.x[:, i]) for i in range(moved.x.shape[1]))]
    mean, spread = np.array([m for m, _ in column]), np.array([s for _, s in column]) + 1e-9
    weights = _ridge(moved.x, up, mean, spread)
    params = PARAMS | {"min_data_in_leaf": max(MIN_LEAF, int(MIN_LEAF_SHARE * len(moved)))}
    if threads:
        params["num_threads"] = threads
    data = lgb.Dataset(moved.x, label=up, feature_name=list(features), params=params, free_raw_data=True)
    return SideModel(mean, spread, weights, lgb.train(params, data, num_boost_round=ROUNDS))


# ------------------------------------------------------------------------------------------ walk-forward
@dataclass(frozen=True, slots=True)
class OutOfSample:
    """Predictions for periods the model had not seen, with the outcome."""

    ref: I64
    y: F64
    p: F64  # the chance of ending higher


def walk_forward(
    samples: Samples,
    horizon: Horizon,
    features: Sequence[str],
    end: int,
    *,
    count: int = FOLDS,
    threads: int = 0,
    progress: Callable[[str], None] = lambda _t: None,
) -> OutOfSample:
    ref, y, p = [], [], []
    for i, f in enumerate(folds(samples.ref, horizon, end, count)):
        progress(f"uji arah {i + 1}/{count}")
        test = samples.where(f.test & (samples.y != 0))
        if len(test) == 0:
            continue
        try:  # it needs no calibration, so those months are learned from as well
            model = fit(samples.where(f.train | f.calibration), features, threads=threads)
        except TooFewRowsError:
            continue
        ref.append(test.ref)
        y.append(test.y)
        p.append(model.predict(test.x))
    if not ref:
        raise TooFewRowsError("no test period has enough history before it")
    return OutOfSample(np.concatenate(ref), np.concatenate(y), np.concatenate(p))


def final_fit(
    samples: Samples, horizon: Horizon, features: Sequence[str], end: int, *, threads: int = 0
) -> tuple[SideModel, int, int]:
    f = split(samples.ref, horizon, end, end)
    train = samples.where(f.train | f.calibration)
    return fit(train, features, threads=threads), int(train.ref.min()), int(train.ref.max())


# -------------------------------------------------------------------------------------------- judgement
def _low(value: F64, ref: I64, horizon: Horizon) -> float:
    """Lower 95% bound of a mean, from resampling blocks of time: coins move together."""
    block = max(BLOCK_DAYS * DAY_MS, 2 * horizon.spec.hours * HOUR_MS)
    _, group = np.unique(ref // block, return_inverse=True)
    total, n = np.bincount(group, value), np.bincount(group)
    draws = np.random.default_rng(7).integers(0, len(n), (RESAMPLES, len(n)))
    return float(np.quantile(total[draws].sum(axis=1) / n[draws].sum(axis=1), 0.05))


@dataclass(frozen=True, slots=True)
class Band:
    """Predictions of about the same strength, and how often they were right."""

    low: float
    high: float
    cases: int
    times: int
    right: float
    gain_pct: float  # what the called moves were worth on average, before costs


@dataclass(frozen=True, slots=True)
class SideVerdict:
    passed: bool
    reasons: list[str]
    cases: int
    times: int
    test_from: int
    test_to: int
    right: float
    right_low: float
    always_one_way: float
    skill_pct: float  # how much lower the squared error is than that of always saying 50%
    skill_low_pct: float
    halves: list[float]
    gain_pct: float
    cost_pct: float
    bands: list[Band] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def judge(oos: OutOfSample, horizon: Horizon, market: str) -> SideVerdict:
    """All of it must hold: enough cases, right more often than half the time with the lower bound above it,
    more often than always naming the side that turned out commoner, better chances than a flat 50%, and right
    more often than not in both halves of the test."""
    up = oos.y > 0
    called_up = oos.p > 0.5
    right = (called_up == up).astype(np.float64)
    better = 0.25 - (oos.p - up) ** 2
    move = np.where(called_up, 1.0, -1.0) * (np.exp(oos.y) - 1)
    times = np.unique(oos.ref)
    half = times[len(times) // 2]
    halves = [float(right[m].mean()) if m.any() else 0.0 for m in (oos.ref < half, oos.ref >= half)]
    one_way = float(max(up.mean(), 1 - up.mean()))
    right_low, skill_low = _low(right, oos.ref, horizon), _low(better, oos.ref, horizon) / 0.25 * 100

    reasons = []
    if len(right) < MIN_CASES or len(times) < MIN_TIMES:
        reasons.append("few_cases")
    if right_low <= 0.5:
        reasons.append("not_right_enough")
    if right.mean() <= one_way:
        reasons.append("one_way_better")
    if skill_low <= 0:
        reasons.append("chances_not_better")
    if min(halves) <= 0.5:
        reasons.append("one_half_only")

    strength = np.maximum(oos.p, 1 - oos.p)
    bands = []
    for low, high in BANDS:
        m: Bool = (strength >= low) & (strength < high)
        n = len(np.unique(oos.ref[m]))
        if m.sum() >= MIN_CASES and n >= MIN_TIMES:
            bands.append(
                Band(low, high, int(m.sum()), n, float(right[m].mean()), float(move[m].mean()) * 100)
            )
    return SideVerdict(
        passed=not reasons,
        reasons=reasons,
        cases=len(right),
        times=len(times),
        test_from=int(oos.ref.min()),
        test_to=int(oos.ref.max()),
        right=float(right.mean()),
        right_low=right_low,
        always_one_way=one_way,
        skill_pct=float(better.mean()) / 0.25 * 100,
        skill_low_pct=skill_low,
        halves=halves,
        gain_pct=float(move.mean()) * 100,
        cost_pct=(float(np.exp(ROUND_TRIP_COST[market])) - 1) * 100,
        bands=bands,
    )
