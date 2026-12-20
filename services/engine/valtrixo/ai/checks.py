"""Checking an AI trade view against the market and the risk rules, and scoring it afterwards.

The AI never overrides a rule: a BUY that fails any check is stored as rejected, with the reasons.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import numpy as np

from valtrixo.ai.schema import Prediction
from valtrixo.core.timeframes import HOUR_MS, Timeframe
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules, plan_long_position
from valtrixo.signals.bars import Bars

MAX_CHASE = 0.01  # entry at most 1% above the current price
MAX_DISCOUNT = 0.02  # and at most 2% below it
MIN_STOP, MAX_STOP = 0.003, 0.20
MAX_HOLD_HOURS = 168
WAIT_REVIEW_HOURS = 24


@dataclass
class CheckResult:
    status: str  # accepted | rejected | wait
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sizing: dict[str, Any] | None = None


def _d(x: float) -> Decimal:
    return Decimal(str(x))


def check_prediction(
    p: Prediction,
    *,
    price: float,
    capital: Decimal,
    limits: RiskLimits,
    costs: CostModel,
    rules: SymbolRules,
    portfolio: PortfolioState,
) -> CheckResult:
    if p.action == "WAIT":
        return CheckResult("wait")
    reasons: list[str] = []
    if p.entry <= 0 or p.stop_loss <= 0:
        return CheckResult("rejected", ["BUY without a valid entry and stop."])
    if p.entry > price * (1 + MAX_CHASE):
        reasons.append(f"Entry {p.entry:g} is more than {MAX_CHASE:.0%} above the current price {price:g}.")
    if p.entry < price * (1 - MAX_DISCOUNT):
        reasons.append(
            f"Entry {p.entry:g} is more than {MAX_DISCOUNT:.0%} below the current price {price:g}."
        )
    if p.stop_loss >= p.entry:
        reasons.append("Stop is not below the entry (spot trades are long only).")
    else:
        dist = 1 - p.stop_loss / p.entry
        if dist < MIN_STOP:
            reasons.append(f"Stop is only {dist:.2%} away; normal price noise would hit it.")
        if dist > MAX_STOP:
            reasons.append(f"Stop is {dist:.1%} away; the limit is {MAX_STOP:.0%}.")
    prices = [t.price for t in p.take_profits]
    if not prices:
        reasons.append("BUY without a take-profit.")
    elif prices != sorted(prices) or len(set(prices)) != len(prices) or prices[0] <= p.entry:
        reasons.append("Take-profits must be above the entry and in ascending order.")
    if (
        any(t.sell_percent <= 0 for t in p.take_profits)
        or sum(t.sell_percent for t in p.take_profits) > 100.5
    ):
        reasons.append("Take-profit sell percentages must be positive and add up to at most 100%.")
    if not 0 < p.max_hold_hours <= MAX_HOLD_HOURS:
        reasons.append(f"Holding time must be between 0 and {MAX_HOLD_HOURS} hours.")
    if reasons:
        return CheckResult("rejected", reasons)
    if capital <= 0:
        return CheckResult("rejected", ["Set your trading capital in Risk settings to size AI trades."])
    plan = plan_long_position(
        capital=capital,
        entry=_d(p.entry),
        stop=_d(p.stop_loss),
        targets=[_d(x) for x in prices],
        limits=limits,
        costs=costs,
        rules=rules,
        portfolio=portfolio,
    )
    sizing = {
        "quantity": format(plan.quantity, "f"),
        "notional": format(plan.notional, "f"),
        "risk_amount": format(plan.risk_amount, "f"),
        "risk_pct_of_capital": format(plan.risk_pct_of_capital, "f"),
        "stop_pct": round((1 - p.stop_loss / p.entry) * 100, 3),
        "targets": [
            {
                "price": format(t.price, "f"),
                "pct": round((float(t.price) / p.entry - 1) * 100, 3),
                "risk_reward": format(t.risk_reward, "f"),
                "profit": format(t.profit, "f"),
            }
            for t in plan.targets
        ],
    }
    if plan.status != "ok":
        return CheckResult("rejected", list(plan.reasons), list(plan.warnings), sizing)
    return CheckResult("accepted", [], list(plan.warnings), sizing)


@dataclass
class Outcome:
    outcome: str  # open | tp1 | stop | expired | no_entry | wait_reviewed
    resolved_at_ms: int | None = None
    return_pct: float | None = None  # after fees and slippage, to the first exit event
    mfe_pct: float | None = None
    mae_pct: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "resolved_at_ms": self.resolved_at_ms,
            "return_pct": self.return_pct,
            "mfe_pct": self.mfe_pct,
            "mae_pct": self.mae_pct,
        }


def score(
    action: str,
    created_ms: int,
    *,
    stop: float,
    tp1: float,
    max_hold_hours: float,
    bars: Bars,
    now_ms: int,
    cost_per_side: float,
) -> Outcome:
    """Forward result using 15m candles that closed after the prediction. Entry is the next 15m open."""
    if bars.timeframe is not Timeframe.M15:
        raise ValueError("scoring uses 15m candles")
    after = np.flatnonzero(bars.open_time >= created_ms)
    if len(after) == 0:
        return Outcome("open")
    first = int(after[0])
    entry = float(bars.open[first])
    horizon_ms = int((WAIT_REVIEW_HOURS if action == "WAIT" else max_hold_hours) * HOUR_MS)
    end_ms = int(bars.open_time[first]) + horizon_ms
    hi = lo = entry
    for i in range(first, len(bars)):
        t = int(bars.open_time[i])
        if t >= end_ms:
            break
        h, low = float(bars.high[i]), float(bars.low[i])
        hi, lo = max(hi, h), min(lo, low)
        mfe, mae = round((hi / entry - 1) * 100, 3), round((lo / entry - 1) * 100, 3)
        if action == "WAIT":
            continue
        if i == first and (entry <= stop or entry >= tp1):
            return Outcome("no_entry", t, None, mfe, mae)
        if low <= stop:
            exit_px = min(stop, float(bars.open[i]))
            ret = (exit_px * (1 - cost_per_side)) / (entry * (1 + cost_per_side)) - 1
            return Outcome("stop", t + Timeframe.M15.milliseconds, round(ret * 100, 3), mfe, mae)
        if h >= tp1:
            ret = (tp1 * (1 - cost_per_side)) / (entry * (1 + cost_per_side)) - 1
            return Outcome("tp1", t + Timeframe.M15.milliseconds, round(ret * 100, 3), mfe, mae)
    last_needed = end_ms - Timeframe.M15.milliseconds
    complete = len(bars) and int(bars.open_time[-1]) >= last_needed
    mfe, mae = round((hi / entry - 1) * 100, 3), round((lo / entry - 1) * 100, 3)
    if not complete or now_ms < end_ms:
        return Outcome("open", None, None, mfe, mae)
    if action == "WAIT":
        return Outcome("wait_reviewed", end_ms, None, mfe, mae)
    idx = int(np.searchsorted(bars.open_time, last_needed))
    close = float(bars.close[min(idx, len(bars) - 1)])
    ret = (close * (1 - cost_per_side)) / (entry * (1 + cost_per_side)) - 1
    return Outcome("expired", end_ms, round(ret * 100, 3), mfe, mae)
