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
from valtrixo.signals import levels as lv
from valtrixo.signals.bars import F64, I64, Bars, align, take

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
    horizon: str = "short"  # "short": hours to days; "long": weeks to months (spot only)
    warmup_days: int = 70  # history needed before the first decision (the daily EMA50)

    @property
    def sign(self) -> int:
        return 1 if self.side == "long" else -1

    @property
    def markets(self) -> tuple[str, ...]:
        """Short strategies need futures; long-term ones are spot only (months of funding would eat them)."""
        if self.side == "short":
            return ("futures",)
        return ("spot",) if self.horizon == "long" else ("spot", "futures")

    @property
    def category(self) -> str:
        """Menu group: spot_short (short-term spot), futures (short strategies) or spot_long."""
        if self.side == "short":
            return "futures"
        return "spot_long" if self.horizon == "long" else "spot_short"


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
            out.append(f"1D close {f['d1_close']:.6g} di atas EMA50 {f['d1_ema50']:.6g}")
        if "h4_ema20" in f and f["h4_ema20"] > f.get("h4_ema50", float("inf")):
            out.append(f"4H uptrend: EMA20 {f['h4_ema20']:.6g} di atas EMA50 {f['h4_ema50']:.6g}")
        if "h1_close" in f and f["h1_close"] > f.get("h1_ema50", float("inf")):
            out.append(f"1H close {f['h1_close']:.6g} di atas EMA50 {f['h1_ema50']:.6g}")
        if "rsi2" in f:
            out.append(
                f"{tf} RSI(2) {f['rsi2']:.1f}, close {f['close']:.6g} di bawah Bollinger band bawah "
                f"{f['bb_lower']:.6g}"
            )
        if "rsi" in f and "vol_ratio" in f:
            out.append(f"{tf} RSI {f['rsi']:.1f}, volume {f['vol_ratio']:.2f}x rata-rata 20 candle")
        if "breakout_level" in f:
            out.append(
                f"{tf} close {f['close']:.6g} tembus high {f['breakout_n']:.0f} candle "
                f"{f['breakout_level']:.6g}"
            )
        if "sma200" in f and f["close"] > f["sma200"]:
            out.append(f"1D close {f['close']:.6g} di atas SMA200 {f['sma200']:.6g} (tren besar naik)")
        if f.get("golden_cross_recent", 0) > 0:
            out.append(f"Golden cross: SMA50 {f['sma50']:.6g} baru memotong ke atas SMA200")
        if "rsi_low_5d" in f:
            out.append(f"RSI 1D sempat {f['rsi_low_5d']:.1f}, sekarang {f['rsi']:.1f}")
        if "btc_d1_sma200" in f and f["btc_d1_close"] > f["btc_d1_sma200"]:
            out.append("BTC 1D di atas SMA200 (pasar crypto sehat)")
        if "btc_h4_close" in f and f["btc_h4_close"] > f.get("btc_h4_ema50", float("inf")):
            out.append("BTC 4H di atas EMA50 (pasar tidak sedang turun)")
        return out

    def _short_reasons(self, i: int) -> list[str]:
        f = {k: float(v[i]) for k, v in self.features.items()}
        out: list[str] = []
        tf = self.entry_label
        inf = float("inf")
        if "d1_close" in f and f["d1_close"] < f.get("d1_ema50", -inf):
            out.append(f"1D close {f['d1_close']:.6g} di bawah EMA50 {f['d1_ema50']:.6g}")
        if "h4_ema20" in f and f["h4_ema20"] < f.get("h4_ema50", -inf):
            out.append(f"4H downtrend: EMA20 {f['h4_ema20']:.6g} di bawah EMA50 {f['h4_ema50']:.6g}")
        if "h1_close" in f and f["h1_close"] < f.get("h1_ema50", -inf):
            out.append(f"1H close {f['h1_close']:.6g} di bawah EMA50 {f['h1_ema50']:.6g}")
        if "rsi2" in f and "bb_upper" in f:
            out.append(
                f"{tf} RSI(2) {f['rsi2']:.1f}, close {f['close']:.6g} di atas Bollinger band atas "
                f"{f['bb_upper']:.6g}"
            )
        elif "breakout_level" in f:
            out.append(
                f"{tf} close {f['close']:.6g} jebol low {f['breakout_n']:.0f} candle "
                f"{f['breakout_level']:.6g}"
            )
        elif "rsi" in f and "vol_ratio" in f:
            out.append(f"{tf} RSI {f['rsi']:.1f}, volume {f['vol_ratio']:.2f}x rata-rata 20 candle")
        if "btc_h4_close" in f and f["btc_h4_close"] < f.get("btc_h4_ema50", -inf):
            out.append("BTC 4H di bawah EMA50 (pasar tidak sedang naik)")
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
    if btc is not None and Timeframe.D1 in btc:
        bd = btc[Timeframe.D1]
        jbd = align(bd, t)
        f["btc_d1_close"] = take(bd.close, jbd)
        f["btc_d1_sma200"] = take(ind.sma(bd.close, 200), jbd)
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
        description="Beli saat harga koreksi ke EMA20 15m di dalam uptrend 1D/4H/1H yang sudah jelas, begitu "
        "momentum berbalik naik.",
        rules=(
            "1D close di atas EMA50",
            "4H EMA20 di atas EMA50 dan 4H close di atas EMA50",
            "1H close di atas EMA50",
            "BTC 4H close di atas EMA50",
            "Dalam 6 candle terakhir, low 15m sempat mendekati EMA20 15m (jarak ≤ 0,3%)",
            "15m close kembali di atas EMA20",
            "RSI 15m sempat di bawah 45 dalam 6 candle terakhir dan sekarang naik lagi melewati 50",
            "Volume 15m minimal rata-rata 20 candle",
            "Close paling jauh 1 ATR di atas EMA20 (tidak mengejar harga)",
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
        description="Beli saat candle 15m close kuat menembus high 12 jam terakhir dengan volume besar, dan "
        "timeframe besar sedang uptrend.",
        rules=(
            "1D close di atas EMA50",
            "4H EMA20 di atas EMA50 dan 4H close di atas EMA50",
            "1H close di atas EMA50",
            "BTC 4H close di atas EMA50",
            "15m close di atas high tertinggi 48 candle sebelumnya (12 jam)",
            "Volume 15m minimal 1,5x rata-rata 20 candle",
            "Close di 30% teratas range candle",
            "Close paling jauh 2,5 ATR di atas EMA20",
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
        description="Beli saat harga 1H koreksi ke EMA20 di dalam uptrend 1D/4H, begitu momentum 1H "
        "berbalik naik. Gerakannya lebih besar dari 15m jadi biaya terasa lebih ringan; stop mengikuti "
        "volatilitas (ATR).",
        rules=(
            "1D close di atas EMA50",
            "4H EMA20 di atas EMA50 dan 4H close di atas EMA50",
            "1H close di atas EMA50",
            "BTC 4H close di atas EMA50",
            "Dalam 3 candle terakhir, low 1H sempat mendekati EMA20 1H (jarak ≤ 0,3%)",
            "1H close kembali di atas EMA20",
            "RSI 1H sempat di bawah 45 dalam 6 candle terakhir dan sekarang naik lagi melewati 50",
            "Volume 1H minimal rata-rata 20 candle",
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
        description="Saat uptrend harian, beli penurunan tajam jangka pendek di 1H (RSI(2) sangat rendah, "
        "close di bawah Bollinger band bawah) lalu jual saat memantul, dalam sehari.",
        rules=(
            "1D close di atas EMA50 (uptrend jangka panjang)",
            "1H close di atas EMA200 (bukan sedang ambruk)",
            "RSI(2) 1H di bawah 10",
            "1H close di bawah Bollinger band bawah (20, 2)",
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
        name="Pola candle (tanpa filter)",
        version="1.0.0",
        description="Beli di setiap pola candle bullish 1H tanpa filter lain. Terutama sebagai pembanding: "
        "menunjukkan apakah polanya sendiri punya informasi. Stop tepat di bawah low pola.",
        rules=("Pola bullish close di 1H: engulfing, hammer, morning star atau inside-bar breakout",),
        params={},
        entry_timeframe=Timeframe.H1,
        default_preset="structure",
    )

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        return {"bullish_pattern": f["pattern"] > 0}


class CandleTrendV1(_CandleBase):
    spec = StrategySpec(
        key="candle_trend",
        name="Pola candle saat uptrend",
        version="1.0.0",
        description="Pola candle bullish 1H hanya di tempat yang masuk akal: di uptrend 1D/4H, setelah "
        "koreksi ke EMA20 atau EMA50 1H, dengan volume normal atau lebih. Stop tepat di bawah low pola.",
        rules=(
            "1D close above EMA50",
            "4H EMA20 above EMA50 and 4H close above EMA50",
            "BTC 4H close above its EMA50",
            "Pola bullish close di 1H: engulfing, hammer, morning star atau inside-bar breakout",
            "Dalam 3 candle terakhir, low 1H sempat mendekati EMA20 atau EMA50 1H (jarak ≤ 0,5%)",
            "Volume 1H minimal rata-rata 20 candle",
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
        description="Khusus futures. Short saat harga 1H memantul ke EMA20 di dalam downtrend 1D/4H, begitu "
        "momentum 1H berbalik turun; kebalikan dari Trend pullback (1H). Stop di atas, berbasis ATR.",
        rules=(
            "1D close di bawah EMA50",
            "4H EMA20 di bawah EMA50 dan 4H close di bawah EMA50",
            "1H close di bawah EMA50",
            "BTC 4H close di bawah EMA50",
            "Dalam 3 candle terakhir, high 1H sempat mendekati EMA20 1H (jarak ≤ 0,3%)",
            "1H close kembali di bawah EMA20",
            "RSI 1H sempat di atas 55 dalam 6 candle terakhir dan sekarang turun lagi melewati 50",
            "Volume 1H minimal rata-rata 20 candle",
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
        description="Khusus futures. Saat downtrend harian, short lonjakan tajam jangka pendek di 1H (RSI(2) "
        "sangat tinggi, close di atas Bollinger band atas) lalu tutup saat turun lagi, dalam sehari.",
        rules=(
            "1D close di bawah EMA50 (downtrend jangka panjang)",
            "1H close di bawah EMA200 (bukan awal uptrend baru)",
            "RSI(2) 1H di atas 90",
            "1H close di atas Bollinger band atas (20, 2)",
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
    span = {Timeframe.H4: f"{n} candle 4H ({n * 4 // 24} hari)", Timeframe.D1: f"{n} hari"}[tf]
    long = side == "long"
    return StrategySpec(
        key=key,
        name=name,
        version="1.0.0",
        description=(
            ("" if long else "Khusus futures. ")
            + f"Ikut tren: {'beli' if long else 'short'} saat close {tf.value.upper()} "
            f"{'menembus high tertinggi' if long else 'menjebol low terendah'} {span} sebelumnya, "
            f"dengan tren harian dan BTC sedang {'naik' if long else 'turun'}. Tanpa target tetap: stop "
            "mengikuti beberapa kali ATR di belakang harga terbaik, jadi trade yang menang bisa jalan "
            "berhari-hari sampai berminggu-minggu."
        ),
        rules=(
            f"1D close {'di atas' if long else 'di bawah'} EMA50",
            f"Close {tf.value.upper()} {'di atas high tertinggi' if long else 'di bawah low terendah'} "
            f"{span} sebelumnya",
            f"BTC 4H close {'di atas' if long else 'di bawah'} EMA50",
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


# ------------------------------------------------------------------------ long-term spot (weeks to months)
LONG_GRID: dict[str, Any] = {
    "stop_mode": "atr",
    "atr_mults": [2, 3],
    "tp1_rs": [None],  # no fixed target: the trailing stop decides
    "trail_pcts": [],
    "trail_atr_mults": [3, 4, 5],
    "max_hold_hours": [2160, 4320],  # 90 and 180 days
}


class _LongTerm(Strategy):
    """Daily-chart entries in a long-term uptrend (close above the 200-day SMA, BTC above its own), held for
    weeks to months behind a wide ATR trailing stop. Spot, long only."""

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        sma50, sma200 = ind.sma(bars.close, 50), ind.sma(bars.close, 200)
        f["sma50"], f["sma200"] = sma50, sma200
        kind = self.spec.params["kind"]
        if kind == 1:  # golden cross in the last 5 days
            above = (sma50 > sma200).astype(np.float64)
            above[np.isnan(sma200)] = np.nan
            crossed = np.zeros(len(bars))
            for k in range(5):
                now = np.roll(above, k)
                before = np.roll(above, k + 1)
                crossed = np.maximum(crossed, np.nan_to_num((now == 1) & (before == 0)))
            crossed[:6] = 0
            f["golden_cross_recent"] = crossed
        elif kind == 2:  # breakout above the previous n days
            n = int(self.spec.params["breakout_days"])
            f["breakout_level"] = np.concatenate(([NAN], ind.highest(bars.high, n)[:-1]))
            f["breakout_n"] = np.full(len(bars), float(n))
        else:  # dip in a long-term uptrend: daily RSI was low and turns back up
            rsi = ind.rsi(bars.close, 14)
            filled = np.where(np.isnan(rsi), np.inf, rsi)
            low = np.full(len(bars), NAN)
            if len(bars) > 5:  # lowest RSI of the 5 days before this one
                low[5:] = np.lib.stride_tricks.sliding_window_view(filled, 5)[:-1].min(axis=1)
            low[np.isinf(low)] = NAN
            f["rsi_low_5d"] = low
            f["rsi_prev"] = np.concatenate(([NAN], rsi[:-1]))

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        kind = self.spec.params["kind"]
        with np.errstate(invalid="ignore"):
            rules = {"above_sma200": f["close"] > f["sma200"]}
            if kind == 1:
                rules["golden_cross"] = f["golden_cross_recent"] > 0
            elif kind == 2:
                rules["breakout"] = f["close"] > f["breakout_level"]
            else:
                rules["sma50_above_sma200"] = f["sma50"] > f["sma200"]
                rules["rsi_dipped"] = f["rsi_low_5d"] < 40
                rules["rsi_turns_up"] = (f["rsi"] > 45) & (f["rsi_prev"] <= 45)
            if "btc_d1_close" in f:
                rules["btc_above_sma200"] = f["btc_d1_close"] > f["btc_d1_sma200"]
        return rules


def _long_spec(
    key: str, name: str, kind: int, description: str, rules: tuple[str, ...], **params: float
) -> StrategySpec:
    return StrategySpec(
        key=key,
        name=name,
        version="1.0.0",
        description=description
        + " Ditahan berminggu-minggu sampai berbulan-bulan: tanpa target tetap, stop mengikuti beberapa "
        "kali ATR harian di belakang harga terbaik.",
        rules=(*rules, "BTC 1D close di atas SMA200 (pasar crypto sedang sehat)"),
        params={"kind": kind, **params},
        entry_timeframe=Timeframe.D1,
        default_preset="long_term",
        default_grid=LONG_GRID,
        horizon="long",
        warmup_days=240,
    )


class GoldenCrossV1(_LongTerm):
    spec = _long_spec(
        "golden_cross",
        "Golden cross (1D)",
        1,
        "Beli saat SMA50 harian memotong ke atas SMA200 (golden cross), tanda tren besar berbalik naik.",
        ("SMA50 1D memotong ke atas SMA200 dalam 5 hari terakhir", "1D close di atas SMA200"),
    )


class Breakout55DV1(_LongTerm):
    spec = _long_spec(
        "breakout_55d",
        "Breakout 55 hari (1D)",
        2,
        "Beli saat harga harian close di atas high tertinggi 55 hari sebelumnya dalam tren besar naik "
        "(ala Turtle Trading).",
        ("1D close di atas high tertinggi 55 hari sebelumnya", "1D close di atas SMA200"),
        breakout_days=55,
    )


class LongDipV1(_LongTerm):
    spec = _long_spec(
        "dip_long",
        "Beli koreksi di tren besar (1D)",
        3,
        "Beli saat harga koreksi di dalam tren besar naik: RSI harian sempat di bawah 40 lalu naik lagi.",
        (
            "1D close di atas SMA200 dan SMA50 di atas SMA200",
            "RSI 1D sempat di bawah 40 dalam 5 hari terakhir",
            "RSI 1D naik melewati 45",
        ),
    )


class FadeBounce1D(Strategy):
    """Short a weak coin while it bounces: it lost a lot in a month and won some of it back in a week. The
    opposite of shorting a breakdown, which is when such coins tend to rebound."""

    def __init__(self, key: str, fell: float, bounce: float = 0.05) -> None:
        self.spec = StrategySpec(
            key=key,
            name="Short pantulan (1D)",
            version="1.0.0",
            description=(
                f"Khusus futures. Short koin yang turun lebih dari {fell:.0%} dalam 30 hari dan sedang "
                f"mantul lebih dari {bounce:.0%} dalam 7 hari."
            ),
            rules=(
                f"Turun lebih dari {fell:.0%} dalam 30 hari",
                f"Naik lebih dari {bounce:.0%} dalam 7 hari",
            ),
            params={"fell": fell, "bounce": bounce},
            entry_timeframe=Timeframe.D1,
            default_preset="trend",
            side="short",
        )

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        for days in (7, 30):
            change = np.full(len(bars), NAN)
            change[days:] = bars.close[days:] / bars.close[:-days] - 1
            f[f"change_{days}d"] = change

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        with np.errstate(invalid="ignore"):
            return {
                "fell": f["change_30d"] < -self.spec.params["fell"],
                "bounces": f["change_7d"] > self.spec.params["bounce"],
            }


class WeakBreakdown1D(Strategy):
    """Short a coin that closes a day below everything of the 20 days before it, and give it time. For a
    market in which BTC itself is weak; the mode that uses it (``futures_weak_short``) watches that. The exits
    are in ``decision.rules.MODE_PLANS``: wide, no target, and patient, because the breakdown with quick
    exits (``trend_1d_short``) earned nothing."""

    def __init__(self, key: str, hold_days: int) -> None:
        self.spec = StrategySpec(
            key=key,
            name="Short jebol low (1D)",
            version="1.0.0",
            description=(
                "Khusus futures. Short koin yang tutup di bawah low 20 hari terakhir saat BTC lemah. Stop "
                f"3 ATR harian, tanpa target, dipegang paling lama {hold_days} hari."
            ),
            rules=("Close 1D di bawah low terendah 20 hari sebelumnya", "Close 1D di bawah EMA50 harian"),
            params={"breakout_bars": 20, "hold_days": hold_days},
            entry_timeframe=Timeframe.D1,
            default_preset="trend",
            side="short",
        )

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        level = ind.lowest(bars.low, int(self.spec.params["breakout_bars"]))
        f["breakout_level"] = np.concatenate(([NAN], level[:-1]))  # previous days, not this one

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        with np.errstate(invalid="ignore"):
            return {
                "daily_downtrend": f["d1_close"] < f["d1_ema50"],
                "breakdown": f["close"] < f["breakout_level"],
            }


class _Hourly(Strategy):
    """Daily levels and a daily ATR, looked at on every hourly close: the entry comes in the hour in which the
    daily rule starts to hold instead of at the end of that day. All daily figures are of days that had ended
    before the hour did, so nothing of the running day is used except the price itself."""

    def evaluate(
        self, frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None = None
    ) -> SignalSet:
        missing = [tf.value for tf in REQUIRED_TFS if tf not in frames]
        if missing:
            raise ValueError(f"missing timeframes: {', '.join(missing)}")
        h1, d1 = frames[Timeframe.H1], frames[Timeframe.D1]
        f = context_features(frames, btc, Timeframe.H1)
        # the newest day that ended before this hour; at midnight that is yesterday, not the day just over
        day = np.searchsorted(d1.close_time, h1.close_time, side="left").astype(np.int64) - 1
        f["atr"] = take(ind.atr(d1.high, d1.low, d1.close, 14), day)
        conditions = self.hourly_rules(h1, d1, day, f)
        holds = np.ones(len(h1), dtype=bool)
        for cond in conditions.values():
            holds &= cond
        conditions["just_now"] = self.just_now(h1, f, holds)
        entry = holds & conditions["just_now"] & np.isfinite(f["atr"])
        out = project(h1, frames[ENTRY_TF], entry, conditions, f, self.spec.entry_timeframe.value)
        out.side = self.spec.sign
        return out

    @abstractmethod
    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]: ...

    def just_now(self, h1: Bars, f: dict[str, F64], holds: np.ndarray) -> np.ndarray:
        """Whether this is the first hour: later ones are the same setup."""
        return ~np.concatenate([[False], holds[:-1]])

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        raise NotImplementedError("hourly strategies decide in hourly_rules")


class HourlyBreakout(_Hourly):
    """The daily breakout (``trend_1d``), bought in the hour it happens."""

    spec = StrategySpec(
        key="trend_1d_hourly",
        name="Trend breakout (level 1D, dicek tiap jam)",
        version="1.0.0",
        description="Beli di jam saat harga menembus high 20 hari terakhir, dengan stop dari ATR harian.",
        rules=(
            "Close 1H di atas high tertinggi 20 hari sebelumnya, dan jam sebelumnya belum",
            "Harga di atas EMA50 harian",
            "BTC 4H close di atas EMA50",
        ),
        params={"breakout_bars": 20},
        entry_timeframe=Timeframe.H1,
        default_preset="trend",
    )

    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]:
        f["breakout_level"] = take(ind.highest(d1.high, int(self.spec.params["breakout_bars"])), day)
        with np.errstate(invalid="ignore"):
            rules = {
                "daily_uptrend": h1.close > take(ind.ema(d1.close, 50), day),
                "breakout": h1.close > f["breakout_level"],
            }
            if "btc_h4_close" in f:
                rules["btc_not_falling"] = f["btc_h4_close"] > f["btc_h4_ema50"]
        return rules

    def just_now(self, h1: Bars, f: dict[str, F64], holds: np.ndarray) -> np.ndarray:
        before = np.concatenate([[NAN], h1.close[:-1]])
        with np.errstate(invalid="ignore"):
            return np.asarray(before <= f["breakout_level"], dtype=bool)


class HourlyFade(_Hourly):
    """``FadeBounce1D``, shorted in the hour the bounce has become large enough."""

    def __init__(self, key: str, fell: float, bounce: float = 0.05) -> None:
        self.spec = StrategySpec(
            key=key,
            name="Short pantulan (dicek tiap jam)",
            version="1.0.0",
            description=(
                f"Khusus futures. Short koin yang turun lebih dari {fell:.0%} dalam 30 hari, di jam saat "
                f"pantulannya lewat {bounce:.0%} dalam 7 hari."
            ),
            rules=(
                f"Turun lebih dari {fell:.0%} dalam 30 hari",
                f"Naik lebih dari {bounce:.0%} dalam 7 hari",
            ),
            params={"fell": fell, "bounce": bounce},
            entry_timeframe=Timeframe.H1,
            default_preset="trend",
            side="short",
        )

    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]:
        for days in (7, 30):
            f[f"change_{days}d"] = h1.close / take(d1.close, np.maximum(day - days + 1, -1)) - 1
        with np.errstate(invalid="ignore"):
            return {
                "fell": f["change_30d"] < -self.spec.params["fell"],
                "bounces": f["change_7d"] > self.spec.params["bounce"],
            }


# ------------------------------------------------------- detectors that are only recorded (docs/DETECTORS.md)
def _before(x: F64) -> F64:
    return np.concatenate(([NAN], x[:-1]))


class NarrowRange(_Hourly):
    """A coin whose range has become unusually narrow, in the hour it leaves it upwards."""

    spec = StrategySpec(
        key="narrow_range",
        name="Keluar dari range sempit",
        version="1.0.0",
        description=(
            "Beli di jam saat harga menembus high 20 hari terakhir, cuma kalau range 20 hari itu termasuk "
            "yang paling sempit dalam 180 hari."
        ),
        rules=(
            "Range 20 hari termasuk 20% tersempit dari 180 hari terakhir",
            "Close 1H di atas high tertinggi 20 hari sebelumnya, dan jam sebelumnya belum",
        ),
        params={"narrowest": 20},
        entry_timeframe=Timeframe.H1,
        default_preset="trend",
        warmup_days=210,
    )

    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]:
        top = lv.narrow_range(d1.high, d1.low, d1.close, self.spec.params["narrowest"])
        f["range_top"] = take(top, day)
        with np.errstate(invalid="ignore"):
            return {"left_range": (h1.close > f["range_top"]) & (_before(h1.close) <= f["range_top"])}


class RangeFloor(_Hourly):
    """A coin that went nowhere for 20 days, in the hour it comes off the floor of its range."""

    spec = StrategySpec(
        key="range_floor",
        name="Mantul dari dasar range",
        version="1.0.0",
        description=(
            "Beli koin yang 20 hari jalan di tempat, di jam saat harganya naik lagi dari dasar range-nya."
        ),
        rules=(
            "Koin datar 20 hari: jarak bersihnya maksimal 30% dari semua geraknya",
            "Tinggi range 3 sampai 10 ATR harian",
            "Close 1H naik melewati 15% terbawah range, dan jam sebelumnya belum",
            "Dasar range tidak ditembus dalam 24 jam terakhir",
        ),
        params={"straight": 0.3, "edge": 0.15},
        entry_timeframe=Timeframe.H1,
        default_preset="trend",
    )

    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]:
        atr = ind.atr(d1.high, d1.low, d1.close, 14)
        floor, top = lv.flat_range(d1.high, d1.low, d1.close, atr, self.spec.params["straight"])
        f["range_floor"], f["range_top"] = take(floor, day), take(top, day)
        edge = f["range_floor"] + self.spec.params["edge"] * (f["range_top"] - f["range_floor"])
        with np.errstate(invalid="ignore"):
            return {
                "leaves_floor": (h1.close > edge) & (_before(h1.close) <= edge),
                "floor_held": ind.lowest(h1.low, 24) >= f["range_floor"],
            }


class RetestShort(_Hourly):
    """A support that was lost and now turns the price away from below."""

    spec = StrategySpec(
        key="retest_short",
        name="Short di support yang jebol",
        version="1.0.0",
        description=(
            "Khusus futures. Short koin yang sudah tutup harian di bawah support teruji, di jam saat "
            "harganya naik lagi ke support itu dan ditolak."
        ),
        rules=(
            "Support teruji: minimal dua swing low dalam 90 hari, berjarak maksimal setengah ATR",
            "Tutup harian di bawah support itu, paling lama 10 hari lalu",
            "Candle 1H menyentuh support itu dari bawah dan tutup di bawahnya, di sepertiga bawah candle",
            "Belum ada candle seperti itu dalam 23 jam terakhir",
        ),
        params={"near_atr": 0.25, "far_atr": 0.5},
        entry_timeframe=Timeframe.H1,
        default_preset="trend",
        side="short",
        warmup_days=110,
    )

    def hourly_rules(self, h1: Bars, d1: Bars, day: I64, f: dict[str, F64]) -> dict[str, np.ndarray]:
        atr = ind.atr(d1.high, d1.low, d1.close, 14)
        f["level"] = level = take(lv.lost_support(d1.low, d1.close, atr), day)
        near, far = self.spec.params["near_atr"] * f["atr"], self.spec.params["far_atr"] * f["atr"]
        with np.errstate(invalid="ignore"):
            return {
                "touched": (h1.high >= level - near) & (h1.high <= level + far),
                "closed_below": h1.close < level,
                "closed_low": h1.high - h1.close >= (h1.high - h1.low) * 2 / 3,
            }

    def just_now(self, h1: Bars, f: dict[str, F64], holds: np.ndarray) -> np.ndarray:
        past = np.concatenate([np.zeros(23), holds.astype(np.float64)])
        return np.asarray(ind.highest(past, 23)[22:-1] == 0, dtype=bool)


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
        GoldenCrossV1(),
        Breakout55DV1(),
        LongDipV1(),
    )
}


# For the trading modes only (decision.modes); the decision engine 1.0 and the strategy lab keep their set.
MODE_STRATEGIES: dict[str, Strategy] = {
    s.spec.key: s
    for s in (
        FadeBounce1D("fade_1d_short", 0.25),
        HourlyBreakout(),
        HourlyFade("fade_hourly_short", 0.25),
        HourlyFade("fade20_hourly_short", 0.20),
        HourlyFade("fade30_hourly_short", 0.30),
        WeakBreakdown1D("weak_1d_short", 20),
        WeakBreakdown1D("weak_1d_short_week", 7),
    )
}


# Found and followed by the opportunity tracker and measured by the weekly regime test, and nothing else: no
# engine, mode or strategy lab uses them. The signal categories may, once that test has proven them.
DETECTORS: dict[str, Strategy] = {s.spec.key: s for s in (NarrowRange(), RangeFloor(), RetestShort())}


def any_strategy(key: str) -> Strategy:
    """A strategy of the engine or of the modes, or a detector."""
    for known in (STRATEGIES, MODE_STRATEGIES):
        if key in known:
            return known[key]
    return DETECTORS[key]


def get_strategy(key: str) -> Strategy:
    try:
        return STRATEGIES[key]
    except KeyError as exc:
        raise ValueError(f"unknown strategy {key!r}; available: {', '.join(STRATEGIES)}") from exc
