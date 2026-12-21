"""One position (long or short) managed bar by bar. Shared by the backtester and live paper trading, so a
paper trade is filled and exited by exactly the same rules as a backtested one.

Rules (see BACKTESTING_METHODOLOGY.md): market entry at the bar's open with slippage and half the spread
against you; stop-market exits at the stop or at an open that gapped through it, again with market costs;
take-profits are limit orders filled at the target once a bar trades ``trade_through`` beyond it; if one bar
touches the stop and a target the stop is assumed first; stop moves apply from the next bar; anything left
exits at the close of the bar where the holding time ends. ``side`` is +1 for a long and -1 for a short.
Futures positions also pay or receive funding (``apply_funding``).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from valtrixo.core.timeframes import HOUR_MS
from valtrixo.signals.exits import ExitPlan

BPS = 10_000.0


@dataclass(frozen=True)
class ExecutionRules:
    fee: float = 0.001  # per market fill (taker), fraction of value
    market_cost: float = 0.0006  # slippage + half spread for market orders, fraction of price
    trade_through: float = 0.0001  # a limit target fills once price trades this far beyond it
    bar_ms: int = 15 * 60_000
    maker_fee: float | None = None  # per limit fill (take-profits); None = same as ``fee`` (spot)

    @property
    def limit_fee(self) -> float:
        return self.fee if self.maker_fee is None else self.maker_fee

    @classmethod
    def from_settings(
        cls,
        fee_rate_pct: float,
        slippage_bps: float,
        spread_bps: float,
        trade_through_bps: float = 1.0,
        bar_ms: int = 15 * 60_000,
        maker_fee_pct: float | None = None,
    ) -> ExecutionRules:
        return cls(
            fee_rate_pct / 100,
            slippage_bps / BPS + spread_bps / 2 / BPS,
            trade_through_bps / BPS,
            bar_ms,
            None if maker_fee_pct is None else maker_fee_pct / 100,
        )


@dataclass
class Fill:
    time: int
    price: float  # executed price, after slippage and half the spread for market orders
    ref: float  # price before costs (stop, target, open or close)
    quantity: float
    reason: str
    fee: float


@dataclass
class Position:
    symbol: str
    signal_time: int
    entry_time: int
    entry_price: float
    entry_ref: float
    quantity: float
    initial_quantity: float
    stop: float
    initial_stop: float
    risk_amount: float
    targets: list[tuple[float, float, str]]  # (price, quantity, label), ascending
    hold_until: int
    entry_fee: float
    slippage_cost: float
    reasons: list[str] = field(default_factory=list)
    next_stop: float | None = None
    stop_kind: str = "stop"
    trail_active: bool = False
    peak: float = 0.0
    lowest: float = float("inf")
    highest: float = 0.0
    fills: list[Fill] = field(default_factory=list)
    targets_hit: list[str] = field(default_factory=list)
    side: int = 1  # +1 long, -1 short
    funding: float = 0.0  # funding paid (positive) or received (negative), futures only
    trail_distance: float | None = None  # absolute trailing distance (ATR-based plans)

    @property
    def open(self) -> bool:
        return self.quantity > 1e-12

    def to_state(self) -> dict[str, Any]:
        d = asdict(self)
        d["lowest"] = None if self.lowest == float("inf") else self.lowest
        return d

    @classmethod
    def from_state(cls, d: dict[str, Any]) -> Position:
        d = dict(d)
        d["fills"] = [Fill(**f) for f in d.get("fills", [])]
        d["targets"] = [tuple(t) for t in d.get("targets", [])]
        d["lowest"] = float("inf") if d.get("lowest") is None else d["lowest"]
        return cls(**d)


def open_position(
    *,
    symbol: str,
    signal_time: int,
    time: int,
    ref_open: float,
    entry: float,
    stop: float,
    targets: list[float],
    quantity: float,
    risk_amount: float,
    plan: ExitPlan,
    rules: ExecutionRules,
    reasons: list[str] | None = None,
    side: int = 1,
    atr: float | None = None,
) -> Position:
    """A position opened at ``entry`` (the bar's open with market costs against you). Target quantities follow
    the plan's fractions; if the fractions add up to 100% the last target closes everything left."""
    remaining = quantity
    distance = (
        plan.trail_atr_mult * atr
        if plan.trail_atr_mult is not None and atr is not None and math.isfinite(atr) and atr > 0
        else None
    )
    tps: list[tuple[float, float, str]] = []
    sells_everything = plan.remainder < 1e-9
    for j, (tp, price) in enumerate(zip(plan.take_profits, targets, strict=True)):
        last = j == len(targets) - 1
        q = remaining if (last and sells_everything) else min(remaining, quantity * tp.fraction)
        remaining -= q
        tps.append((price, q, f"tp{j + 1}"))
    return Position(
        symbol=symbol,
        signal_time=signal_time,
        entry_time=time,
        entry_price=entry,
        entry_ref=ref_open,
        quantity=quantity,
        initial_quantity=quantity,
        stop=stop,
        initial_stop=stop,
        risk_amount=risk_amount,
        targets=tps,
        hold_until=time + int(plan.max_hold_hours * HOUR_MS),
        entry_fee=entry * quantity * rules.fee,
        slippage_cost=side * (entry - ref_open) * quantity,
        reasons=list(reasons or []),
        trail_active=not tps and (plan.trail_pct is not None or distance is not None),
        peak=entry,
        side=side,
        trail_distance=distance,
    )


def entry_price(ref_open: float, rules: ExecutionRules, side: int = 1) -> float:
    """Market entry: the open with slippage and half the spread against you."""
    return ref_open * (1 + side * rules.market_cost)


def close(
    p: Position, t: int, ref: float, qty: float, reason: str, *, market: bool, rules: ExecutionRules
) -> Fill:
    """Close ``qty`` at ``ref`` (sell for a long, buy back for a short)."""
    price = ref * (1 - p.side * rules.market_cost) if market else ref
    fill = Fill(t, price, ref, qty, reason, price * qty * (rules.fee if market else rules.limit_fee))
    p.slippage_cost += p.side * (ref - price) * qty
    p.fills.append(fill)
    p.quantity -= qty
    return fill


sell = close  # the name used before shorts existed


def apply_funding(p: Position, rate: float, mark_price: float) -> float:
    """One funding settlement: longs pay a positive rate, shorts receive it. Returns the amount paid."""
    paid = p.side * p.quantity * mark_price * rate
    p.funding += paid
    return paid


def step(
    p: Position, t: int, o: float, h: float, lo: float, c: float, plan: ExitPlan, rules: ExecutionRules
) -> tuple[list[Fill], str | None]:
    """Apply one bar to an open position. Returns the fills it caused and, if the position closed, why."""
    fills: list[Fill] = []
    long = p.side > 0
    if p.next_stop is not None:
        p.stop = max(p.stop, p.next_stop) if long else min(p.stop, p.next_stop)
        p.next_stop = None
    p.highest, p.lowest = max(p.highest, h), min(p.lowest, lo)
    if (lo <= p.stop) if long else (h >= p.stop):
        gapped = (o < p.stop) if long else (o > p.stop)
        ref = o if (gapped and t != p.entry_time) else p.stop
        fills.append(close(p, t, ref, p.quantity, p.stop_kind, market=True, rules=rules))
        return fills, p.stop_kind
    for price, q, label in p.targets:
        if label in p.targets_hit or q <= 0:
            continue
        reached = h >= price * (1 + rules.trade_through) if long else lo <= price * (1 - rules.trade_through)
        if reached:
            fills.append(close(p, t, price, min(q, p.quantity), label, market=False, rules=rules))
            p.targets_hit.append(label)
            if label == "tp1" and plan.breakeven_after_tp1:
                p.next_stop, p.stop_kind = p.entry_price, "breakeven"
    if not p.open:
        return fills, p.targets_hit[-1]
    trails = plan.trail_pct is not None or p.trail_distance is not None
    if p.targets and len(p.targets_hit) == len(p.targets) and trails:
        p.trail_active = True  # the remainder trails from the next bar on
    if p.trail_active and trails:
        if long:
            p.peak = max(p.peak, h)
            trail_stop = (
                p.peak - p.trail_distance
                if p.trail_distance is not None
                else p.peak * (1 - (plan.trail_pct or 0))
            )
            better = trail_stop > max(p.stop, p.next_stop or 0)
        else:
            p.peak = min(p.peak, lo)  # for a short the best price is the lowest
            trail_stop = (
                p.peak + p.trail_distance
                if p.trail_distance is not None
                else p.peak * (1 + (plan.trail_pct or 0))
            )
            better = trail_stop < min(p.stop, p.next_stop if p.next_stop is not None else float("inf"))
        if better:
            p.next_stop, p.stop_kind = trail_stop, "trail"
    if t + rules.bar_ms >= p.hold_until:  # this bar closes at or after the limit
        fills.append(close(p, t, c, p.quantity, "time", market=True, rules=rules))
        return fills, "time"
    return fills, None


def realized(p: Position, fill: Fill) -> float:
    """Profit of one exit fill against its share of the entry, after its fee and a share of the entry fee."""
    entry_fee_share = p.entry_fee * fill.quantity / p.initial_quantity
    return p.side * (fill.price - p.entry_price) * fill.quantity - fill.fee - entry_fee_share


@dataclass
class Trade:
    symbol: str
    signal_time: int
    entry_time: int
    entry_price: float
    quantity: float
    exit_time: int
    exit_price: float  # quantity-weighted average of all exits
    pnl: float  # after every fee and slippage
    pnl_pct: float  # of the entry notional
    r_multiple: float
    gross_pnl: float  # at reference prices, before fees, slippage and spread
    gross_r: float
    fees: float
    slippage_cost: float
    exit_reason: str
    targets_hit: list[str]
    hold_hours: float
    mfe_pct: float  # best price seen vs entry
    mae_pct: float  # worst price seen vs entry
    fills: list[dict[str, Any]]
    reasons: list[str]
    side: int = 1
    funding: float = 0.0  # included in pnl

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def to_trade(p: Position, reason: str) -> Trade:
    s = p.side
    moved = sum(s * (f.price - p.entry_price) * f.quantity for f in p.fills)
    pnl = moved - sum(f.fee for f in p.fills) - p.entry_fee - p.funding
    gross = sum(s * (f.ref - p.entry_ref) * f.quantity for f in p.fills)
    exit_qty = sum(f.quantity for f in p.fills)
    exit_time = p.fills[-1].time
    risk = p.risk_amount
    lowest = p.lowest if p.lowest != float("inf") else p.entry_price
    highest = p.highest or p.entry_price
    best, worst = (highest, lowest) if s > 0 else (lowest, highest)
    return Trade(
        symbol=p.symbol,
        signal_time=p.signal_time,
        entry_time=p.entry_time,
        entry_price=p.entry_price,
        quantity=p.initial_quantity,
        exit_time=exit_time,
        exit_price=sum(f.price * f.quantity for f in p.fills) / exit_qty,
        pnl=pnl,
        pnl_pct=pnl / (p.entry_price * p.initial_quantity) * 100,
        r_multiple=pnl / risk if risk > 0 else 0.0,
        gross_pnl=gross,
        gross_r=gross / risk if risk > 0 else 0.0,
        fees=p.entry_fee + sum(f.fee for f in p.fills),
        slippage_cost=p.slippage_cost,
        exit_reason=reason,
        targets_hit=list(p.targets_hit),
        hold_hours=(exit_time - p.entry_time) / HOUR_MS,
        mfe_pct=s * (best / p.entry_price - 1) * 100,
        mae_pct=s * (worst / p.entry_price - 1) * 100,
        fills=[asdict(f) for f in p.fills],
        reasons=p.reasons,
        side=s,
        funding=p.funding,
    )
