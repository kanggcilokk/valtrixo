"""One long position managed bar by bar. Shared by the backtester and live paper trading, so a paper trade
is filled and exited by exactly the same rules as a backtested one.

Rules (see BACKTESTING_METHODOLOGY.md): market entry at the bar's open plus slippage and half the
spread; stop-market exits at the stop or at a gapped-down open, minus slippage and half the spread;
take-profits are limit orders filled at the target once a bar trades ``trade_through`` above it; if one bar
touches the stop and a target the stop is assumed first; stop moves apply from the next bar; anything left
exits at the close of the bar where the holding time ends.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from valtrixo.core.timeframes import HOUR_MS
from valtrixo.signals.exits import ExitPlan

BPS = 10_000.0


@dataclass(frozen=True)
class ExecutionRules:
    fee: float = 0.001  # per fill, fraction of value
    market_cost: float = 0.0006  # slippage + half spread for market orders, fraction of price
    trade_through: float = 0.0001  # a limit target fills once the high is this far above it
    bar_ms: int = 15 * 60_000

    @classmethod
    def from_settings(
        cls,
        fee_rate_pct: float,
        slippage_bps: float,
        spread_bps: float,
        trade_through_bps: float = 1.0,
        bar_ms: int = 15 * 60_000,
    ) -> ExecutionRules:
        return cls(
            fee_rate_pct / 100, slippage_bps / BPS + spread_bps / 2 / BPS, trade_through_bps / BPS, bar_ms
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
) -> Position:
    """A position bought at ``entry`` (the bar's open plus market costs). Target quantities follow the plan's
    fractions; if the fractions add up to 100% the last target sells everything left."""
    remaining = quantity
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
        slippage_cost=(entry - ref_open) * quantity,
        reasons=list(reasons or []),
        trail_active=not tps and plan.trail_pct is not None,
        peak=entry,
    )


def sell(
    p: Position, t: int, ref: float, qty: float, reason: str, *, market: bool, rules: ExecutionRules
) -> Fill:
    price = ref * (1 - rules.market_cost) if market else ref
    fill = Fill(t, price, ref, qty, reason, price * qty * rules.fee)
    p.slippage_cost += (ref - price) * qty
    p.fills.append(fill)
    p.quantity -= qty
    return fill


def step(
    p: Position, t: int, o: float, h: float, lo: float, c: float, plan: ExitPlan, rules: ExecutionRules
) -> tuple[list[Fill], str | None]:
    """Apply one bar to an open position. Returns the fills it caused and, if the position closed, why."""
    fills: list[Fill] = []
    if p.next_stop is not None:
        p.stop, p.next_stop = max(p.stop, p.next_stop), None
    p.highest, p.lowest = max(p.highest, h), min(p.lowest, lo)
    if lo <= p.stop:
        ref = o if (o < p.stop and t != p.entry_time) else p.stop
        fills.append(sell(p, t, ref, p.quantity, p.stop_kind, market=True, rules=rules))
        return fills, p.stop_kind
    for price, q, label in p.targets:
        if label in p.targets_hit or q <= 0:
            continue
        if h >= price * (1 + rules.trade_through):
            fills.append(sell(p, t, price, min(q, p.quantity), label, market=False, rules=rules))
            p.targets_hit.append(label)
            if label == "tp1" and plan.breakeven_after_tp1:
                p.next_stop, p.stop_kind = p.entry_price, "breakeven"
    if not p.open:
        return fills, p.targets_hit[-1]
    if p.targets and len(p.targets_hit) == len(p.targets) and plan.trail_pct is not None:
        p.trail_active = True  # the remainder trails from the next bar on
    if p.trail_active and plan.trail_pct is not None:
        p.peak = max(p.peak, h)
        trail_stop = p.peak * (1 - plan.trail_pct)
        if trail_stop > max(p.stop, p.next_stop or 0):
            p.next_stop, p.stop_kind = trail_stop, "trail"
    if t + rules.bar_ms >= p.hold_until:  # this bar closes at or after the limit
        fills.append(sell(p, t, c, p.quantity, "time", market=True, rules=rules))
        return fills, "time"
    return fills, None


def realized(p: Position, fill: Fill) -> float:
    """Profit of one exit fill against its share of the entry cost, after fees."""
    entry_share = p.entry_price * fill.quantity + p.entry_fee * fill.quantity / p.initial_quantity
    return fill.price * fill.quantity - fill.fee - entry_share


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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def to_trade(p: Position, reason: str) -> Trade:
    proceeds = sum(f.price * f.quantity - f.fee for f in p.fills)
    pnl = proceeds - (p.entry_price * p.initial_quantity + p.entry_fee)
    gross = sum(f.ref * f.quantity for f in p.fills) - p.entry_ref * p.initial_quantity
    exit_qty = sum(f.quantity for f in p.fills)
    exit_time = p.fills[-1].time
    risk = p.risk_amount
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
        mfe_pct=(p.highest / p.entry_price - 1) * 100,
        mae_pct=((p.lowest if p.lowest != float("inf") else p.entry_price) / p.entry_price - 1) * 100,
        fills=[asdict(f) for f in p.fills],
        reasons=p.reasons,
    )
