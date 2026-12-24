"""Following a mode's PAPER trades on live candles. Pure functions, no database.

A PAPER trade has to be the trade the history test counted, otherwise comparing the two says nothing. So the
rules come from ``modes.py`` and ``rules.py``, and a trade is worked out again from its candles every time
instead of being changed step by step: a restart or a late candle cannot make it drift.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from valtrixo.backtest.positions import (
    ExecutionRules,
    apply_funding,
    entry_price,
    open_position,
    step,
    to_trade,
)
from valtrixo.core.timeframes import DAY_MS
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.forecast.features import Funding
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import ExitPlan

State = Literal["waiting", "open", "closed", "missed"]
GONE_MS = 3 * DAY_MS  # no candles for this long: the coin has stopped trading


@dataclass(slots=True)
class Trade:
    """How far a trade has come. ``result`` is a share of the position's value, after costs."""

    state: State = "waiting"
    entry_ms: int | None = None
    entry: float | None = None
    stop: float | None = None  # where the stop is now
    stop_distance: float | None = None
    targets: list[float] = field(default_factory=list)
    hits: list[str] = field(default_factory=list)
    exit_ms: int | None = None
    exit: float | None = None
    reason: str | None = None  # stop, breakeven, trail, tp…, time, trend, market, gone, zone, invalid, order
    result: float | None = None
    marks: list[tuple[int, float]] = field(default_factory=list)  # results at the end of each day


# --------------------------------------------------------------------------------------- short-term trades
def follow_days(
    b: Bars,
    key: str,
    signal_ms: int,
    first_ms: int,
    price: float,
    atr: float,
    costs: ExecutionRules,
    side: int = 1,
    funding: Funding | None = None,
) -> Trade:
    """A short-term trade on closed 15m candles ``b``, the same as ``records.simulate`` does on history.
    ``first_ms`` is the first candle it may enter on: later than the signal when the signal came late."""
    plan = dr.plan_for(key)
    levels = plan.levels(entry_price(price, costs, side), atr=atr, structure_stop=None, side=side)
    if levels is None:
        return Trade("missed", reason="invalid")
    out = Trade(stop=levels[0], targets=list(levels[1]))
    out.stop_distance = abs(entry_price(price, costs, side) - levels[0]) / entry_price(price, costs, side)
    zone = dr.entry_zone(price, atr, side)
    until = signal_ms + dr.ENTRY_BARS * rec.M15
    n = len(b)
    j = int(np.searchsorted(b.open_time, first_ms))
    while j < n and int(b.open_time[j]) < until:
        o = float(b.open[j])
        what = dr.entry_step(zone, levels[0], side, o, float(b.high[j]), float(b.low[j]))
        if what == "invalid":
            return Trade("missed", reason="invalid", stop=out.stop, targets=out.targets)
        if what == "fill":
            break
        j += 1
    else:
        if n and int(b.open_time[-1]) + rec.M15 >= until:
            return Trade("missed", reason="zone", stop=out.stop, targets=out.targets)
        return out
    held = _hold(
        b, j, plan, signal_ms, int(b.open_time[j]), o, entry_price(o, costs, side), atr, costs, side, funding
    )
    return held or Trade("missed", reason="invalid", stop=out.stop, targets=out.targets)


def follow_order(
    b: Bars,
    key: str,
    signal_ms: int,
    first_ms: int,
    until_ms: int,
    level: float,
    atr: float,
    costs: ExecutionRules,
) -> Trade:
    """A buy order at ``level`` that waits over the closed 15m candles ``b`` in [first, until), and the trade
    it becomes when it is hit; the same as ``modes.DaysCoin.orders`` does on history."""
    plan = dr.plan_for(key)
    entry = entry_price(level, costs, 1)
    levels = plan.levels(entry, atr=atr, structure_stop=None, side=1)
    if levels is None:
        return Trade("missed", reason="invalid")
    out = Trade(stop=levels[0], targets=list(levels[1]), stop_distance=(entry - levels[0]) / entry)
    hit = rec.fill_order(b, first_ms, until_ms, level, atr)
    if hit is None:
        if len(b) and int(b.open_time[-1]) + rec.M15 >= until_ms:
            out.state, out.reason = "missed", "order"
        return out
    rest, price = hit
    at = int(rest.open_time[0])
    held = _hold(rest, 0, plan, signal_ms, at, price, entry_price(price, costs, 1), atr, costs, 1, None)
    return held or Trade("missed", reason="invalid", stop=out.stop, targets=out.targets)


def follow_own(
    b: Bars, key: str, entry_ms: int, entry: float, atr: float, costs: ExecutionRules, side: int = 1
) -> Trade | None:
    """The owner's own position with the exits of a short-term trade, from the time and price they entered at.
    The candle in which they bought is left out: its low may be from before. None when no stop fits."""
    first = int(np.searchsorted(b.open_time, entry_ms))
    return _hold(b, first, dr.plan_for(key), entry_ms, entry_ms, entry, entry, atr, costs, side, None)


def _hold(
    b: Bars,
    j: int,
    plan: ExitPlan,
    signal_ms: int,
    t0: int,
    ref: float,
    entry: float,
    atr: float,
    costs: ExecutionRules,
    side: int,
    funding: Funding | None,
) -> Trade | None:
    """From the entry at ``t0`` over the candles from ``j`` on to the exit, or as far as they go."""
    n = len(b)
    filled = plan.levels(entry, atr=atr, structure_stop=None, side=side)
    if filled is None:
        return None
    stop, targets = filled
    out = Trade("open", t0, entry, stop, abs(entry - stop) / entry, list(targets))
    loss = abs(entry - stop) + (costs.fee + costs.market_cost) * (entry + stop)
    p = open_position(
        symbol="",
        signal_time=signal_ms - rec.M15,
        time=t0,
        ref_open=ref,
        entry=entry,
        stop=stop,
        targets=targets,
        quantity=1 / loss,
        risk_amount=1.0,
        plan=plan,
        rules=costs,
        side=side,
        atr=atr,
    )
    value = entry / loss
    f = int(np.searchsorted(funding.time, t0, side="right")) if funding is not None else 0
    for k in range(j, n):
        t = int(b.open_time[k])
        if funding is not None:
            while f < len(funding.time) and int(funding.time[f]) <= t:
                apply_funding(p, float(funding.rate[f]), float(b.open[k]))
                f += 1
        c = float(b.close[k])
        _fills, reason = step(p, t, float(b.open[k]), float(b.high[k]), float(b.low[k]), c, plan, costs)
        if reason is not None:
            done = to_trade(p, reason)
            out.state, out.reason, out.exit_ms, out.exit = "closed", reason, t + rec.M15, done.exit_price
            out.result = done.r_multiple / value
            break
        if (t + rec.M15) % DAY_MS == 0 or k == n - 1:
            sold = sum(side * (x.price - entry) * x.quantity - x.fee for x in p.fills)
            now = (sold + side * (c - entry) * p.quantity - p.entry_fee - p.funding) / value
            out.result = now
            if (t + rec.M15) % DAY_MS == 0:
                out.marks.append((t + rec.M15, now))
    out.hits = list(p.targets_hit)
    out.stop = max(p.stop, p.next_stop or p.stop) if side > 0 else min(p.stop, p.next_stop or p.stop)
    return out


# ---------------------------------------------------------------------------------------- long-term trades
def follow_weeks(
    d1: Bars,
    today: Bars,
    signal_ms: int,
    first_ms: int,
    atr: float,
    market: mo.Market,
    costs: ExecutionRules,
    entered: tuple[int, float] | None = None,
) -> Trade:
    """A long-term trade on closed daily candles, as ``modes.weeks_trades`` does on history. ``today`` holds
    the 15m candles since the newest daily one, so a stop that is hit is known before the day ends.
    ``entered`` is the time and price (before costs) of an entry that is already known."""
    bars = np.flatnonzero(today.open_time >= first_ms)
    j = int(np.searchsorted(d1.open_time, signal_ms))
    if entered is not None:
        start, ref = entered
    elif len(bars):
        start, ref = int(today.open_time[bars[0]]), float(today.open[bars[0]])
    elif j < len(d1) and int(d1.open_time[j]) == signal_ms:
        start, ref = max(first_ms, signal_ms), float(d1.open[j])
    else:
        return Trade()
    stop = ref - mo.WEEKS_STOP_ATR * atr
    distance = 1 - stop / ref
    if not mo.MIN_STOP < distance < mo.MAX_STOP:
        return Trade("missed", reason="invalid", stop=stop)
    entry = ref * (1 + costs.market_cost)

    def value(price: float) -> float:
        return (price * (1 - costs.market_cost) * (1 - costs.fee) - entry * (1 + costs.fee)) / entry

    out = Trade("open", start, entry, stop, distance)

    def close(price: float, at: int, reason: str) -> Trade:
        out.state, out.exit, out.exit_ms, out.reason = "closed", price, at, reason
        out.result = value(price)
        return out

    ends = d1.open_time + DAY_MS
    up = mo.horizons_up(d1.close)
    strong = market.at(ends, 1)
    for k in range(j, len(d1)):
        if float(d1.open[k]) <= stop:
            return close(float(d1.open[k]), int(d1.open_time[k]), "stop")
        if float(d1.low[k]) <= stop:
            return close(stop, int(ends[k]), "stop")
        if up[k] <= mo.LEAVE_AT or not strong[k]:
            after = np.flatnonzero(today.open_time == ends[k])
            price = (
                float(d1.open[k + 1])
                if k + 1 < len(d1)
                else float(today.open[after[0]])
                if len(after)
                else float(d1.close[k])
            )
            return close(price, int(ends[k]), "market" if not strong[k] else "trend")
        out.result = value(float(d1.close[k]))
        out.marks.append((int(ends[k]), out.result))
    for i in bars.tolist():
        if float(today.low[i]) <= stop:
            return close(min(stop, float(today.open[i])), int(today.open_time[i]) + rec.M15, "stop")
        out.result = value(float(today.close[i]))
    return out


def follow_trend(
    d1: Bars,
    today: Bars,
    signal_ms: int,
    first_ms: int,
    atr: float,
    side: int,
    rule: mo.TrendRule,
    costs: ExecutionRules,
    entered: tuple[int, float] | None = None,
    funding: Funding | None = None,
) -> Trade:
    """A trade of the BTC and ETH mode, as ``trend.trades`` does it on history: ``d1`` are closed daily
    candles from long before the signal, ``today`` the 15m candles since the newest of them, so a stop is
    known before the day ends. ``entered`` is the time and price (before costs) of a known entry."""
    bars = np.flatnonzero(today.open_time >= first_ms)
    j = int(np.searchsorted(d1.open_time, signal_ms))
    if entered is not None:
        start, ref = entered
    elif len(bars):
        start, ref = int(today.open_time[bars[0]]), float(today.open[bars[0]])
    elif j < len(d1) and int(d1.open_time[j]) == signal_ms:
        start, ref = max(first_ms, signal_ms), float(d1.open[j])
    else:
        return Trade()
    stop = tr.stop_of(ref, atr, side)
    distance = abs(1 - stop / ref)
    if not mo.MIN_STOP < distance < mo.MAX_STOP:
        return Trade("missed", reason="invalid", stop=stop)
    out = Trade("open", start, ref * (1 + side * costs.market_cost), stop, distance)

    def close(price: float, at: int, reason: str) -> Trade:
        out.state, out.exit, out.exit_ms, out.reason = "closed", price, at, reason
        out.result = tr.result(ref, price, side, costs) - tr.paid(funding, start, at, side)
        return out

    def beyond(price: float) -> bool:
        return side * (price - stop) <= 0

    ends = d1.open_time + DAY_MS
    vote = tr.votes(d1.close, rule.days)
    for k in range(j, len(d1)):
        if beyond(float(d1.open[k])):
            return close(float(d1.open[k]), int(d1.open_time[k]), "stop")
        if beyond(float(d1.low[k] if side > 0 else d1.high[k])):
            return close(stop, int(ends[k]), "stop")
        if tr.wanted(int(vote[k]), side, rule) != side:
            after = np.flatnonzero(today.open_time == ends[k])
            price = (
                float(d1.open[k + 1])
                if k + 1 < len(d1)
                else float(today.open[after[0]])
                if len(after)
                else float(d1.close[k])
            )
            return close(price, int(ends[k]), "trend")
        out.result = tr.result(ref, float(d1.close[k]), side, costs)
        out.marks.append((int(ends[k]), out.result))
    for i in bars.tolist():
        if beyond(float(today.low[i] if side > 0 else today.high[i])):
            o = float(today.open[i])
            return close(o if beyond(o) else stop, int(today.open_time[i]) + rec.M15, "stop")
        out.result = tr.result(ref, float(today.close[i]), side, costs)
    return out


def _from_entry(d1: Bars, m15: Bars, entry_ms: int, entry: float) -> tuple[Bars, Bars, int]:
    """Candles for a position the owner entered themselves: of that day only what came after the purchase
    counts, from the 15m candles, or nothing when those are gone already."""
    day = entry_ms // DAY_MS * DAY_MS
    after = (m15.open_time >= entry_ms) & (m15.open_time < day + DAY_MS)
    j = int(np.searchsorted(d1.open_time, day))
    if j < len(d1) and int(d1.open_time[j]) == day:
        o, high, low = d1.open.copy(), d1.high.copy(), d1.low.copy()
        o[j] = entry
        low[j] = min(entry, float(m15.low[after].min()) if after.any() else entry)
        high[j] = max(entry, float(m15.high[after].max()) if after.any() else entry)
        d1 = Bars(d1.timeframe, d1.open_time, o, high, low, d1.close, d1.volume)
    newest = int(d1.open_time[-1]) + DAY_MS if len(d1) else 0
    keep = m15.open_time >= max(entry_ms, newest)
    prices = (x[keep] for x in (m15.open, m15.high, m15.low, m15.close, m15.volume))
    return d1, Bars(m15.timeframe, m15.open_time[keep], *prices), day


def follow_own_trend(
    d1: Bars,
    m15: Bars,
    entry_ms: int,
    entry: float,
    atr: float,
    side: int,
    rule: mo.TrendRule,
    costs: ExecutionRules,
) -> Trade:
    """The owner's own position with the exits of the BTC and ETH mode."""
    d1, today, day = _from_entry(d1, m15, entry_ms, entry)
    return follow_trend(d1, today, day, entry_ms, atr, side, rule, costs, (entry_ms, entry))


def follow_own_weeks(
    d1: Bars, m15: Bars, entry_ms: int, entry: float, atr: float, market: mo.Market, costs: ExecutionRules
) -> Trade:
    """The owner's own position with the exits of a long-term trade."""
    d1, today, day = _from_entry(d1, m15, entry_ms, entry)
    return follow_weeks(d1, today, day, entry_ms, atr, market, costs, (entry_ms, entry))


def stopped_trading(t: Trade, last_price: float, last_ms: int, now_ms: int) -> Trade:
    """A trade whose coin has no candles any more is valued at its last price, as in the history test."""
    if t.state != "open" or now_ms - last_ms < GONE_MS or t.result is None:
        return t
    t.state, t.exit, t.exit_ms, t.reason = "closed", last_price, last_ms, "gone"
    return t


# -------------------------------------------------------------------------------------------- the account
@dataclass(frozen=True, slots=True)
class Held:
    value: float  # of the starting money
    result: float  # so far, or final
    open: bool


def position_value(held: Sequence[Held], stop_distance: float, risk: float = mo.RISK) -> tuple[float, float]:
    """(value of a new position, what the account is worth), both in units of the starting money, by the
    limits of the history test. A value of 0 means there is no room."""
    total = 1 + sum(h.value * h.result for h in held)
    running = [h for h in held if h.open]
    if len(running) >= mo.MAX_POSITIONS or total <= 0 or stop_distance <= 0:
        return 0.0, total
    room = mo.MAX_VALUE * total - sum(h.value for h in running)
    value = min(total * risk / stop_distance, total * mo.MAX_PER_COIN, room)
    return (value if value > 0.005 * total else 0.0), total


@dataclass(frozen=True, slots=True)
class Counted:
    """A trade as the account sees it: its value, its result, and its results at the end of each day."""

    value: float
    entry_ms: int
    exit_ms: int | None
    result: float
    marks: Sequence[tuple[int, float]]


def account_days(trades: Sequence[Counted], start: int, end: int) -> list[float]:
    """What the account is worth at the end of every day in [start, end], starting at 1."""
    out = []
    for day in range((start // DAY_MS + 1) * DAY_MS, end + 1, DAY_MS):
        worth = 1.0
        for t in trades:
            if t.exit_ms is not None and t.exit_ms <= day:
                worth += t.value * t.result
            elif t.entry_ms <= day:
                worth += t.value * next((x for ms, x in reversed(t.marks) if ms <= day), 0.0)
        out.append(worth)
    return out


# ------------------------------------------------------------------------------------------- potential
def potential_for(report: Mapping[str, Any], stop_distance: float) -> dict[str, Any] | None:
    """What trades of this mode usually did, scaled to this coin's stop. None when the report has no figures,
    or found that they were not right before. History, not a promise."""
    p = report.get("potential")
    if not p or not p.get("stop_pct") or mo.POTENTIAL_CHECK in mo.missed(report):
        return None
    k = stop_distance * 100 / abs(float(p["stop_pct"]))
    return {
        "up_pct": [round(x * k, 2) for x in p["up_pct"]],
        "down_pct": [round(x * k, 2) for x in p["down_pct"]],
        "up_days": [round(x, 1) for x in p["up_days"]],
        "down_days": [round(x, 1) for x in p["down_days"]],
        "win": round(float(p["win"]), 3),
        "trades": int(p["trades"]),
    }
