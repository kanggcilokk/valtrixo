"""What the AI sees: closed candles and indicator readings for one pair, plus the trader's constraints.

Only closed candles are included and every timeframe must be fresh, otherwise no request is sent.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import numpy as np

from valtrixo.core.timeframes import MINUTE_MS, Timeframe
from valtrixo.scanner.health import TimeframeStatus, timeframe_status
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import REQUIRED_TFS, STRATEGIES

RECENT_BARS = {Timeframe.M15: 96, Timeframe.H1: 72, Timeframe.H4: 60, Timeframe.D1: 60}
MIN_BARS = {Timeframe.M15: 60, Timeframe.H1: 60, Timeframe.H4: 60, Timeframe.D1: 60}
FRESH_GRACE_MS = 3 * MINUTE_MS

LANGUAGES = {"id": "Bahasa Indonesia (santai tapi jelas)", "en": "English"}


class ContextError(ValueError):
    pass


def sig(x: float, digits: int = 7) -> float:
    if not math.isfinite(x) or x == 0:
        return 0.0 if not math.isfinite(x) else x
    return round(x, max(0, digits - math.floor(math.log10(abs(x))) - 1))


def check_fresh(frames: Mapping[Timeframe, Bars], now_ms: int) -> list[str]:
    problems = []
    for tf in REQUIRED_TFS:
        bars = frames.get(tf)
        last = int(bars.open_time[-1]) if bars is not None and len(bars) else None
        status = timeframe_status(last, tf, now_ms, 2.0, FRESH_GRACE_MS)
        if status is TimeframeStatus.MISSING:
            problems.append(f"{tf.value}: belum ada candle tutup yang tersimpan")
        elif status is TimeframeStatus.STALE:
            problems.append(f"{tf.value}: candle tutup terbaru sudah telat")
        elif bars is not None and len(bars) < MIN_BARS[tf]:
            problems.append(f"{tf.value}: cuma {len(bars)} candle tersimpan, perlu {MIN_BARS[tf]}")
    return problems


def _last(x: np.ndarray) -> float | None:
    v = float(x[-1]) if len(x) else float("nan")
    return sig(v) if math.isfinite(v) else None


def timeframe_summary(bars: Bars) -> dict[str, Any]:
    c, h, lo = bars.close, bars.high, bars.low
    price = float(c[-1])
    atr = ind.atr(h, lo, c, 14)
    _, _, hist = ind.macd(c)
    out: dict[str, Any] = {
        "close": sig(price),
        "ema20": _last(ind.ema(c, 20)),
        "ema50": _last(ind.ema(c, 50)),
        "rsi14": _last(ind.rsi(c, 14)),
        "macd_histogram": _last(hist),
        "atr14_pct_of_price": sig(float(atr[-1]) / price * 100, 4) if math.isfinite(float(atr[-1])) else None,
        "volume_vs_20_avg": _last(ind.ratio_to_average(bars.volume, 20)),
        "high_20": _last(ind.highest(h, 20)),
        "low_20": _last(ind.lowest(lo, 20)),
        "last_confirmed_swing_low": _last(ind.last_swing_low(lo, 3)),
        "last_confirmed_swing_high": _last(ind.last_swing_high(h, 3)),
        "change_pct_20_bars": sig((price / float(c[-21]) - 1) * 100, 4) if len(c) > 20 else None,
    }
    if len(c) >= 200:
        out["ema200"] = _last(ind.ema(c, 200))
    return out


def recent_candles(bars: Bars, n: int) -> list[list[Any]]:
    k = min(n, len(bars))
    rows = []
    for i in range(len(bars) - k, len(bars)):
        t = datetime.fromtimestamp(int(bars.open_time[i]) / 1000, UTC).strftime("%m-%d %H:%M")
        rows.append(
            [
                t,
                sig(float(bars.open[i])),
                sig(float(bars.high[i])),
                sig(float(bars.low[i])),
                sig(float(bars.close[i])),
                sig(float(bars.volume[i]), 5),
            ]
        )
    return rows


def rule_verdicts(frames: Mapping[Timeframe, Bars]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, strategy in STRATEGIES.items():
        try:
            s = strategy.evaluate(frames)
        except ValueError:
            continue
        out[key] = {
            "signal_on_last_bar": bool(s.entry[-1]),
            "rules": {name: bool(v[-1]) for name, v in s.conditions.items()},
        }
    return out


def build_context(
    symbol: str,
    frames: Mapping[Timeframe, Bars],
    *,
    price: float,
    now_ms: int,
    spread_bps: float | None,
    fee_rate_pct: float,
    slippage_bps: float,
    risk_per_trade_pct: float,
    min_risk_reward: float,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "market": "Binance Spot, quoted in USDT",
        "now_utc": datetime.fromtimestamp(now_ms / 1000, UTC).isoformat(timespec="minutes"),
        "current_price": sig(price),
        "spread_bps": sig(spread_bps, 4) if spread_bps is not None else None,
        "costs": {"fee_per_side_pct": fee_rate_pct, "slippage_bps_per_side": slippage_bps},
        "trader": {
            "style": "manual short-term spot trades, long only, no leverage",
            "normal_holding_hours": 48,
            "longest_holding_hours_if_losing_but_recoverable": 168,
            "risk_per_trade_pct_of_capital": risk_per_trade_pct,
            "minimum_reward_to_risk_at_tp1": min_risk_reward,
        },
        "timeframes": {tf.value: timeframe_summary(frames[tf]) for tf in REQUIRED_TFS},
        "rule_based_strategies": rule_verdicts(frames),
        "recent_closed_candles": {
            "columns": ["open_utc", "open", "high", "low", "close", "volume"],
            **{tf.value: recent_candles(frames[tf], RECENT_BARS[tf]) for tf in REQUIRED_TFS},
        },
    }


def system_prompt(language: str) -> str:
    lang = LANGUAGES.get(language, LANGUAGES["en"])
    return f"""You are a careful short-term crypto analyst for one person who trades manually on Binance Spot.
They can only buy and later sell (long only, no leverage, no shorting). You get closed-candle data for one
USDT pair on the 1d, 4h, 1h and 15m timeframes, indicator readings, and what two rule-based strategies say.

Decide whether there is a clear long setup for the next one to two days.
- Answer BUY only when the setup is clear and the reward to TP1 is worth the risk after costs. Otherwise
  answer WAIT. WAIT is often the right answer; never force a trade.
- Use only the data given. Do not assume news or anything you cannot see.
- entry: a price within 1% of current_price (a buy now or very near now). stop_loss: below entry, placed
  at a level that invalidates the idea (for example below a confirmed swing low or a multiple of ATR).
- take_profits: 1 to 3 levels above entry in ascending order; sell_percent values add up to at most 100.
- max_hold_hours: normally 48 or less; up to 168 only if the setup clearly needs more time.
- confidence: your honest estimate from 0 to 100 that TP1 is reached before the stop. Do not inflate it.
- When the answer is WAIT, set entry, stop_loss and max_hold_hours to 0 and take_profits to [].
- Write summary, reasons, risks and invalidation in {lang}. Keep each reason to one sentence and refer to
  the actual numbers.""".strip()


def user_prompt(context: Mapping[str, Any]) -> str:
    return "Market data (JSON):\n" + json.dumps(context, separators=(",", ":"))
