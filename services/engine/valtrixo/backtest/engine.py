"""Event-driven portfolio backtester on 15m bars (long-only Spot).

Execution model, chosen to be conservative rather than flattering:

* A signal is decided on a closed bar and filled at the **next** bar's open, plus slippage and half the
  spread. If the next bar is missing (a data gap) the entry is cancelled.
* Position size comes from ``risk.sizing.plan_long_position`` (risk % of current equity, fees, slippage and
  spread included, exposure and position limits), the same code the dashboard calculator uses.
* Stops are stop-market orders: filled at the stop, or at the open if the bar gaps below it, minus
  slippage and half the spread. Take-profits are limit orders: filled at the target only when the bar
  trades at least ``trade_through_bps`` above it.
* If a bar touches the stop and a target, the stop is assumed to have filled first.
* Stop moves (break-even after TP1, trailing) take effect from the next bar, because the order of prices
  inside a bar is unknown.
* Anything still open after ``max_hold_hours`` exits at that bar's close; anything open at the end of the
  test exits at the last close.
* New entries stop for the rest of the UTC day once the daily loss limit is reached.

Arithmetic is float64 for speed; journal and calculator figures stay Decimal elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

import numpy as np

from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules, plan_long_position
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import ExitPlan
from valtrixo.signals.strategies import ENTRY_TF, SignalSet, Strategy

BPS = 10_000.0
MIN_EQUITY = 10.0

# Sizing refusals carry exact amounts ("Order value 3.30 is below ..."); group them so the report says why
# signals were skipped in a few lines instead of one line per amount.
_REASON_GROUPS = (
    ("below the exchange minimum", "order below Binance's minimum order value"),
    ("rounds down to zero", "position size rounds down to zero"),
    ("Daily loss limit", "daily loss limit reached"),
    ("positions are open", "position limit reached"),
    ("exposure", "maximum exposure reached"),
    ("Risk/reward", "risk/reward below the minimum"),
)


def reason_group(text: str) -> str:
    for needle, label in _REASON_GROUPS:
        if needle in text:
            return label
    return text


@dataclass(frozen=True)
class BacktestConfig:
    start_ms: int  # entries only from signals whose bar closes in [start_ms, end_ms)
    end_ms: int
    exit_plan: ExitPlan
    initial_equity: float = 1000.0
    risk_per_trade_pct: float = 1.0
    max_open_positions: int = 3
    max_exposure_pct: float = 100.0
    daily_loss_limit_pct: float = 3.0
    fee_rate_pct: float = 0.1
    slippage_bps: float = 5.0
    spread_bps: float = 2.0
    trade_through_bps: float = 1.0
    cooldown_bars: int = 4  # bars to wait after an exit before re-entering the same symbol
    min_notional: float = 5.0

    def __post_init__(self) -> None:
        if self.end_ms <= self.start_ms:
            raise ValueError("the end of the test period must be after its start")
        if self.initial_equity < MIN_EQUITY:
            raise ValueError(
                f"the starting balance must be at least {MIN_EQUITY:g} USDT "
                "(write one thousand as 1000, not 1.000)"
            )
        if not 0 < self.risk_per_trade_pct <= 10:
            raise ValueError("risk per trade must be between 0 and 10%")
        if self.max_open_positions < 1:
            raise ValueError("at least one open position must be allowed")

    @property
    def fee(self) -> float:
        return self.fee_rate_pct / 100

    @property
    def market_cost(self) -> float:
        """Price impact of a market order: slippage plus half the spread."""
        return self.slippage_bps / BPS + self.spread_bps / 2 / BPS

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["exit_plan"] = self.exit_plan.to_dict()
        return d


@dataclass
class Fill:
    time: int
    price: float
    quantity: float
    reason: str
    fee: float


@dataclass
class Position:
    symbol: str
    signal_time: int
    entry_time: int
    entry_price: float
    reference_open: float
    quantity: float
    initial_quantity: float
    stop: float
    initial_stop: float
    risk_amount: float
    targets: list[tuple[float, float, str]]  # (price, quantity, label), ascending
    hold_until: int
    entry_fee: float
    slippage_cost: float
    reasons: list[str]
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


@dataclass
class Trade:
    symbol: str
    signal_time: int
    entry_time: int
    entry_price: float
    quantity: float
    exit_time: int
    exit_price: float  # quantity-weighted average of all exits
    pnl: float  # after every fee
    pnl_pct: float  # of the entry notional
    r_multiple: float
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


@dataclass
class BacktestResult:
    config: BacktestConfig
    trades: list[Trade]
    equity_time: np.ndarray  # bar open times
    equity: np.ndarray
    exposure: np.ndarray  # number of open positions per bar
    skipped: dict[str, int]
    symbols: list[str]
    signals_found: int = 0  # entry signals inside the test window, traded or not


class _Timeline:
    def __init__(self, data: Mapping[str, Bars], start_ms: int, end_ms: int) -> None:
        bar_ms = ENTRY_TF.milliseconds
        times = (
            np.unique(np.concatenate([b.open_time for b in data.values()]))
            if data
            else np.array([], np.int64)
        )
        self.times = times[(times + bar_ms - 1 >= start_ms) & (times + bar_ms - 1 < end_ms)]
        self.index: dict[str, np.ndarray] = {}
        self.present: dict[str, np.ndarray] = {}
        for sym, b in data.items():
            idx = np.searchsorted(b.open_time, self.times)
            ok = idx < len(b)
            present = np.zeros(len(self.times), dtype=bool)
            present[ok] = b.open_time[idx[ok]] == self.times[ok]
            last = np.searchsorted(b.open_time, self.times, side="right") - 1
            self.index[sym] = np.where(present, idx, last)  # bar at t, else the newest bar before t
            self.present[sym] = present


def run_backtest(
    strategy: Strategy | None,
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    *,
    btc: Mapping[Timeframe, Bars] | None = None,
    signals: Mapping[str, SignalSet] | None = None,
    rules: Mapping[str, SymbolRules] | None = None,
) -> BacktestResult:
    """Run one backtest. Pass precomputed ``signals`` to reuse them across exit-plan variations."""
    if signals is None:
        if strategy is None:
            raise ValueError("pass a strategy or precomputed signals")
        signals = {sym: strategy.evaluate(frames, btc) for sym, frames in data.items()}
    m15 = {sym: frames[ENTRY_TF] for sym, frames in data.items()}
    plan = config.exit_plan
    bar_ms = ENTRY_TF.milliseconds
    tl = _Timeline(m15, config.start_ms, config.end_ms)
    costs = CostModel(
        fee_rate=Decimal(str(config.fee)),
        slippage=Decimal(str(config.slippage_bps / BPS)),
        half_spread=Decimal(str(config.spread_bps / 2 / BPS)),
    )
    limits = RiskLimits(
        risk_per_trade_pct=Decimal(str(config.risk_per_trade_pct)),
        max_open_positions=config.max_open_positions,
        daily_loss_limit_pct=Decimal(str(config.daily_loss_limit_pct)),
        min_risk_reward=Decimal(0),
        max_portfolio_exposure_pct=Decimal(str(config.max_exposure_pct)),
        consecutive_loss_warning=10**6,
    )
    default_rules = SymbolRules(min_notional=Decimal(str(config.min_notional)))

    # Entry candidates: signal bars inside the window, keyed by timeline position of the signal bar.
    events: dict[int, list[tuple[float, str, int]]] = {}
    pos_of_time = {int(t): k for k, t in enumerate(tl.times)}
    for sym, s in signals.items():
        b = m15[sym]
        close_t = b.open_time + bar_ms - 1
        ok = s.entry & (close_t >= config.start_ms) & (close_t < config.end_ms)
        strength = s.features.get("vol_ratio", np.zeros(len(b)))
        for bar_i in np.flatnonzero(ok).tolist():
            k = pos_of_time.get(int(b.open_time[bar_i]))
            if k is not None:
                v = float(strength[bar_i])
                events.setdefault(k, []).append((-v if v == v else 0.0, sym, bar_i))

    cash = config.initial_equity
    positions: dict[str, Position] = {}
    pending: list[tuple[str, int]] = []  # (symbol, signal bar index)
    cooldown_until: dict[str, int] = {}
    trades: list[Trade] = []
    equity = np.empty(len(tl.times))
    exposure = np.zeros(len(tl.times), dtype=np.int32)
    skipped: dict[str, int] = {}
    day = -1
    day_start_equity = cash
    realized_today = 0.0

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    def mark(k: int) -> float:
        total = cash
        for sym, p in positions.items():
            total += p.quantity * float(m15[sym].close[tl.index[sym][k]])
        return total

    def sell(p: Position, t: int, ref: float, qty: float, reason: str, market: bool) -> float:
        nonlocal cash, realized_today
        price = ref * (1 - config.market_cost) if market else ref
        fee = price * qty * config.fee
        cash += price * qty - fee
        p.slippage_cost += (ref - price) * qty
        p.fills.append(Fill(t, price, qty, reason, fee))
        p.quantity -= qty
        entry_cost_share = (p.entry_price * qty) + p.entry_fee * qty / p.initial_quantity
        realized_today += price * qty - fee - entry_cost_share
        return price

    def close_trade(p: Position, reason: str) -> None:
        proceeds = sum(f.price * f.quantity - f.fee for f in p.fills)
        cost = p.entry_price * p.initial_quantity + p.entry_fee
        pnl = proceeds - cost
        exit_qty = sum(f.quantity for f in p.fills)
        exit_time = p.fills[-1].time
        trades.append(
            Trade(
                symbol=p.symbol,
                signal_time=p.signal_time,
                entry_time=p.entry_time,
                entry_price=p.entry_price,
                quantity=p.initial_quantity,
                exit_time=exit_time,
                exit_price=sum(f.price * f.quantity for f in p.fills) / exit_qty,
                pnl=pnl,
                pnl_pct=pnl / (p.entry_price * p.initial_quantity) * 100,
                r_multiple=pnl / p.risk_amount if p.risk_amount > 0 else 0.0,
                fees=p.entry_fee + sum(f.fee for f in p.fills),
                slippage_cost=p.slippage_cost,
                exit_reason=reason,
                targets_hit=list(p.targets_hit),
                hold_hours=(exit_time - p.entry_time) / HOUR_MS,
                mfe_pct=(p.highest / p.entry_price - 1) * 100,
                mae_pct=(p.lowest / p.entry_price - 1) * 100,
                fills=[asdict(f) for f in p.fills],
                reasons=p.reasons,
            )
        )

    for k, t in enumerate(tl.times):
        t = int(t)
        today = t // DAY_MS
        if today != day:
            day, realized_today = today, 0.0
            day_start_equity = mark(k - 1) if k > 0 else cash

        # 1) fill entries decided on the previous bar
        for sym, sig_i in pending:
            b = m15[sym]
            nxt = sig_i + 1
            contiguous = nxt < len(b) and int(b.open_time[nxt]) == int(b.open_time[sig_i]) + bar_ms
            if not tl.present[sym][k] or not contiguous or int(b.open_time[nxt]) != t:
                skip("next bar missing (data gap)")
                continue
            ref = float(b.open[nxt])
            entry = ref * (1 + config.market_cost)
            stop = entry * (1 - plan.stop_pct)
            targets = [entry * (1 + tp.pct) for tp in plan.take_profits]
            open_exposure = sum(p.entry_price * p.quantity for p in positions.values())
            capital = mark(k)
            try:
                sized = plan_long_position(
                    capital=Decimal(str(capital)),
                    entry=Decimal(str(entry)),
                    stop=Decimal(str(stop)),
                    targets=[Decimal(str(x)) for x in targets],
                    limits=limits,
                    costs=costs,
                    rules=(rules or {}).get(sym, default_rules),
                    portfolio=PortfolioState(
                        open_positions=len(positions),
                        open_exposure=Decimal(str(open_exposure)),
                        realized_pnl_today=Decimal(str(min(0.0, realized_today))),
                    ),
                )
            except ValueError:
                skip("invalid plan")
                continue
            if sized.status != "ok":
                skip(reason_group(sized.reasons[0]) if sized.reasons else "blocked by risk limits")
                continue
            qty = float(sized.quantity)
            if entry * qty * (1 + config.fee) > cash:
                skip("not enough cash")
                continue
            fee = entry * qty * config.fee
            cash -= entry * qty + fee
            remaining = qty
            tps: list[tuple[float, float, str]] = []
            sells_everything = plan.remainder < 1e-9
            for j, (tp, price) in enumerate(zip(plan.take_profits, targets, strict=True)):
                last = j == len(targets) - 1
                q = remaining if (last and sells_everything) else min(remaining, qty * tp.fraction)
                remaining -= q
                tps.append((price, q, f"tp{j + 1}"))
            sig = signals[sym]
            positions[sym] = Position(
                symbol=sym,
                signal_time=int(b.open_time[sig_i]),
                entry_time=t,
                entry_price=entry,
                reference_open=ref,
                quantity=qty,
                initial_quantity=qty,
                stop=stop,
                initial_stop=stop,
                risk_amount=float(sized.risk_amount),
                targets=tps,
                hold_until=t + int(plan.max_hold_hours * HOUR_MS),
                entry_fee=fee,
                slippage_cost=(entry - ref) * qty,
                reasons=sig.reasons(sig_i),
                trail_active=not tps and plan.trail_pct is not None,
                peak=entry,
            )
        pending = []

        # 2) manage open positions on this bar
        for sym in list(positions):
            p = positions[sym]
            if not tl.present[sym][k]:
                b = m15[sym]
                if t > int(b.open_time[-1]):  # this symbol's data ended (e.g. delisted)
                    sell(p, int(b.open_time[-1]), float(b.close[-1]), p.quantity, "data_end", market=True)
                    close_trade(p, "data_end")
                    del positions[sym]
                continue
            i = int(tl.index[sym][k])
            b = m15[sym]
            o, h, lo, c = float(b.open[i]), float(b.high[i]), float(b.low[i]), float(b.close[i])
            if p.next_stop is not None:
                p.stop, p.next_stop = max(p.stop, p.next_stop), None
            p.highest, p.lowest = max(p.highest, h), min(p.lowest, lo)
            reason: str | None = None
            if lo <= p.stop:
                ref = o if (o < p.stop and t != p.entry_time) else p.stop
                sell(p, t, ref, p.quantity, p.stop_kind, market=True)
                reason = p.stop_kind
            else:
                for price, q, label in p.targets:
                    if label in p.targets_hit or q <= 0:
                        continue
                    if h >= price * (1 + config.trade_through_bps / BPS):
                        sell(p, t, price, min(q, p.quantity), label, market=False)
                        p.targets_hit.append(label)
                        if label == "tp1" and plan.breakeven_after_tp1:
                            p.next_stop, p.stop_kind = p.entry_price, "breakeven"
                if not p.open:
                    reason = p.targets_hit[-1]
                elif p.targets and len(p.targets_hit) == len(p.targets) and plan.trail_pct is not None:
                    p.trail_active = True  # the remainder trails from the next bar on
                if p.open and p.trail_active and plan.trail_pct is not None:
                    p.peak = max(p.peak, h)
                    trail_stop = p.peak * (1 - plan.trail_pct)
                    if trail_stop > max(p.stop, p.next_stop or 0):
                        p.next_stop, p.stop_kind = trail_stop, "trail"
                if p.open and t + bar_ms >= p.hold_until:  # this bar closes at or after the limit
                    sell(p, t, c, p.quantity, "time", market=True)
                    reason = "time"
            if reason is not None:
                close_trade(p, reason)
                del positions[sym]
                cooldown_until[sym] = k + config.cooldown_bars

        # 3) end of the window: close what is left at this bar's close
        last_bar = k == len(tl.times) - 1
        if last_bar:
            for sym in list(positions):
                p = positions.pop(sym)
                c = float(m15[sym].close[tl.index[sym][k]])
                sell(p, t, c, p.quantity, "end", market=True)
                close_trade(p, "end")

        # 4) new signals on this bar's close become entries on the next bar
        if not last_bar:
            for _, sym, sig_i in sorted(events.get(k, [])):
                if sym in positions:
                    skip("already in a position")
                elif cooldown_until.get(sym, -1) > k:
                    skip("cooldown after exit")
                elif len(positions) + len(pending) >= config.max_open_positions:
                    skip("position limit reached")
                elif realized_today <= -day_start_equity * config.daily_loss_limit_pct / 100:
                    skip("daily loss limit reached")
                else:
                    pending.append((sym, sig_i))

        equity[k] = mark(k)
        exposure[k] = len(positions)

    found = sum(len(v) for v in events.values())
    return BacktestResult(config, trades, tl.times.copy(), equity, exposure, skipped, sorted(data), found)
