"""Versioned entry strategies for short-term spot longs (held up to about two days).

Each strategy is evaluated on closed bars only and vectorised over the 15m entry timeframe. Higher
timeframes are read from the newest bar that had *closed* at each 15m close (``bars.align``), so a decision
at time t never sees data from after t. Changing any rule or parameter means a new version.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import F64, Bars, align, take

ENTRY_TF = Timeframe.M15
REQUIRED_TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
NAN = float("nan")


@dataclass(frozen=True)
class StrategySpec:
    key: str
    name: str
    version: str
    description: str
    rules: tuple[str, ...]
    params: Mapping[str, float]


@dataclass
class SignalSet:
    """Entry decisions and the features behind them, aligned to the 15m bars."""

    open_time: np.ndarray
    entry: np.ndarray  # bool
    conditions: dict[str, np.ndarray] = field(default_factory=dict)  # bool arrays, one per rule
    features: dict[str, F64] = field(default_factory=dict)

    def reasons(self, i: int) -> list[str]:
        f = {k: float(v[i]) for k, v in self.features.items()}
        out: list[str] = []
        if "d1_close" in f:
            out.append(f"1D close {f['d1_close']:.6g} above EMA50 {f['d1_ema50']:.6g}")
        if "h4_ema20" in f:
            out.append(f"4H uptrend: EMA20 {f['h4_ema20']:.6g} above EMA50 {f['h4_ema50']:.6g}")
        if "h1_close" in f:
            out.append(f"1H close {f['h1_close']:.6g} above EMA50 {f['h1_ema50']:.6g}")
        if "rsi" in f:
            out.append(f"15m RSI {f['rsi']:.1f}, volume {f['vol_ratio']:.2f}x its 20-bar average")
        if "btc_h4_close" in f and not np.isnan(f["btc_h4_close"]):
            out.append("BTC 4H above its EMA50 (market not in a downtrend)")
        return out


class Strategy(ABC):
    spec: StrategySpec

    @abstractmethod
    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        """Boolean array per rule; the entry is the AND of all of them."""

    def evaluate(
        self, frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None = None
    ) -> SignalSet:
        missing = [tf.value for tf in REQUIRED_TFS if tf not in frames]
        if missing:
            raise ValueError(f"missing timeframes: {', '.join(missing)}")
        f = context_features(frames, btc)
        conditions = self.rules(f)
        entry = np.ones(len(frames[ENTRY_TF]), dtype=bool)
        for cond in conditions.values():
            entry &= cond
        return SignalSet(frames[ENTRY_TF].open_time, entry, conditions, f)


def context_features(
    frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None
) -> dict[str, F64]:
    m15 = frames[ENTRY_TF]
    t = m15.close_time

    def htf(tf: Timeframe) -> tuple[Bars, np.ndarray]:
        bars = frames[tf]
        return bars, align(bars, t)

    d1, jd = htf(Timeframe.D1)
    h4, j4 = htf(Timeframe.H4)
    h1, j1 = htf(Timeframe.H1)
    f: dict[str, F64] = {
        "close": m15.close,
        "high": m15.high,
        "low": m15.low,
        "ema20": ind.ema(m15.close, 20),
        "rsi": ind.rsi(m15.close, 14),
        "atr": ind.atr(m15.high, m15.low, m15.close, 14),
        "vol_ratio": ind.ratio_to_average(m15.volume, 20),
        "prior_high_48": np.concatenate(([NAN], ind.highest(m15.high, 48)[:-1])),
        "d1_close": take(d1.close, jd),
        "d1_ema50": take(ind.ema(d1.close, 50), jd),
        "h4_close": take(h4.close, j4),
        "h4_ema20": take(ind.ema(h4.close, 20), j4),
        "h4_ema50": take(ind.ema(h4.close, 50), j4),
        "h1_close": take(h1.close, j1),
        "h1_ema50": take(ind.ema(h1.close, 50), j1),
    }
    if btc is not None and Timeframe.H4 in btc:
        b4 = btc[Timeframe.H4]
        jb = align(b4, t)
        f["btc_h4_close"] = take(b4.close, jb)
        f["btc_h4_ema50"] = take(ind.ema(b4.close, 50), jb)
    return f


def _trend_rules(f: dict[str, F64]) -> dict[str, np.ndarray]:
    rules = {
        "daily_uptrend": f["d1_close"] > f["d1_ema50"],
        "h4_uptrend": (f["h4_ema20"] > f["h4_ema50"]) & (f["h4_close"] > f["h4_ema50"]),
        "h1_above_ema50": f["h1_close"] > f["h1_ema50"],
    }
    if "btc_h4_close" in f:
        rules["btc_not_falling"] = f["btc_h4_close"] > f["btc_h4_ema50"]
    return rules


class PullbackV1(Strategy):
    spec = StrategySpec(
        key="pullback",
        name="Trend pullback",
        version="1.0.0",
        description="Buy a dip to the 15m EMA20 inside an established 1D/4H/1H uptrend, once momentum "
        "turns back up.",
        rules=(
            "1D close above EMA50",
            "4H EMA20 above EMA50 and 4H close above EMA50",
            "1H close above EMA50",
            "BTC 4H close above its EMA50",
            "Within the last 6 bars, a 15m low came within 0.3% of the 15m EMA20",
            "15m close back above EMA20",
            "15m RSI dipped below 45 in the last 6 bars and now crosses back above 50",
            "15m volume at least its 20-bar average",
            "Close no more than 1 ATR above EMA20 (no chasing)",
        ),
        params={
            "touch_band": 0.003,
            "lookback": 6,
            "rsi_dip": 45,
            "rsi_trigger": 50,
            "min_volume": 1.0,
            "max_extension_atr": 1.0,
        },
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        n = int(p["lookback"])
        rsi = f["rsi"]
        prev_rsi = np.concatenate(([NAN], rsi[:-1]))
        rules = _trend_rules(f)
        rules |= {
            "touched_ema20": ind.lowest(f["low"], n) <= f["ema20"] * (1 + p["touch_band"]),
            "reclaimed_ema20": f["close"] > f["ema20"],
            "rsi_turned_up": (ind.lowest(rsi, n) < p["rsi_dip"])
            & (rsi >= p["rsi_trigger"])
            & (prev_rsi < p["rsi_trigger"]),
            "volume_ok": f["vol_ratio"] >= p["min_volume"],
            "not_extended": (f["close"] - f["ema20"]) <= p["max_extension_atr"] * f["atr"],
        }
        return rules


class BreakoutV1(Strategy):
    spec = StrategySpec(
        key="breakout",
        name="Range breakout",
        version="1.0.0",
        description="Buy a strong 15m close above the previous 12-hour high on heavy volume, with the higher "
        "timeframes trending up.",
        rules=(
            "1D close above EMA50",
            "4H EMA20 above EMA50 and 4H close above EMA50",
            "1H close above EMA50",
            "BTC 4H close above its EMA50",
            "15m close above the highest high of the previous 48 bars (12 hours)",
            "15m volume at least 1.5x its 20-bar average",
            "Close in the top 30% of the bar's range",
            "Close no more than 2.5 ATR above EMA20",
        ),
        params={"lookback": 48, "min_volume": 1.5, "close_position": 0.7, "max_extension_atr": 2.5},
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        rng = f["high"] - f["low"]
        with np.errstate(divide="ignore", invalid="ignore"):
            position = np.where(rng > 0, (f["close"] - f["low"]) / rng, 0.0)
        rules = _trend_rules(f)
        rules |= {
            "broke_prior_high": f["close"] > f["prior_high_48"],
            "volume_ok": f["vol_ratio"] >= p["min_volume"],
            "strong_close": position >= p["close_position"],
            "not_extended": (f["close"] - f["ema20"]) <= p["max_extension_atr"] * f["atr"],
        }
        return rules


STRATEGIES: dict[str, Strategy] = {s.spec.key: s for s in (PullbackV1(), BreakoutV1())}


def get_strategy(key: str) -> Strategy:
    try:
        return STRATEGIES[key]
    except KeyError as exc:
        raise ValueError(f"unknown strategy {key!r}; available: {', '.join(STRATEGIES)}") from exc
