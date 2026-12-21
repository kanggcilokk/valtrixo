"""Versioned entry strategies for short-term trades (held up to about two days): longs for Spot or futures,
and shorts (``side="short"``) for USDT-M futures only.

Strategies decide on closed bars of their entry timeframe (15m or 1H). Higher timeframes are read from the
newest bar that had *closed* at each decision time (``bars.align``), so a decision at time t never sees data
from after t. 1H decisions are placed on the 15m bar that closes at the same moment, so every strategy is
simulated on the same 15m bars (entry at the next 15m open). Changing any rule or parameter means a new
version.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals import candles
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import F64, Bars, align, take

ENTRY_TF = Timeframe.M15  # simulation timeframe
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
    entry_timeframe: Timeframe = Timeframe.M15
    default_preset: str = "standard"
    side: str = "long"  # "short" strategies need the futures market
    default_grid: Mapping[str, Any] | None = None  # exit plans to try by default (backtest form)

    @property
    def sign(self) -> int:
        return 1 if self.side == "long" else -1


@dataclass
class SignalSet:
    """Entry decisions and the features behind them, aligned to the 15m bars."""

    open_time: np.ndarray
    entry: np.ndarray  # bool
    conditions: dict[str, np.ndarray] = field(default_factory=dict)  # bool arrays, one per rule
    features: dict[str, F64] = field(default_factory=dict)
    entry_label: str = "15m"
    side: int = 1  # +1 long, -1 short

    def reasons(self, i: int) -> list[str]:
        if self.side < 0:
            return self._short_reasons(i)
        f = {k: float(v[i]) for k, v in self.features.items()}
        out: list[str] = []
        tf = self.entry_label
        if "pattern" in f and f["pattern"] > 0:
            out.append(
                f"{tf} {candles.PATTERN_NAMES.get(int(f['pattern']), 'pattern')} (low {f['pattern_low']:.6g})"
            )
        if "d1_close" in f and f["d1_close"] > f.get("d1_ema50", float("inf")):
            out.append(f"1D close {f['d1_close']:.6g} above EMA50 {f['d1_ema50']:.6g}")
        if "h4_ema20" in f and f["h4_ema20"] > f.get("h4_ema50", float("inf")):
            out.append(f"4H uptrend: EMA20 {f['h4_ema20']:.6g} above EMA50 {f['h4_ema50']:.6g}")
        if "h1_close" in f and f["h1_close"] > f.get("h1_ema50", float("inf")):
            out.append(f"1H close {f['h1_close']:.6g} above EMA50 {f['h1_ema50']:.6g}")
        if "rsi2" in f:
            out.append(
                f"{tf} RSI(2) {f['rsi2']:.1f}, close {f['close']:.6g} under the lower Bollinger band "
                f"{f['bb_lower']:.6g}"
            )
        if "rsi" in f and "vol_ratio" in f:
            out.append(f"{tf} RSI {f['rsi']:.1f}, volume {f['vol_ratio']:.2f}x its 20-bar average")
        if "breakout_level" in f:
            out.append(
                f"{tf} close {f['close']:.6g} above the {f['breakout_n']:.0f}-bar high "
                f"{f['breakout_level']:.6g}"
            )
        if "btc_h4_close" in f and f["btc_h4_close"] > f.get("btc_h4_ema50", float("inf")):
            out.append("BTC 4H above its EMA50 (market not in a downtrend)")
        return out

    def _short_reasons(self, i: int) -> list[str]:
        f = {k: float(v[i]) for k, v in self.features.items()}
        out: list[str] = []
        tf = self.entry_label
        inf = float("inf")
        if "d1_close" in f and f["d1_close"] < f.get("d1_ema50", -inf):
            out.append(f"1D close {f['d1_close']:.6g} below EMA50 {f['d1_ema50']:.6g}")
        if "h4_ema20" in f and f["h4_ema20"] < f.get("h4_ema50", -inf):
            out.append(f"4H downtrend: EMA20 {f['h4_ema20']:.6g} below EMA50 {f['h4_ema50']:.6g}")
        if "h1_close" in f and f["h1_close"] < f.get("h1_ema50", -inf):
            out.append(f"1H close {f['h1_close']:.6g} below EMA50 {f['h1_ema50']:.6g}")
        if "rsi2" in f and "bb_upper" in f:
            out.append(
                f"{tf} RSI(2) {f['rsi2']:.1f}, close {f['close']:.6g} above the upper Bollinger band "
                f"{f['bb_upper']:.6g}"
            )
        elif "breakout_level" in f:
            out.append(
                f"{tf} close {f['close']:.6g} below the {f['breakout_n']:.0f}-bar low "
                f"{f['breakout_level']:.6g}"
            )
        elif "rsi" in f and "vol_ratio" in f:
            out.append(f"{tf} RSI {f['rsi']:.1f}, volume {f['vol_ratio']:.2f}x its 20-bar average")
        if "btc_h4_close" in f and f["btc_h4_close"] < f.get("btc_h4_ema50", -inf):
            out.append("BTC 4H below its EMA50 (market not rising)")
        return out


class Strategy(ABC):
    spec: StrategySpec

    @abstractmethod
    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        """Boolean array per rule; the entry is the AND of all of them."""

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:  # noqa: B027 - optional hook
        """Add strategy-specific features computed on the entry bars (optional)."""

    def evaluate(
        self, frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None = None
    ) -> SignalSet:
        missing = [tf.value for tf in REQUIRED_TFS if tf not in frames]
        if missing:
            raise ValueError(f"missing timeframes: {', '.join(missing)}")
        etf = self.spec.entry_timeframe
        entry_bars = frames[etf]
        f = context_features(frames, btc, etf)
        self.extra_features(entry_bars, f)
        conditions = self.rules(f)
        entry = np.ones(len(entry_bars), dtype=bool)
        for cond in conditions.values():
            entry &= cond
        if etf is ENTRY_TF:
            return SignalSet(entry_bars.open_time, entry, conditions, f, etf.value, self.spec.sign)
        out = project(entry_bars, frames[ENTRY_TF], entry, conditions, f, etf.value)
        out.side = self.spec.sign
        return out


def project(
    src: Bars, m15: Bars, entry: np.ndarray, conditions: dict[str, np.ndarray], f: dict[str, F64], label: str
) -> SignalSet:
    """Place decisions made on ``src`` bars on the 15m bar that closes at the same moment."""
    idx = align(src, m15.close_time)  # newest src bar closed by each 15m close
    same_close = np.zeros(len(m15), dtype=bool)
    ok = idx >= 0
    same_close[ok] = src.close_time[idx[ok]] == m15.close_time[ok]

    def bool_at(a: np.ndarray) -> np.ndarray:
        out = np.zeros(len(m15), dtype=bool)
        out[ok] = a[idx[ok]]
        return out & same_close

    return SignalSet(
        m15.open_time,
        bool_at(entry),
        {k: bool_at(v) for k, v in conditions.items()},
        {k: take(v, idx) for k, v in f.items()},
        label,
    )


def context_features(
    frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None, entry_tf: Timeframe = ENTRY_TF
) -> dict[str, F64]:
    eb = frames[entry_tf]
    t = eb.close_time

    def htf(tf: Timeframe) -> tuple[Bars, np.ndarray]:
        bars = frames[tf]
        return bars, align(bars, t)

    d1, jd = htf(Timeframe.D1)
    h4, j4 = htf(Timeframe.H4)
    h1, j1 = htf(Timeframe.H1)
    f: dict[str, F64] = {
        "open": eb.open,
        "close": eb.close,
        "high": eb.high,
        "low": eb.low,
        "ema20": ind.ema(eb.close, 20),
        "rsi": ind.rsi(eb.close, 14),
        "atr": ind.atr(eb.high, eb.low, eb.close, 14),
        "vol_ratio": ind.ratio_to_average(eb.volume, 20),
        "prior_high_48": np.concatenate(([NAN], ind.highest(eb.high, 48)[:-1])),
        "structure_stop": ind.lowest(eb.low, 6),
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


def _touched(low: F64, level: F64, band: float, bars: int) -> np.ndarray:
    """A low came within ``band`` above ``level`` in the last ``bars`` bars."""
    with np.errstate(invalid="ignore"):
        hit = (low <= level * (1 + band)).astype(np.float64)
    hit[np.isnan(level)] = 0.0
    return ind.highest(hit, bars) > 0


class PullbackH1V1(Strategy):
    spec = StrategySpec(
        key="pullback_1h",
        name="Trend pullback (1H)",
        version="1.0.0",
        description="Buy a 1H dip to EMA20 inside a 1D/4H uptrend once 1H momentum turns back up. "
        "Larger moves than on 15m, so costs weigh less; the stop follows volatility (ATR).",
        rules=(
            "1D close above EMA50",
            "4H EMA20 above EMA50 and 4H close above EMA50",
            "1H close above EMA50",
            "BTC 4H close above its EMA50",
            "Within the last 3 bars, a 1H low came within 0.3% of the 1H EMA20",
            "1H close back above EMA20",
            "1H RSI dipped below 45 in the last 6 bars and now crosses back above 50",
            "1H volume at least its 20-bar average",
        ),
        params={
            "touch_band": 0.003,
            "touch_bars": 3,
            "lookback": 6,
            "rsi_dip": 45,
            "rsi_trigger": 50,
            "min_volume": 1.0,
        },
        entry_timeframe=Timeframe.H1,
        default_preset="atr",
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        rsi = f["rsi"]
        prev_rsi = np.concatenate(([NAN], rsi[:-1]))
        rules = _trend_rules(f)
        rules |= {
            "touched_ema20": _touched(f["low"], f["ema20"], p["touch_band"], int(p["touch_bars"])),
            "reclaimed_ema20": f["close"] > f["ema20"],
            "rsi_turned_up": (ind.lowest(rsi, int(p["lookback"])) < p["rsi_dip"])
            & (rsi >= p["rsi_trigger"])
            & (prev_rsi < p["rsi_trigger"]),
            "volume_ok": f["vol_ratio"] >= p["min_volume"],
        }
        return rules


class MeanReversionV1(Strategy):
    spec = StrategySpec(
        key="mean_reversion",
        name="Mean reversion (1H)",
        version="1.0.0",
        description="In a daily uptrend, buy a sharp short-term drop on 1H (very low RSI(2), close under the "
        "lower Bollinger band) and sell into the bounce within a day.",
        rules=(
            "1D close above EMA50 (long-term uptrend)",
            "1H close above its EMA200 (not a collapse)",
            "1H RSI(2) below 10",
            "1H close below the lower Bollinger band (20, 2)",
        ),
        params={"rsi2_max": 10, "bb_period": 20, "bb_k": 2.0},
        entry_timeframe=Timeframe.H1,
        default_preset="reversion",
    )

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        p = self.spec.params
        f["rsi2"] = ind.rsi(bars.close, 2)
        f["bb_lower"], _, _ = ind.bollinger(bars.close, int(p["bb_period"]), p["bb_k"])
        f["ema200"] = ind.ema(bars.close, 200)

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        return {
            "daily_uptrend": f["d1_close"] > f["d1_ema50"],
            "above_ema200": f["close"] > f["ema200"],
            "rsi2_oversold": f["rsi2"] < p["rsi2_max"],
            "below_lower_band": f["close"] < f["bb_lower"],
        }


class _CandleBase(Strategy):
    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        code, low = candles.detect(bars)
        f["pattern"] = code.astype(np.float64)
        f["pattern_low"] = low
        f["structure_stop"] = low
        f["ema50"] = ind.ema(bars.close, 50)


class CandleV1(_CandleBase):
    spec = StrategySpec(
        key="candle",
        name="Candle pattern (alone)",
        version="1.0.0",
        description="Buy on any bullish 1H candle pattern with no other filter. Mainly a baseline: it shows "
        "whether the patterns carry information by themselves. Stop just below the pattern's low.",
        rules=("A bullish pattern closes on 1H: engulfing, hammer, morning star or inside-bar breakout",),
        params={},
        entry_timeframe=Timeframe.H1,
        default_preset="structure",
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        return {"bullish_pattern": f["pattern"] > 0}


class CandleTrendV1(_CandleBase):
    spec = StrategySpec(
        key="candle_trend",
        name="Candle pattern in an uptrend",
        version="1.0.0",
        description="A bullish 1H candle pattern only where it should matter: in a 1D/4H uptrend, after a "
        "dip to the 1H EMA20 or EMA50, with normal or higher volume. Stop just below the pattern's low.",
        rules=(
            "1D close above EMA50",
            "4H EMA20 above EMA50 and 4H close above EMA50",
            "BTC 4H close above its EMA50",
            "A bullish pattern closes on 1H: engulfing, hammer, morning star or inside-bar breakout",
            "Within the last 3 bars, a 1H low came within 0.5% of the 1H EMA20 or EMA50",
            "1H volume at least its 20-bar average",
        ),
        params={"touch_band": 0.005, "touch_bars": 3, "min_volume": 1.0},
        entry_timeframe=Timeframe.H1,
        default_preset="structure",
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        rules = _trend_rules(f)
        rules.pop("h1_above_ema50")  # a dip to the EMA50 can close just under it
        n = int(p["touch_bars"])
        rules |= {
            "bullish_pattern": f["pattern"] > 0,
            "at_support": _touched(f["low"], f["ema20"], p["touch_band"], n)
            | _touched(f["low"], f["ema50"], p["touch_band"], n),
            "volume_ok": f["vol_ratio"] >= p["min_volume"],
        }
        return rules


# ------------------------------------------------------------------------------------------ shorts (futures)
def _downtrend_rules(f: dict[str, F64]) -> dict[str, np.ndarray]:
    rules = {
        "daily_downtrend": f["d1_close"] < f["d1_ema50"],
        "h4_downtrend": (f["h4_ema20"] < f["h4_ema50"]) & (f["h4_close"] < f["h4_ema50"]),
        "h1_below_ema50": f["h1_close"] < f["h1_ema50"],
    }
    if "btc_h4_close" in f:
        rules["btc_not_rising"] = f["btc_h4_close"] < f["btc_h4_ema50"]
    return rules


def _touched_from_below(high: F64, level: F64, band: float, bars: int) -> np.ndarray:
    """A high came within ``band`` below ``level`` in the last ``bars`` bars."""
    with np.errstate(invalid="ignore"):
        hit = (high >= level * (1 - band)).astype(np.float64)
    hit[np.isnan(level)] = 0.0
    return ind.highest(hit, bars) > 0


class _ShortBase(Strategy):
    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        f["structure_stop"] = ind.highest(bars.high, 6)  # a short's stop goes above the setup's high


class PullbackH1ShortV1(_ShortBase):
    spec = StrategySpec(
        key="pullback_1h_short",
        name="Trend pullback short (1H)",
        version="1.0.0",
        description="Futures only. Sell a 1H bounce to EMA20 inside a 1D/4H downtrend once 1H momentum turns "
        "back down; the mirror image of Trend pullback (1H). Stop above, ATR-based.",
        rules=(
            "1D close below EMA50",
            "4H EMA20 below EMA50 and 4H close below EMA50",
            "1H close below EMA50",
            "BTC 4H close below its EMA50",
            "Within the last 3 bars, a 1H high came within 0.3% of the 1H EMA20",
            "1H close back below EMA20",
            "1H RSI rose above 55 in the last 6 bars and now crosses back below 50",
            "1H volume at least its 20-bar average",
        ),
        params={
            "touch_band": 0.003,
            "touch_bars": 3,
            "lookback": 6,
            "rsi_pop": 55,
            "rsi_trigger": 50,
            "min_volume": 1.0,
        },
        entry_timeframe=Timeframe.H1,
        default_preset="atr",
        side="short",
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        rsi = f["rsi"]
        prev_rsi = np.concatenate(([NAN], rsi[:-1]))
        rules = _downtrend_rules(f)
        rules |= {
            "touched_ema20": _touched_from_below(
                f["high"], f["ema20"], p["touch_band"], int(p["touch_bars"])
            ),
            "lost_ema20": f["close"] < f["ema20"],
            "rsi_turned_down": (ind.highest(rsi, int(p["lookback"])) > p["rsi_pop"])
            & (rsi <= p["rsi_trigger"])
            & (prev_rsi > p["rsi_trigger"]),
            "volume_ok": f["vol_ratio"] >= p["min_volume"],
        }
        return rules


class MeanReversionShortV1(_ShortBase):
    spec = StrategySpec(
        key="mean_reversion_short",
        name="Mean reversion short (1H)",
        version="1.0.0",
        description="Futures only. In a daily downtrend, sell a sharp short-term spike on 1H (very high "
        "RSI(2), close above the upper Bollinger band) and buy back into the drop within a day.",
        rules=(
            "1D close below EMA50 (long-term downtrend)",
            "1H close below its EMA200 (not a breakout into a new uptrend)",
            "1H RSI(2) above 90",
            "1H close above the upper Bollinger band (20, 2)",
        ),
        params={"rsi2_min": 90, "bb_period": 20, "bb_k": 2.0},
        entry_timeframe=Timeframe.H1,
        default_preset="reversion",
        side="short",
    )

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        super().extra_features(bars, f)
        p = self.spec.params
        f["rsi2"] = ind.rsi(bars.close, 2)
        _, _, f["bb_upper"] = ind.bollinger(bars.close, int(p["bb_period"]), p["bb_k"])
        f["ema200"] = ind.ema(bars.close, 200)

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        p = self.spec.params
        return {
            "daily_downtrend": f["d1_close"] < f["d1_ema50"],
            "below_ema200": f["close"] < f["ema200"],
            "rsi2_overbought": f["rsi2"] > p["rsi2_min"],
            "above_upper_band": f["close"] > f["bb_upper"],
        }


# ---------------------------------------------------------------------------------- trend following
TREND_GRID: dict[str, Any] = {
    "stop_mode": "atr",
    "atr_mults": [2, 3],
    "tp1_rs": [None],  # no fixed target: the trailing stop decides
    "trail_pcts": [],  # only ATR trailing
    "trail_atr_mults": [2, 3, 4],
    "max_hold_hours": [168, 336],
}


class _Breakout(Strategy):
    """Donchian breakout: enter when the close breaks the highest high (long) or lowest low (short) of the
    previous ``n`` bars of the decision timeframe, in the direction of the daily trend and of BTC."""

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        n = int(self.spec.params["breakout_bars"])
        if self.spec.side == "long":
            level = ind.highest(bars.high, n)
        else:
            level = ind.lowest(bars.low, n)
            f["structure_stop"] = ind.highest(bars.high, 6)
        f["breakout_level"] = np.concatenate(([NAN], level[:-1]))  # previous n bars, not this one
        f["breakout_n"] = np.full(len(bars), float(n))

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        with np.errstate(invalid="ignore"):
            if self.spec.side == "long":
                rules = {
                    "daily_uptrend": f["d1_close"] > f["d1_ema50"],
                    "breakout": f["close"] > f["breakout_level"],
                }
                if "btc_h4_close" in f:
                    rules["btc_not_falling"] = f["btc_h4_close"] > f["btc_h4_ema50"]
            else:
                rules = {
                    "daily_downtrend": f["d1_close"] < f["d1_ema50"],
                    "breakdown": f["close"] < f["breakout_level"],
                }
                if "btc_h4_close" in f:
                    rules["btc_not_rising"] = f["btc_h4_close"] < f["btc_h4_ema50"]
        return rules


def _trend_spec(key: str, name: str, tf: Timeframe, n: int, side: str) -> StrategySpec:
    span = {Timeframe.H4: f"{n} 4H bars ({n * 4 // 24} days)", Timeframe.D1: f"{n} days"}[tf]
    long = side == "long"
    return StrategySpec(
        key=key,
        name=name,
        version="1.0.0",
        description=(
            ("" if long else "Futures only. ")
            + f"Trend following: {'buy' if long else 'sell short'} when the {tf.value.upper()} close "
            f"breaks the {'highest high' if long else 'lowest low'} of the previous {span}, with the daily "
            "trend and BTC "
            f"{'up' if long else 'down'}. No fixed target: a stop trailing a multiple of ATR behind the best "
            "price lets winners run for days to weeks."
        ),
        rules=(
            f"1D close {'above' if long else 'below'} EMA50",
            f"{tf.value.upper()} close {'above the highest high' if long else 'below the lowest low'} of the "
            f"previous {span}",
            f"BTC 4H close {'above' if long else 'below'} its EMA50",
        ),
        params={"breakout_bars": n},
        entry_timeframe=tf,
        default_preset="trend",
        side=side,
        default_grid=TREND_GRID,
    )


class TrendBreakout4HV1(_Breakout):
    spec = _trend_spec("trend_4h", "Trend breakout (4H)", Timeframe.H4, 30, "long")


class TrendBreakout1DV1(_Breakout):
    spec = _trend_spec("trend_1d", "Trend breakout (1D)", Timeframe.D1, 20, "long")


class TrendBreakdown4HV1(_Breakout):
    spec = _trend_spec("trend_4h_short", "Trend breakdown short (4H)", Timeframe.H4, 30, "short")


class TrendBreakdown1DV1(_Breakout):
    spec = _trend_spec("trend_1d_short", "Trend breakdown short (1D)", Timeframe.D1, 20, "short")


STRATEGIES: dict[str, Strategy] = {
    s.spec.key: s
    for s in (
        PullbackV1(),
        BreakoutV1(),
        PullbackH1V1(),
        MeanReversionV1(),
        CandleV1(),
        CandleTrendV1(),
        PullbackH1ShortV1(),
        MeanReversionShortV1(),
        TrendBreakout4HV1(),
        TrendBreakout1DV1(),
        TrendBreakdown4HV1(),
        TrendBreakdown1DV1(),
    )
}


def get_strategy(key: str) -> Strategy:
    try:
        return STRATEGIES[key]
    except KeyError as exc:
        raise ValueError(f"unknown strategy {key!r}; available: {', '.join(STRATEGIES)}") from exc
