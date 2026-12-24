"""Coins held for months or years. Pure functions on closed daily candles.

The general advice (``holdings.py``) is a stop below the price: in history it sold most coins within three
weeks, which is of no use to someone who holds for years. What a coin is held for is therefore asked, and a
coin held for the long term follows one market-wide rule instead:

- **hold** while BTC is above its 200-day average, or while BTC is cheap: its price below what its holders
  paid for it on average (MVRV, price over realized price, below 1);
- **out** while neither holds, and back in as soon as one does.

Both conditions have some room, so that a price hovering around a line does not turn the advice every day. The
rule looks at BTC only. Measures of the coin itself (addresses, transactions, new supply, its own MVRV,
momentum) were tested as well and are shown, but not used: what they said about later returns changed sign
between 2016-2021 and 2022-2026.

``history_test`` measures the rule against simply holding and against the general advice, on the largest coins
of every month since 2019, delisted ones included. The rule gives advice to sell only while that test supports
it.

``price_range`` is a range, not a direction: nothing tried here predicted the direction better than "today's
price". The range assumes nothing but the coin's own volatility, and ``history_test`` counts how often prices
ended inside it.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from valtrixo.core.text import price_text
from valtrixo.core.timeframes import DAY_MS
from valtrixo.decision import modes as mo
from valtrixo.decision.holdings import STOP_ATR, TRAIL_ATR, Advice, HeldCoin
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars

VERSION = "1.0"  # a changed rule gets a new version, so that its test is not mixed with the old one's
KEY = "holding:long"  # of its test in ``setup_records``

ROOM = 0.02  # BTC has to close this far beyond its average to change sides
CHEAP_BELOW, CHEAP_UNTIL = 1.0, 1.1  # MVRV: cheap from below the first, until above the second
FRESH_DAYS = 4  # an older MVRV is not used
VOLATILITY_DAYS, MIN_VOLATILITY_DAYS = 365, 90
RANGE_DAYS = (90, 180, 365)
RANGE_Z = 1.2816  # four of five outcomes
YEAR = 365

F64 = NDArray[np.float64]
Bits = NDArray[np.bool_]

Purpose = Literal["short", "long", "keep"]
Kind = Literal["healthy", "cheap", "weak", "unknown"]


# -------------------------------------------------------------------------------------------- the market
@dataclass(frozen=True, slots=True)
class Regimes:
    """Per daily BTC candle, what was known at its close."""

    ends: NDArray[np.int64]  # ms, the close
    healthy: Bits
    cheap: Bits
    known: Bits  # the average exists, and so does a fresh MVRV wherever it decides
    distance: F64  # from the average, a fraction
    mvrv: F64

    @property
    def hold(self) -> Bits:
        return self.healthy | self.cheap

    def at(self, ms: int) -> int:
        """Index of the newest candle that had closed at ``ms``; -1 when there is none."""
        return int(np.searchsorted(self.ends, ms, side="right")) - 1


def regimes(btc: Bars, mvrv: Mapping[int, float]) -> Regimes:
    """``mvrv`` by the start of its day in ms. A day's value is published in the course of the next one, so a
    close is judged with the value of the day before."""
    n = len(btc)
    average = ind.sma(btc.close, mo.MARKET_DAYS) if n else np.empty(0)
    healthy, cheap, known = (np.zeros(n, dtype=bool) for _ in range(3))
    used = np.full(n, np.nan)
    up = low = False
    for i in range(n):
        day = int(btc.open_time[i])
        for back in range(1, FRESH_DAYS + 1):
            value = mvrv.get(day - back * DAY_MS)
            if value is not None and math.isfinite(value) and value > 0:
                used[i] = value
                break
        if math.isfinite(used[i]):
            low = used[i] < (CHEAP_UNTIL if low else CHEAP_BELOW)
        if not math.isfinite(average[i]):
            continue
        up = btc.close[i] > average[i] * ((1 - ROOM) if up else (1 + ROOM))
        healthy[i] = up
        cheap[i] = low and math.isfinite(used[i])
        known[i] = up or math.isfinite(used[i])
    with np.errstate(invalid="ignore"):
        distance = btc.close / average - 1 if n else np.empty(0)
    return Regimes(btc.close_time + 1, healthy, cheap, known, distance, used)


@dataclass(frozen=True, slots=True)
class MarketNow:
    kind: Kind
    since: int  # ms: when this answer (hold or not) began
    distance_pct: float
    mvrv: float | None

    @property
    def hold(self) -> bool:
        return self.kind in ("healthy", "cheap")


def market_now(r: Regimes) -> MarketNow | None:
    """The newest close. None before the average exists."""
    if not len(r.ends) or not math.isfinite(r.distance[-1]):
        return None
    kind: Kind = "healthy" if r.healthy[-1] else "cheap" if r.cheap[-1] else "weak"
    if not r.known[-1]:
        kind = "unknown"
    same = (r.hold == r.hold[-1]) & np.isfinite(r.distance)
    changed = np.flatnonzero(~same)
    first = int(changed[-1]) + 1 if len(changed) else 0
    mvrv = float(r.mvrv[-1])
    return MarketNow(
        kind,
        int(r.ends[first]),
        float(r.distance[-1]) * 100,
        mvrv if math.isfinite(mvrv) else None,
    )


# --------------------------------------------------------------------------------------------- the advice
def _comma(x: float, digits: int = 0) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def market_words(m: MarketNow) -> str:
    side = "di atas" if m.distance_pct > 0 else "di bawah"
    text = f"BTC {_comma(abs(m.distance_pct))}% {side} rata-rata 200 harinya"
    if m.mvrv is not None:
        text += f", dan harganya {_comma(m.mvrv, 2)}x harga beli rata-rata semua pemiliknya (MVRV)"
    return text + "."


KIND_WORDS: dict[Kind, str] = {
    "healthy": "Pasar sehat, jadi aturan jangka panjang bilang pegang.",
    "cheap": "BTC lebih murah dari harga beli rata-rata pemiliknya. Di titik begini aturan jangka panjang "
    "bilang pegang, bukan jual.",
    "weak": "BTC lemah dan belum murah, jadi aturan jangka panjang bilang di luar pasar dulu.",
    "unknown": "Data on-chain BTC telat, jadi aturan jangka panjang belum bisa menilai.",
}
NOT_SAFE = "Pegang bukan berarti aman: di pasar seperti ini harga masih bisa turun jauh dulu."


def _details(coin: HeldCoin, purpose: Purpose, m: MarketNow | None) -> dict[str, Any]:
    return {
        "purpose": purpose,
        "line": coin.invalidation,
        "line_source": "owner" if coin.invalidation is not None else None,
        "target": None,
        "average_cost": coin.average_cost,
        "market": m.kind if m is not None else None,
        "market_since": m.since if m is not None else None,
        "mvrv": m.mvrv if m is not None else None,
        "distance_pct": m.distance_pct if m is not None else None,
    }


def decide_long(coin: HeldCoin, m: MarketNow | None, price: float, supported: bool) -> Advice:
    """HOLD or FULL_SELL. ``supported``: the rule passed its history test on this server; without that it
    gives no advice to sell."""
    details = _details(coin, "long", m)
    own = coin.invalidation
    if own is not None and price < own:
        why = f"Harga {price_text(price)} di bawah batas yang kamu isi, {price_text(own)}."
        return Advice("FULL_SELL", [why], [], 1.0, details)
    if m is None or m.kind == "unknown":
        late = KIND_WORDS["unknown"] if m is not None else "Histori BTC belum cukup buat menilai pasarnya."
        return Advice("HOLD", [late, "Sampai datanya ada, tidak ada saran jual."], [], None, details)
    reasons = [market_words(m), KIND_WORDS[m.kind]]
    if m.hold:
        return Advice("HOLD", reasons, [NOT_SAFE] if m.kind == "cheap" else [], None, details)
    if not supported:
        note = "Aturan ini belum lolos uji histori di server ini, jadi belum ada saran jual."
        return Advice("HOLD", reasons, [note], None, details)
    back = "Kamu dikabari begitu aturannya bilang masuk lagi."
    return Advice("FULL_SELL", reasons, [back], 1.0, details)


def decide_keep(coin: HeldCoin, m: MarketNow | None, price: float) -> Advice:
    """Always HOLD: the owner chose to keep it whatever happens. What is risky about it is still said."""
    risks = []
    if m is not None and m.kind != "unknown":
        risks.append(f"{market_words(m)} {NOT_SAFE}" if m.kind != "healthy" else market_words(m))
    own = coin.invalidation
    if own is not None and price < own:
        risks.append(f"Harga {price_text(price)} di bawah batas yang kamu isi, {price_text(own)}.")
    change = f"{(price / coin.average_cost - 1) * 100:+.1f}%".replace(".", ",")
    reasons = [
        "Kamu pilih Simpan, jadi tidak ada saran jual.",
        f"Harga sekarang {change} dari harga rata-ratamu.",
    ]
    return Advice("HOLD", reasons, risks, None, _details(coin, "keep", m))


# ---------------------------------------------------------------------------------------------- the range
def volatility(close: F64) -> float | None:
    """Daily, over the last year. None with less than three months of it."""
    steps = np.clip(np.diff(np.log(close[-VOLATILITY_DAYS - 1 :])), -0.7, 0.7)
    if len(steps) < MIN_VOLATILITY_DAYS:
        return None
    return float(np.sqrt(np.mean(steps**2)))


def price_range(price: float, sigma: float, days: int) -> tuple[float, float]:
    """Where the price ends after ``days`` in about four of five cases."""
    half = RANGE_Z * sigma * math.sqrt(days)
    return price * math.exp(-half), price * math.exp(half)


# ----------------------------------------------------------------------------------------------- the test
TEST_COINS = 20  # the largest of the month, by what was traded in the month before
RANGE_COINS = 50
BEST = 5.0  # a year's result counts as at most +500%: one coin that did fifty times must not decide
GONE = 0.3  # what is left of the last price of a coin that stops trading
MIN_BUYS = 200
WAYS = ("hold", "general", "long")
INSIDE = (0.70, 0.95)  # share of outcomes inside a range that should hold 80%: outside this it is not shown


def month_starts(start: int, end: int) -> list[int]:
    out: list[int] = []
    at = datetime.fromtimestamp(start / 1000, UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while True:
        ms = int(at.timestamp() * 1000)
        if ms >= end:
            return out
        if ms >= start:
            out.append(ms)
        at = at.replace(year=at.year + at.month // 12, month=at.month % 12 + 1)


def _prices(b: Bars, first: int, days: int) -> F64:
    """The closes of ``days`` + 1 days from the candle ``first`` on; a coin that is gone keeps a rest."""
    out = np.empty(days + 1)
    start = int(b.open_time[first])
    at = ((b.open_time[first : first + days + 1] - start) // DAY_MS).astype(int)
    inside = at <= days
    at, close = at[inside], b.close[first : first + days + 1][inside]
    out[:] = np.nan
    out[at] = close
    last = int(at[-1])
    seen = np.maximum.accumulate(np.where(np.isfinite(out), np.arange(days + 1), 0))
    out = out[seen]
    if last < days - 20:
        out[last + 1 :] = out[last] * GONE
    return out


def _switched(price: F64, hold: Bits, cost: float) -> F64:
    """The value of a position that is held only on the days after a close at which ``hold`` was true."""
    held = hold[:-1]
    growth = np.where(held, price[1:] / price[:-1], 1.0)
    changed = np.concatenate([[held[0]], held[1:] != held[:-1]])
    value: F64 = np.cumprod(growth * (1 - cost * changed))
    return value


def _general(price: F64, ema: F64, atr: F64, cost: float) -> F64:
    """``holdings.py`` on daily closes, without its sales of a part."""
    bought = price[0]
    line = max(bought - STOP_ATR * atr[0], bought * 0.5)
    top, was_up = bought, price[0] > ema[0]
    for i in range(1, len(price)):
        top = max(top, price[i])
        if price[i] < max(line, top - TRAIL_ATR * atr[i]) or (was_up and price[i] < ema[i]):
            out: F64 = price[1:] / bought * (1 - 2 * cost)
            out[i - 1 :] = out[i - 1]
            return out
        was_up = was_up or price[i] > ema[i]
    kept: F64 = price[1:] / bought * (1 - cost)
    return kept


def _fall(value: F64) -> float:
    path = np.concatenate([[1.0], value])
    return float(np.max(1 - path / np.maximum.accumulate(path)))


def _figures(rows: Sequence[tuple[float, float]]) -> dict[str, float]:
    r = np.minimum(np.array([x[0] for x in rows]), BEST)
    return {
        "average_pct": float(r.mean()) * 100,
        "middle_pct": float(np.median(r)) * 100,
        "worst_tenth_pct": float(np.percentile(r, 10)) * 100,
        "won": float((r > 0).mean()),
        "fall_pct": float(np.median([x[1] for x in rows])) * 100,
    }


def cheap_spells(btc: Bars, r: Regimes) -> list[dict[str, Any]]:
    """Every time BTC became cheap, and what its price did after that."""
    out = []
    last = -(10**9)
    for i in np.flatnonzero(r.cheap).tolist():
        if i - last > 120:  # the same bottom otherwise
            after = btc.close[i + 1 : i + 1 + YEAR]
            out.append(
                {
                    "at": int(r.ends[i]),
                    "price": float(btc.close[i]),
                    "after_pct": {
                        str(d): float(btc.close[i + d] / btc.close[i] - 1) * 100
                        for d in RANGE_DAYS
                        if i + d < len(btc)
                    },
                    "deepest_pct": min(float(after.min() / btc.close[i] - 1) * 100, 0.0)
                    if len(after)
                    else None,
                }
            )
        last = i
    return out


@dataclass
class _Ranges:
    inside: dict[int, list[tuple[int, bool]]] = field(default_factory=lambda: {d: [] for d in RANGE_DAYS})

    def report(self, half: int) -> list[dict[str, Any]]:
        out = []
        for days, rows in self.inside.items():
            parts = [[ok for at, ok in rows if (at >= half) == late] for late in (False, True)]
            shares = [float(np.mean(p)) if len(p) >= MIN_BUYS else None for p in parts]
            out.append(
                {
                    "days": days,
                    "cases": len(rows),
                    "inside": float(np.mean([ok for _at, ok in rows])) if rows else None,
                    "halves": shares,
                    "passed": all(s is not None and INSIDE[0] <= s <= INSIDE[1] for s in shares),
                }
            )
        return out


def history_test(
    daily: Mapping[str, Bars],
    largest: Mapping[int, Mapping[str, Sequence[tuple[int, int]]]],
    btc: Bars,
    mvrv: Mapping[int, float],
    start: int,
    end: int,
    cost: float,
) -> dict[str, Any]:
    """Bought on the first of every month and looked at a year later. ``largest``: the spans in which each
    coin was among the ``TEST_COINS`` and the ``RANGE_COINS`` largest. ``cost`` is that of one purchase or
    sale."""
    r = regimes(btc, mvrv)
    rows: dict[str, list[tuple[int, float, float]]] = {w: [] for w in WAYS}
    ranges = _Ranges()
    months = month_starts(start, end)
    for symbol, b in daily.items():
        if len(b) < MIN_VOLATILITY_DAYS + 2:
            continue
        ema, atr = ind.ema(b.close, 50), ind.atr(b.high, b.low, b.close, 14)
        for at in months:
            i = int(np.searchsorted(b.open_time, at)) - 1  # the close at this moment
            if i < MIN_VOLATILITY_DAYS or int(b.open_time[i]) != at - DAY_MS:
                continue
            m = r.at(at)
            if _within(largest[TEST_COINS].get(symbol, ()), at) and at + YEAR * DAY_MS <= end:
                if m < 0 or m + YEAR >= len(r.ends) or not r.known[m] or not math.isfinite(atr[i]):
                    continue
                price = _prices(b, i, YEAR)
                pad = np.minimum(np.arange(i, i + YEAR + 1), len(b) - 1)
                values = {
                    "hold": price[1:] / price[0] * (1 - cost),
                    "general": _general(price, ema[pad], atr[pad], cost),
                    "long": _switched(price, r.hold[m : m + YEAR + 1], cost),
                }
                for way, v in values.items():
                    rows[way].append((at, float(v[-1]) - 1, _fall(v)))
            if _within(largest[RANGE_COINS].get(symbol, ()), at):
                sigma = volatility(b.close[: i + 1])
                if sigma is None:
                    continue
                for days in RANGE_DAYS:
                    if at + days * DAY_MS > end:
                        continue
                    low, high = price_range(float(b.close[i]), sigma, days)
                    final = float(_prices(b, i, days)[-1])
                    ranges.inside[days].append((at, low <= final <= high))
    return _report(rows, ranges, cheap_spells(btc, r), start, end)


def _within(spans: Iterable[tuple[int, int]], at: int) -> bool:
    return any(a <= at < z for a, z in spans)


def _report(
    rows: dict[str, list[tuple[int, float, float]]],
    ranges: _Ranges,
    spells: list[dict[str, Any]],
    start: int,
    end: int,
) -> dict[str, Any]:
    moments = sorted({at for at, _r, _f in rows["hold"]})
    half = moments[len(moments) // 2] if moments else start
    ways = {w: _figures([(x, f) for _at, x, f in got]) for w, got in rows.items()} if moments else {}
    halves = [
        {w: _figures([(x, f) for at, x, f in got if (at >= half) == late]) for w, got in rows.items()}
        for late in (False, True)
        if any((at >= half) == late for at in moments)
    ]
    n = len(rows["hold"])
    checks = [{"code": "enough", "passed": n >= MIN_BUYS}]
    if ways:
        hold, general, long = (ways[w] for w in WAYS)
        checks += [
            {"code": "middle", "passed": long["middle_pct"] >= hold["middle_pct"]},
            {"code": "worst", "passed": long["worst_tenth_pct"] > hold["worst_tenth_pct"]},
            {"code": "general", "passed": long["average_pct"] > general["average_pct"]},
            {
                "code": "halves",
                "passed": len(halves) == 2
                and all(h["long"]["worst_tenth_pct"] >= h["hold"]["worst_tenth_pct"] for h in halves),
            },
        ]
    return {
        "from": start,
        "to": end,
        "half": half,
        "buys": n,
        "months": len(moments),
        "ways": ways,
        "halves": halves,
        "checks": checks,
        "verdict": "passed" if len(checks) > 1 and all(c["passed"] for c in checks) else "failed",
        "ranges": ranges.report(half),
        "spells": spells,
    }
