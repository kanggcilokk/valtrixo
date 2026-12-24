"""Baseline forecasts for 1H, 4H, 24H, 3D and 7D, and how a forecast is scored. Pure functions.

A forecast is a distribution of the log return from the reference price to the end of the horizon, given as
its 10%, 50% and 90% quantiles. Everything is computed from candles that had closed at the reference time.

Two baselines, which any later model has to beat (docs/FORECASTS.md):

- ``random_walk``: the median is "no change"; the 80% range comes from exponentially weighted volatility of
  hourly returns, scaled by the square root of the horizon. It never claims a direction.
- ``momentum``: same range width, with the median shifted towards the return of the last horizon-long window.
  It is the simplest directional guess there is.

Neither is a trading signal, and neither is shown as having an edge.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np

from valtrixo.core.timeframes import HOUR_MS, MINUTE_MS, Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.indicators import ema, rsi

VERSION = "1"
Z80 = 1.2815515655446004  # the 90% quantile of a standard normal: +/- Z80 sigma covers 80%
QUANTILES = (0.1, 0.5, 0.9)
HISTORY_BARS = 1000  # hourly candles read per forecast
MIN_RETURNS = 336  # two weeks of hourly returns
MAX_GAP_SHARE = 0.05  # refuse a series that misses more of its hours than this
VOL_SHARE = 0.25  # a direction needs a median of at least this share of the horizon's volatility ...
ROUND_TRIP_COST = {"spot": 0.003, "futures": 0.002}  # ... and more than a round trip costs (log return)
MOMENTUM_PULL = 0.5  # the momentum median is at most this many sigmas
CROWDED_FUNDING = 0.0005  # per settlement; beyond it one side of the futures market is crowded


class Horizon(StrEnum):
    H1 = "1H"
    H4 = "4H"
    H24 = "24H"
    D3 = "3D"
    D7 = "7D"

    @property
    def spec(self) -> HorizonSpec:
        return SPECS[self]


@dataclass(frozen=True, slots=True)
class HorizonSpec:
    hours: int
    every_hours: int  # a new forecast at reference times divisible by this (UTC)
    half_life_hours: int  # of the volatility weights: short horizons react faster
    max_delay_ms: int  # later than this after the reference time, no forecast is issued


SPECS: dict[Horizon, HorizonSpec] = {
    Horizon.H1: HorizonSpec(1, 1, 24, 15 * MINUTE_MS),
    Horizon.H4: HorizonSpec(4, 1, 36, 45 * MINUTE_MS),
    Horizon.H24: HorizonSpec(24, 4, 72, HOUR_MS),
    Horizon.D3: HorizonSpec(72, 12, 168, HOUR_MS),
    Horizon.D7: HorizonSpec(168, 24, 336, HOUR_MS),
}


class Direction(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


class Uncertainty(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class Regime(StrEnum):
    UP = "trend_up"
    DOWN = "trend_down"
    SIDEWAYS = "sideways"
    VOLATILE = "volatile"


BASELINES = ("random_walk", "momentum")
TRAINED = "lightgbm"  # key of the trained models (forecast/model.py) in the registry
SIDE = "side"  # key of the models that say higher or lower (forecast/side.py)


@dataclass(frozen=True, slots=True)
class Quantiles:
    model: str
    q10: float
    q50: float
    q90: float
    direction: Direction


@dataclass(frozen=True, slots=True)
class Context:
    """What is known at the reference time besides the quantiles."""

    sigma_1h: dict[Horizon, float]  # weighted hourly volatility per horizon
    normal_sigma_1h: float  # plain hourly volatility over the whole window
    trailing: dict[Horizon, float]  # log return of the last horizon-long window
    regime: Regime | None
    evidence: list[dict[str, float | str]] = field(default_factory=list)


class NotEnoughHistoryError(ValueError):
    """Too few or too patchy hourly candles for a range."""


def due_horizons(reference_ms: int, now_ms: int) -> list[Horizon]:
    """Horizons to forecast at ``reference_ms`` (a full hour) that are not too late at ``now_ms``."""
    if reference_ms % HOUR_MS:
        raise ValueError("reference time must be a full hour")
    return [
        h
        for h, s in SPECS.items()
        if reference_ms % (s.every_hours * HOUR_MS) == 0 and now_ms - reference_ms <= s.max_delay_ms
    ]


def _hourly_returns(h1: Bars) -> tuple[np.ndarray, np.ndarray]:
    """Log returns between consecutive hours only, and each one's age in hours (0 = newest)."""
    step = np.diff(h1.open_time)
    keep = step == HOUR_MS
    returns = np.diff(np.log(h1.close))[keep]
    age = (h1.open_time[-1] - h1.open_time[1:][keep]) / HOUR_MS
    return returns, age


def _regime(d1: Bars, vol_ratio: float) -> Regime | None:
    if vol_ratio >= 1.5:
        return Regime.VOLATILE
    if len(d1) < 60:
        return None
    fast, slow = float(ema(d1.close, 20)[-1]), float(ema(d1.close, 50)[-1])
    close = float(d1.close[-1])
    if close > slow and fast > slow:
        return Regime.UP
    if close < slow and fast < slow:
        return Regime.DOWN
    return Regime.SIDEWAYS


def _evidence(
    frames: Mapping[Timeframe, Bars], btc_d1: Bars | None, funding_rate: float | None
) -> list[dict[str, float | str]]:
    """Plain facts and which way each one leans. They describe the market; they do not move the quantiles."""
    out: list[dict[str, float | str]] = []

    def add(code: str, up: bool, value: float) -> None:
        out.append({"code": code, "lean": "up" if up else "down", "value": round(value, 4)})

    d1, h4 = frames[Timeframe.D1], frames[Timeframe.H4]
    if len(d1) >= 200:
        gap = float(d1.close[-1] / ema(d1.close, 200)[-1] - 1)
        add("d1_vs_ema200", gap > 0, gap * 100)
    if len(h4) >= 60:
        spread = float(ema(h4.close, 20)[-1] / ema(h4.close, 50)[-1] - 1)
        add("h4_ema20_vs_ema50", spread > 0, spread * 100)
        strength = float(rsi(h4.close)[-1])
        if strength >= 70:
            add("h4_rsi_high", False, strength)
        elif strength <= 30:
            add("h4_rsi_low", True, strength)
    if btc_d1 is not None and len(btc_d1) >= 200:
        gap = float(btc_d1.close[-1] / ema(btc_d1.close, 200)[-1] - 1)
        add("btc_d1_vs_ema200", gap > 0, gap * 100)
    if funding_rate is not None and abs(funding_rate) >= CROWDED_FUNDING:
        add("funding_crowded", funding_rate < 0, funding_rate * 100)
    return out


def build_context(
    frames: Mapping[Timeframe, Bars],
    reference_ms: int,
    *,
    btc_d1: Bars | None = None,
    funding_rate: float | None = None,
) -> Context:
    """Everything the baselines need, from candles that had closed at ``reference_ms``. Later candles in
    ``frames`` are cut off first, so they cannot change the result."""
    known = {tf: b.until(reference_ms - 1) for tf, b in frames.items()}
    h1 = known[Timeframe.H1]
    if len(h1) < MIN_RETURNS + 1:
        raise NotEnoughHistoryError(f"{len(h1)} hourly candles, {MIN_RETURNS + 1} needed")
    if int(h1.open_time[-1]) != reference_ms - HOUR_MS:
        raise NotEnoughHistoryError("the last hourly candle is not the one closing at the reference time")
    returns, age = _hourly_returns(h1)
    hours = (int(h1.open_time[-1]) - int(h1.open_time[0])) / HOUR_MS
    if len(returns) < MIN_RETURNS or 1 - len(returns) / hours > MAX_GAP_SHARE:
        raise NotEnoughHistoryError(f"{len(returns)} usable hourly returns over {hours:.0f} hours")
    squared = returns**2
    normal = math.sqrt(float(squared.mean()))
    if normal <= 0:
        raise NotEnoughHistoryError("the price has not moved")
    sigma: dict[Horizon, float] = {}
    trailing: dict[Horizon, float] = {}
    for h, s in SPECS.items():
        weights = 0.5 ** (age / s.half_life_hours)
        sigma[h] = math.sqrt(float((squared * weights).sum() / weights.sum()))
        since = int(np.searchsorted(h1.close_time, reference_ms - 1 - s.hours * HOUR_MS, side="right")) - 1
        trailing[h] = math.log(float(h1.close[-1]) / float(h1.close[max(since, 0)]))
    btc = btc_d1.until(reference_ms - 1) if btc_d1 is not None else None
    return Context(
        sigma_1h=sigma,
        normal_sigma_1h=normal,
        trailing=trailing,
        regime=_regime(known[Timeframe.D1], sigma[Horizon.H24] / normal),
        evidence=_evidence(known, btc, funding_rate),
    )


def threshold(market: str, sigma: float) -> float:
    """The smallest median (log return) that counts as a direction."""
    return max(ROUND_TRIP_COST[market], VOL_SHARE * sigma)


def direction_of(q50: float, market: str, sigma: float) -> Direction:
    limit = threshold(market, sigma)
    if q50 > limit:
        return Direction.BULLISH
    if q50 < -limit:
        return Direction.BEARISH
    return Direction.NEUTRAL


def forecast(model: str, ctx: Context, horizon: Horizon, market: str) -> Quantiles:
    sigma = max(ctx.sigma_1h[horizon], 1e-9) * math.sqrt(horizon.spec.hours)
    if model == "random_walk":
        median = 0.0
    elif model == "momentum":
        median = MOMENTUM_PULL * sigma * math.tanh(ctx.trailing[horizon] / sigma)
    else:
        raise ValueError(f"unknown baseline {model}")
    return Quantiles(
        model, median - Z80 * sigma, median, median + Z80 * sigma, direction_of(median, market, sigma)
    )


def uncertainty(ctx: Context, horizon: Horizon) -> Uncertainty:
    """The range compared with the coin's own normal: how unsettled it is now, not how risky the coin is."""
    ratio = ctx.sigma_1h[horizon] / ctx.normal_sigma_1h
    return Uncertainty.HIGH if ratio >= 1.25 else Uncertainty.LOW if ratio <= 0.8 else Uncertainty.NORMAL


# --------------------------------------------------------------------------------------------- scoring
@dataclass(frozen=True, slots=True)
class Score:
    in_range: bool
    direction_correct: bool | None  # None for NEUTRAL: no direction was claimed
    abs_error: float
    pinball: float  # mean over the three quantiles; lower is better, and it rewards an honest range


def pinball_loss(quantile: float, predicted: float, actual: float) -> float:
    diff = actual - predicted
    return max(quantile * diff, (quantile - 1) * diff)


def score(q10: float, q50: float, q90: float, direction: str, actual: float) -> Score:
    """Compare a forecast with the log return that happened."""
    correct: bool | None = None
    if direction == Direction.BULLISH:
        correct = actual > 0
    elif direction == Direction.BEARISH:
        correct = actual < 0
    losses = [pinball_loss(q, p, actual) for q, p in zip(QUANTILES, (q10, q50, q90), strict=True)]
    return Score(q10 <= actual <= q90, correct, abs(actual - q50), sum(losses) / len(losses))
