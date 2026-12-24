"""Following an opportunity from its signal to its end. Pure functions, no database.

Every opportunity gets the exits and the costs that the history test uses for its strategy, whether it became
a signal or not. Otherwise the results of rejected and issued ones could not be compared. The rules are not
written again here: the entry zone, the exit plan, the bar-by-bar step and the costs are the ones of
``decision.rules``, ``backtest.positions`` and ``decision.paper``.

Like the PAPER trades, an opportunity is worked out again from its candles every time instead of being changed
step by step, so a restart or a late candle cannot make it drift.

- ``plan``: short-term strategies. Entry within four hours, at the open of a 15m candle inside the zone; the
  strategy's own stop, targets, break-even, trail and holding time (``records.simulate``).
- ``weeks``: the long-term Spot rule (``paper.follow_weeks``).
- ``trend``: the BTC and ETH futures rule (``paper.follow_trend``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from valtrixo.backtest.positions import (
    ExecutionRules,
    Position,
    apply_funding,
    entry_price,
    open_position,
    step,
    to_trade,
)
from valtrixo.core.timeframes import DAY_MS
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.forecast.features import Funding
from valtrixo.signals.bars import Bars

ENTRY_MS = dr.ENTRY_BARS * rec.M15


@dataclass(frozen=True, slots=True)
class Step:
    """Something that happened, by the candle's time and not by when it was noticed."""

    stage: str  # entry, tp1, tp2, closed or missed
    at_ms: int
    price: float | None


@dataclass(slots=True)
class Path:
    """How far an opportunity has come. ``result`` is a share of the position's value, after every cost."""

    state: pp.State = "waiting"
    entry_ms: int | None = None
    entry_ref: float | None = None  # the market price
    entry: float | None = None  # what was paid, with spread and slippage
    stop: float | None = None
    stop_distance: float | None = None
    targets: list[float] = field(default_factory=list)
    hits: list[str] = field(default_factory=list)
    end_ms: int | None = None
    exit: float | None = None
    reason: str | None = None
    result: float | None = None
    result_r: float | None = None
    funding: float | None = None
    best: float | None = None
    worst: float | None = None
    steps: list[Step] = field(default_factory=list)

    @property
    def over(self) -> bool:
        return self.state in ("closed", "missed")


def costs_dict(c: ExecutionRules) -> dict[str, Any]:
    return {
        "fee": c.fee,
        "market_cost": c.market_cost,
        "trade_through": c.trade_through,
        "bar_ms": c.bar_ms,
        "maker_fee": c.maker_fee,
    }


def costs_from(d: dict[str, Any]) -> ExecutionRules:
    return ExecutionRules(**d)


def loss_at_stop(entry: float, stop: float, costs: ExecutionRules) -> float:
    """1R: what a stop loses, costs included, per unit. The same as in the history test and live sizing."""
    return abs(entry - stop) + (costs.fee + costs.market_cost) * (entry + stop)


# ------------------------------------------------------------------------------------ short-term strategies
def follow_plan(
    b: Bars,
    key: str,
    side: int,
    signal_ms: int,
    price: float,
    atr: float,
    structure: float | None,
    costs: ExecutionRules,
    funding: Funding | None = None,
) -> Path:
    """An opportunity of a short-term strategy on the closed 15m candles ``b``. ``signal_ms`` is the close of
    the candle it was decided on: the next candle is the first it may enter on."""
    plan = dr.plan_for(key)
    expected = entry_price(price, costs, side)
    levels = plan.levels(expected, atr=atr, structure_stop=structure, side=side) if atr > 0 else None
    if levels is None:
        return _missed(Path(), signal_ms, "invalid")
    out = Path(stop=levels[0], targets=list(levels[1]), stop_distance=abs(expected - levels[0]) / expected)
    zone = dr.entry_zone(price, atr, side)
    until = signal_ms + ENTRY_MS
    n = len(b)
    j = int(np.searchsorted(b.open_time, signal_ms))
    while j < n and int(b.open_time[j]) < until:
        t, o = int(b.open_time[j]), float(b.open[j])
        what = dr.entry_step(zone, levels[0], side, o, float(b.high[j]), float(b.low[j]))
        if what == "invalid":
            return _missed(out, t + rec.M15, "invalid")
        if what == "fill":
            break
        j += 1
    else:
        seen = n > 0 and int(b.open_time[-1]) + rec.M15 >= until
        return _missed(out, until, "zone") if seen else out
    return _hold(b, j, key, side, signal_ms, atr, structure, costs, funding, out)


def _missed(out: Path, at_ms: int, reason: str) -> Path:
    out.state, out.reason, out.end_ms = "missed", reason, at_ms
    out.steps.append(Step("missed", at_ms, None))
    return out


def _hold(
    b: Bars,
    j: int,
    key: str,
    side: int,
    signal_ms: int,
    atr: float,
    structure: float | None,
    costs: ExecutionRules,
    funding: Funding | None,
    before: Path,
) -> Path:
    """From the entry at the open of candle ``j`` to the exit, or as far as the candles go."""
    plan = dr.plan_for(key)
    t0, ref = int(b.open_time[j]), float(b.open[j])
    entry = entry_price(ref, costs, side)
    filled = plan.levels(entry, atr=atr, structure_stop=structure, side=side)
    if filled is None:
        return _missed(before, t0, "invalid")
    stop, targets = filled
    out = Path("open", t0, ref, entry, stop, abs(entry - stop) / entry, list(targets))
    out.steps.append(Step("entry", t0, entry))
    loss = loss_at_stop(entry, stop, costs)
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
    for k in range(j, len(b)):
        t = int(b.open_time[k])
        if funding is not None:
            while f < len(funding.time) and int(funding.time[f]) <= t:
                apply_funding(p, float(funding.rate[f]), float(b.open[k]))
                f += 1
        c = float(b.close[k])
        fills, reason = step(p, t, float(b.open[k]), float(b.high[k]), float(b.low[k]), c, plan, costs)
        out.steps += [Step(x.reason, t + rec.M15, x.price) for x in fills if x.reason in p.targets_hit]
        if reason is not None:
            done = to_trade(p, reason)
            out.state, out.reason, out.end_ms, out.exit = "closed", reason, t + rec.M15, done.exit_price
            out.result = done.r_multiple / value
            out.steps.append(Step("closed", t + rec.M15, done.exit_price))
            break
        if k == len(b) - 1:
            sold = sum(side * (x.price - entry) * x.quantity - x.fee for x in p.fills)
            out.result = (sold + side * (c - entry) * p.quantity - p.entry_fee - p.funding) / value
    if out.result is not None:
        out.result_r = out.result * value
    out.funding = p.funding / value if funding is not None else None
    out.hits = list(p.targets_hit)
    out.best, out.worst = _reach(p, ref)
    out.stop = max(p.stop, p.next_stop or p.stop) if side > 0 else min(p.stop, p.next_stop or p.stop)
    return out


def _reach(p: Position, ref: float) -> tuple[float, float]:
    """The furthest the price went for and against the trade, as shares of the market price at the entry."""
    up, down = p.highest / ref - 1, p.lowest / ref - 1
    return (up, down) if p.side > 0 else (-down, -up)


# -------------------------------------------------------------------------------------- daily-decided rules
def always(d1: Bars) -> mo.Market:
    """A market filter that never sells: for a long-term opportunity that the filter itself rejected, which
    it would otherwise end on its first day."""
    n = mo.MARKET_DAYS + len(d1)
    first = int(d1.open_time[-1]) + DAY_MS if len(d1) else 0
    ends = first - np.arange(n - 1, -1, -1, dtype=np.int64) * DAY_MS
    return mo.Market(ends, np.ones(n, dtype=bool))


def _since(m15: Bars, d1: Bars) -> Bars:
    """The 15m candles after the newest daily one."""
    first = int(np.searchsorted(m15.open_time, int(d1.open_time[-1]) + DAY_MS)) if len(d1) else 0
    values = (v[first:] for v in (m15.open, m15.high, m15.low, m15.close, m15.volume))
    return Bars(m15.timeframe, m15.open_time[first:], *values)


def _entered(d1: Bars, m15: Bars, signal_ms: int) -> tuple[int, float] | None:
    """Time and price of the entry: the open of the day after the signal, from its daily candle or, while that
    day runs, its first 15m one. Without it, ``paper`` would enter at the first candle of today every time."""
    for b in (d1, m15):
        j = int(np.searchsorted(b.open_time, signal_ms))
        if j < len(b) and int(b.open_time[j]) == signal_ms:
            return signal_ms, float(b.open[j])
    return None


def follow_weeks(
    d1: Bars, m15: Bars, signal_ms: int, atr: float, market: mo.Market, costs: ExecutionRules
) -> Path:
    """On closed daily candles, and the closed 15m ones there are."""
    today, entered = _since(m15, d1), _entered(d1, m15, signal_ms)
    if entered is None:
        return Path()
    got = pp.follow_weeks(d1, today, signal_ms, signal_ms, atr, market, costs, entered)
    _touched(got, entered[1], m15, 1, costs, None)
    return _from_trade(got, entered[1], d1, m15, signal_ms, 1, costs, None)


def follow_trend(
    d1: Bars,
    m15: Bars,
    signal_ms: int,
    atr: float,
    side: int,
    rule: mo.TrendRule,
    costs: ExecutionRules,
    funding: Funding | None = None,
) -> Path:
    today, entered = _since(m15, d1), _entered(d1, m15, signal_ms)
    if entered is None:
        return Path()
    got = pp.follow_trend(d1, today, signal_ms, signal_ms, atr, side, rule, costs, entered, funding)
    _touched(got, entered[1], m15, side, costs, funding)
    return _from_trade(got, entered[1], d1, m15, signal_ms, side, costs, funding)


def _touched(
    t: pp.Trade, ref: float, m15: Bars, side: int, costs: ExecutionRules, funding: Funding | None
) -> None:
    """A stop that was found on a daily candle, at the quarter hour in which it was hit. PAPER looks every
    quarter hour and knows it from there; an opportunity has to end the same when it is looked at later."""
    if t.reason != "stop" or t.exit_ms is None or t.stop is None or t.entry_ms is None:
        return
    day = (t.exit_ms - 1) // DAY_MS * DAY_MS if t.exit_ms % DAY_MS == 0 else None
    if day is None:
        return  # it was found on a 15m candle
    for first in (day, day + DAY_MS):  # hit during the day, or by the open of the next one
        a, z = (int(np.searchsorted(m15.open_time, ms)) for ms in (first, first + DAY_MS))
        if a == z or int(m15.open_time[a]) != first:
            continue
        worst = m15.low[a:z] if side > 0 else m15.high[a:z]
        hit = np.flatnonzero(side * (worst - t.stop) <= 0)
        if not len(hit):
            continue
        i = a + int(hit[0])
        o = float(m15.open[i])
        t.exit = o if side * (o - t.stop) <= 0 else t.stop
        t.exit_ms = int(m15.open_time[i]) + rec.M15
        paid = tr.paid(funding, t.entry_ms, t.exit_ms, side)
        t.result = tr.result(ref, t.exit, side, costs) - paid
        return


def _from_trade(
    t: pp.Trade,
    ref: float,
    d1: Bars,
    m15: Bars,
    signal_ms: int,
    side: int,
    costs: ExecutionRules,
    funding: Funding | None,
) -> Path:
    out = Path(t.state, t.entry_ms, None, t.entry, t.stop, t.stop_distance)
    if t.state == "missed":
        return _missed(out, signal_ms, t.reason or "invalid")
    if t.entry is None or t.entry_ms is None or t.stop is None:
        return out
    out.entry_ref = ref
    out.steps.append(Step("entry", t.entry_ms, t.entry))
    out.result = t.result
    if t.result is not None:
        out.result_r = t.result * t.entry / loss_at_stop(t.entry, t.stop, costs)
    until = t.exit_ms if t.exit_ms is not None else 2**62
    whole = (d1.open_time >= t.entry_ms) & (d1.open_time + DAY_MS <= until)
    after = max([t.entry_ms, *(d1.open_time[whole] + DAY_MS).tolist()])
    part = (m15.open_time >= after) & (m15.open_time < until)  # of the day it ended in, or that runs
    highs = [ref, *d1.high[whole].tolist(), *m15.high[part].tolist()]
    lows = [ref, *d1.low[whole].tolist(), *m15.low[part].tolist()]
    up, down = max(highs) / ref - 1, min(lows) / ref - 1
    out.best, out.worst = (up, down) if side > 0 else (-down, -up)
    if t.state == "closed":
        out.end_ms, out.exit, out.reason = t.exit_ms, t.exit, t.reason
        assert t.exit_ms is not None
        out.steps.append(Step("closed", t.exit_ms, t.exit))
        if funding is not None:
            inside = (funding.time > t.entry_ms) & (funding.time <= t.exit_ms)
            out.funding = side * float(funding.rate[inside].sum())
    return out


def stopped_trading(p: Path, last_price: float, last_ms: int, now_ms: int) -> Path:
    """An opportunity whose coin has no candles any more ends at its last price, as in the history test
    (``paper.stopped_trading``). One that had not been entered yet is missed."""
    if p.over or now_ms - last_ms < pp.GONE_MS:
        return p
    if p.state == "waiting":
        return _missed(p, last_ms, "gone")
    p.state, p.exit, p.end_ms, p.reason = "closed", last_price, last_ms, "gone"
    p.steps.append(Step("closed", last_ms, last_price))
    return p
