"""What to do with a held Spot coin (HOLD, PARTIAL_SELL, FULL_SELL) or an open futures position (HOLD, CLOSE).
Pure functions on closed candles.

A holding is followed with a line below the price: the owner's own invalidation price when there is one,
otherwise the higher of

- the last buy minus 2.5 daily ATRs, and
- the highest daily close since that buy minus 4 daily ATRs.

FULL_SELL when the price closes below the line, or when the daily uptrend the coin had since the buy breaks
(daily close under its EMA50 while the 4H chart is in a downtrend). PARTIAL_SELL once for each of: the first
target reached, momentum fading while in profit, a proven forecast turning down.

Tested before release on ten coins, 510 holdings started monthly from July 2022 to September 2026, against
simply holding 90 days: the worst 5% lost 21% instead of 40%, and the average gain was 4% instead of 11%. The
rule limits losses; it also sells winners early in a bull market.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from valtrixo.core.text import price_text
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars

STOP_ATR, TRAIL_ATR = 2.5, 4.0
TARGET_R = 2.0  # the first target: twice the distance from the average cost to the first line
SELL_PART = 0.30
RETURN_ATR = 0.5  # after FULL_SELL the price must close this many 4H ATRs above the line to be HOLD again
POSITION_STOP_ATR = 2.5  # 4H ATRs at the entry, for a futures position without a stop in the journal
NEAR_LIQUIDATION = 0.25  # share of the way from entry to liquidation that is left
EXTREME_FUNDING = 0.001
MIN_DAILY, MIN_H4 = 60, 60

Decision = Literal[
    "HOLD", "PARTIAL_SELL", "FULL_SELL", "HOLD_LONG", "HOLD_SHORT", "CLOSE_LONG", "CLOSE_SHORT"
]


class NotEnoughDataError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Advice:
    decision: Decision
    reasons: list[str]
    risks: list[str]
    sell_pct: float | None = None  # share of the quantity held now
    details: dict[str, Any] = field(default_factory=dict)  # levels, and the memory for the next call


@dataclass(frozen=True, slots=True)
class HeldCoin:
    average_cost: float
    last_buy_ms: int
    last_buy_price: float
    last_sell_ms: int | None = None
    invalidation: float | None = None  # set by the owner


def _pct(x: float, base: float) -> str:
    return f"{(x / base - 1) * 100:+.1f}%"


@dataclass(frozen=True, slots=True)
class _Chart:
    d1: Bars
    h4: Bars
    ema50: np.ndarray
    atr: np.ndarray
    h4_fast: float
    h4_slow: float
    h4_atr: float
    h4_close: float

    @property
    def h4_down(self) -> bool:
        return self.h4_fast < self.h4_slow and self.h4_close < self.h4_slow

    @property
    def h4_up(self) -> bool:
        return self.h4_fast > self.h4_slow and self.h4_close > self.h4_slow


def _chart(d1: Bars, h4: Bars) -> _Chart:
    if len(d1) < MIN_DAILY or len(h4) < MIN_H4:
        raise NotEnoughDataError(f"{len(d1)} candle harian dan {len(h4)} candle 4 jam")
    return _Chart(
        d1,
        h4,
        ind.ema(d1.close, 50),
        ind.atr(d1.high, d1.low, d1.close, 14),
        float(ind.ema(h4.close, 20)[-1]),
        float(ind.ema(h4.close, 50)[-1]),
        float(ind.atr(h4.high, h4.low, h4.close, 14)[-1]),
        float(h4.close[-1]),
    )


def _since(d1: Bars, ms: int) -> int:
    """Index of the first daily candle that closed after ``ms``."""
    return int(np.searchsorted(d1.close_time, ms, side="right"))


def spot_line(coin: HeldCoin, d1: Bars) -> tuple[float, float]:
    """(first line at the buy, line now) without an invalidation price of the owner."""
    atr = ind.atr(d1.high, d1.low, d1.close, 14)
    k = _since(d1, coin.last_buy_ms)
    at_buy = float(atr[k - 1]) if k > 0 and math.isfinite(float(atr[k - 1])) else float(atr[-1])
    first = max(coin.last_buy_price - STOP_ATR * at_buy, coin.last_buy_price * 0.5)
    top = max([coin.last_buy_price, *d1.close[k:].tolist()])
    return first, max(first, top - TRAIL_ATR * float(atr[-1]))


def _pending(
    active: Mapping[str, str], memory: Mapping[str, Any], last_sell_ms: int | None, now_ms: int
) -> tuple[dict[str, int], list[str]]:
    """Reasons to sell a part, each acted on once: a reason seen before the owner's newest SELL is done until
    it disappears and comes back. Returns (when each was first seen, the ones still to act on)."""
    seen = {k: int(memory.get(k, now_ms)) for k in active}
    todo = [k for k in active if last_sell_ms is None or last_sell_ms < seen[k]]
    return seen, todo


def decide_spot(
    coin: HeldCoin,
    d1: Bars,
    h4: Bars,
    price: float,
    now_ms: int,
    *,
    forecast_down: bool = False,
    previous: Mapping[str, Any] | None = None,
    previous_decision: str | None = None,
) -> Advice:
    """``price`` is the newest closed 15m candle's close; ``previous`` the details of the last advice."""
    c = _chart(d1, h4)
    first, automatic = spot_line(coin, d1)
    own = coin.invalidation
    line = own if own is not None else automatic
    k = _since(d1, coin.last_buy_ms)
    from_buy = slice(max(k - 1, 0), None)
    was_up = bool((d1.close[from_buy] > c.ema50[from_buy]).any())
    below_ema = float(d1.close[-1]) < float(c.ema50[-1])
    broken = was_up and below_ema and c.h4_down
    # once sold on the line, a price hovering around it does not flip the advice back and forth
    margin = RETURN_ATR * c.h4_atr if previous_decision == "FULL_SELL" else 0.0
    under = price < line + margin

    avg = coin.average_cost
    target = avg + TARGET_R * (avg - first) if avg > first else None
    active: dict[str, str] = {}
    if target is not None and price >= target:
        active["target"] = (
            f"Target pertama {price_text(target)} tercapai ({_pct(price, avg)} dari harga rata-rata)."
        )
    if price > avg and c.h4_fast < c.h4_slow and not below_ema:
        active["momentum"] = "Momentum 4 jam melemah (EMA20 di bawah EMA50) saat posisi untung."
    if forecast_down:
        active["forecast"] = "Forecast yang arahnya terbukti berubah turun."
    seen, todo = _pending(active, dict((previous or {}).get("seen") or {}), coin.last_sell_ms, now_ms)

    who = "invalidasi yang kamu isi" if own is not None else "garis stop otomatis"
    details = {
        "line": line,
        "line_source": "owner" if own is not None else "auto",
        "target": target,
        "seen": seen,
        "average_cost": avg,
    }
    trend = "naik" if not below_ema else "turun"
    risks = []
    if below_ema and not broken:
        risks.append("Harga di bawah EMA50 harian: trend harian belum naik sejak dibeli.")
    if price > line and (price - line) < c.h4_atr:
        risks.append(f"Harga tinggal {abs(line / price - 1) * 100:.1f}% di atas {who}.")

    if under or broken:
        reasons = []
        if under:
            reasons.append(
                f"Harga {price_text(price)} di bawah {who} {price_text(line)}."
                if price < line
                else f"Harga {price_text(price)} belum cukup jauh di atas {who} {price_text(line)}."
            )
        if broken:
            reasons.append("Trend rusak: harga tutup di bawah EMA50 harian dan 4 jam sudah downtrend.")
        return Advice("FULL_SELL", reasons, risks, 1.0, details)
    if todo:
        return Advice("PARTIAL_SELL", [active[x] for x in todo], risks, SELL_PART, details)
    reasons = [
        f"Harga {price_text(price)} di atas {who} {price_text(line)} ({_pct(line, price)}).",
        f"Trend harian {trend}, {_pct(price, avg)} dari harga rata-rata.",
    ]
    return Advice("HOLD", reasons, risks, None, details)


@dataclass(frozen=True, slots=True)
class OpenPosition:
    side: int  # +1 long, -1 short
    entry: float
    entry_ms: int
    stop: float | None = None
    target: float | None = None
    liquidation: float | None = None


def decide_position(
    pos: OpenPosition,
    d1: Bars,
    h4: Bars,
    price: float,
    *,
    funding_rate: float | None = None,
    forecast_against: bool = False,
    previous: Mapping[str, Any] | None = None,
    previous_decision: str | None = None,
) -> Advice:
    """HOLD or CLOSE for one futures position. ``price`` is the newest closed 15m futures candle's close.

    A stop or target that was reached stays reached, also when the price comes back: on the exchange the order
    has filled. Another stop or target in the journal, or closing the trade, ends it."""
    c = _chart(d1, h4)
    s = pos.side
    word = "LONG" if s > 0 else "SHORT"
    closing: Decision = "CLOSE_LONG" if s > 0 else "CLOSE_SHORT"
    holding: Decision = "HOLD_LONG" if s > 0 else "HOLD_SHORT"
    memory = previous or {}
    if pos.stop is not None:
        line = pos.stop
    elif memory.get("line_source") == "auto" and memory.get("entry") == pos.entry and memory.get("line"):
        line = float(memory["line"])  # fixed when the position was first seen, so it does not drift
    else:
        atr = ind.atr(h4.high, h4.low, h4.close, 14)
        at = int(np.searchsorted(h4.close_time, pos.entry_ms, side="right")) - 1
        known = at >= 0 and math.isfinite(float(atr[at]))
        line = pos.entry - s * POSITION_STOP_ATR * (float(atr[at]) if known else c.h4_atr)
    who = "stop di Jurnal" if pos.stop is not None else "stop otomatis (belum diisi di Jurnal)"
    result = s * (price / pos.entry - 1) * 100
    k = _since(d1, pos.entry_ms)
    since = slice(max(k - 1, 0), None)
    was_with = bool((s * (d1.close[since] - c.ema50[since]) > 0).any())
    daily_against = s * (float(d1.close[-1]) - float(c.ema50[-1])) < 0
    h4_against = c.h4_down if s > 0 else c.h4_up
    paying = funding_rate is not None and s * funding_rate >= EXTREME_FUNDING

    was = memory if previous_decision == closing else {}
    stopped = s * (price - line) <= 0 or was.get("stopped") == line
    reached = pos.target is not None and (s * (price - pos.target) >= 0 or was.get("reached") == pos.target)
    reasons: list[str] = []
    if stopped:
        side_word = "di bawah" if s > 0 else "di atas"
        reasons.append(
            f"Harga {price_text(price)} sudah {side_word} {who} {price_text(line)}."
            if s * (price - line) <= 0
            else f"Harga sudah menyentuh {who} {price_text(line)} sejak {word} ini dibuka."
        )
    if reached and pos.target is not None:
        reasons.append(f"Target {price_text(pos.target)} tercapai.")
    if pos.liquidation is not None and pos.liquidation > 0:
        room, whole = s * (price - pos.liquidation), s * (pos.entry - pos.liquidation)
        if whole > 0 and room / whole <= NEAR_LIQUIDATION:
            reasons.append(f"Harga sudah dekat perkiraan likuidasi {price_text(pos.liquidation)}.")
    if was_with and daily_against and h4_against:
        reasons.append(f"Trend harian dan 4 jam sudah berbalik melawan {word}.")
    if paying and forecast_against:
        reasons.append("Funding mahal melawan posisi ini dan forecast yang terbukti berbalik arah.")

    risks = []
    if pos.stop is None:
        risks.append("Stop loss belum diisi di Jurnal; yang dipakai stop otomatis 2,5 ATR 4 jam saat entry.")
    if paying and funding_rate is not None:
        risks.append(f"Funding {funding_rate * 100:+.3f}% per settlement dibayar posisi ini.")
    if daily_against:
        risks.append(f"Trend harian melawan {word}.")
    details = {
        "line": line,
        "line_source": "journal" if pos.stop is not None else "auto",
        "result_pct": result,
        "entry": pos.entry,
        "stopped": line if stopped else None,
        "reached": pos.target if reached else None,
    }
    if reasons:
        return Advice(closing, reasons, risks, None, details)
    return Advice(
        holding,
        [
            f"Harga {price_text(price)} belum menyentuh {who} {price_text(line)}.",
            f"Hasil sekarang {result:+.1f}% sebelum leverage.",
        ],
        risks,
        None,
        details,
    )
