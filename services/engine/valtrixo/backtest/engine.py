"""Event-driven portfolio backtester on 15m bars: Spot longs, or USDT-M futures longs and shorts.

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
* Futures (``market="futures"``): taker fee on market fills, maker fee on take-profits, funding paid or
  received at every funding time while a position is open (mark price = that bar's open), and the size and
  recommended leverage from ``risk.futures.plan_futures_position`` (margin per trade, leverage cap that keeps
  the liquidation price at least twice as far as the stop).

Arithmetic is float64 for speed; journal and calculator figures stay Decimal elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal
from typing import Any

import numpy as np

from valtrixo.backtest.positions import (
    ExecutionRules,
    Fill,
    Position,
    Trade,
    apply_funding,
    close,
    entry_price,
    open_position,
    realized,
    step,
    to_trade,
)
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.risk.futures import plan_futures_position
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
    ("No margin left", "no margin left"),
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
    market: str = "spot"  # "spot" or "futures" (USDT-M perpetuals)
    maker_fee_pct: float | None = None  # futures take-profit (limit) fills; None = fee_rate_pct
    max_leverage: int = 3  # futures
    maintenance_margin_pct: float = 1.0  # futures, for the approximate liquidation price
    # futures funding settlements per symbol: (times in ms, rates); not part of the stored settings
    funding_events: Mapping[str, tuple[np.ndarray, np.ndarray]] | None = field(
        default=None, repr=False, compare=False
    )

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
        if self.market not in ("spot", "futures"):
            raise ValueError("market must be spot or futures")
        if not 1 <= self.max_leverage <= 125:
            raise ValueError("maximum leverage must be between 1 and 125")

    @property
    def fee(self) -> float:
        return self.fee_rate_pct / 100

    @property
    def market_cost(self) -> float:
        """Price impact of a market order: slippage plus half the spread."""
        return self.slippage_bps / BPS + self.spread_bps / 2 / BPS

    @property
    def rules(self) -> ExecutionRules:
        maker = None if self.maker_fee_pct is None else self.maker_fee_pct / 100
        return ExecutionRules(
            self.fee, self.market_cost, self.trade_through_bps / BPS, ENTRY_TF.milliseconds, maker
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(replace(self, funding_events=None))
        d.pop("funding_events")
        d["exit_plan"] = self.exit_plan.to_dict()
        return d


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
    funding: Mapping[str, tuple[np.ndarray, np.ndarray]] | None = None,
) -> BacktestResult:
    """Run one backtest. Pass precomputed ``signals`` to reuse them across exit-plan variations.
    ``funding`` maps a symbol to (funding times in ms, rates) for futures."""
    if signals is None:
        if strategy is None:
            raise ValueError("pass a strategy or precomputed signals")
        signals = {sym: strategy.evaluate(frames, btc) for sym, frames in data.items()}
    side = next(iter(signals.values())).side if signals else 1
    futures = config.market == "futures"
    funding = funding if funding is not None else (config.funding_events if futures else None)
    if side < 0 and not futures:
        raise ValueError("short strategies can only be tested on the futures market")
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
    maker_rate = Decimal(
        str((config.maker_fee_pct if config.maker_fee_pct is not None else config.fee_rate_pct) / 100)
    )
    mmr = Decimal(str(config.maintenance_margin_pct / 100))
    margins: dict[str, float] = {}  # futures: margin locked per open position
    fund_ptr = dict.fromkeys(funding or {}, 0)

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
    xr = config.rules

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    # Cash accounting works for both sides: a long pays the price on entry and receives it on exit, a short
    # receives it on entry and pays it back on exit; equity marks each position at side x quantity x close.
    def mark(k: int) -> float:
        total = cash
        for sym, p in positions.items():
            total += p.side * p.quantity * float(m15[sym].close[tl.index[sym][k]])
        return total

    def book(p: Position, fills: list[Fill]) -> None:
        nonlocal cash, realized_today
        for f in fills:
            cash += p.side * f.price * f.quantity - f.fee
            realized_today += realized(p, f)

    def settle_funding(t: int) -> None:
        nonlocal cash, realized_today
        for sym, (times, rates) in (funding or {}).items():
            j = fund_ptr[sym]
            while j < len(times) and times[j] <= t:
                p = positions.get(sym)
                if p is not None and times[j] > p.entry_time:
                    k_now = int(tl.index[sym][k])
                    paid = apply_funding(p, float(rates[j]), float(m15[sym].open[k_now]))
                    cash -= paid
                    realized_today -= paid
                j += 1
            fund_ptr[sym] = j

    def feature(sym: str, name: str, i: int) -> float | None:
        arr = signals[sym].features.get(name)
        return None if arr is None else float(arr[i])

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
            entry = entry_price(ref, xr, side)
            levels = plan.levels(
                entry,
                atr=feature(sym, "atr", sig_i),
                structure_stop=feature(sym, "structure_stop", sig_i),
                side=side,
            )
            if levels is None:
                skip("stop could not be placed (too close, too far or no reference)")
                continue
            stop, targets = levels
            capital = mark(k)
            sym_rules = (rules or {}).get(sym, default_rules)
            try:
                if futures:
                    sized_f = plan_futures_position(
                        capital=Decimal(str(capital)),
                        entry=Decimal(str(entry)),
                        stop=Decimal(str(stop)),
                        targets=[Decimal(str(x)) for x in targets],
                        side="long" if side > 0 else "short",
                        limits=limits,
                        costs=costs,
                        maker_fee_rate=maker_rate,
                        rules=sym_rules,
                        portfolio=PortfolioState(
                            open_positions=len(positions),
                            open_exposure=Decimal(str(sum(margins.values()))),
                            realized_pnl_today=Decimal(str(min(0.0, realized_today))),
                        ),
                        max_leverage=config.max_leverage,
                        maintenance_margin=mmr,
                    )
                    status, reasons_, qty_d, risk_d = (
                        sized_f.status,
                        sized_f.reasons,
                        sized_f.quantity,
                        sized_f.risk_amount,
                    )
                else:
                    open_exposure = sum(p.entry_price * p.quantity for p in positions.values())
                    sized = plan_long_position(
                        capital=Decimal(str(capital)),
                        entry=Decimal(str(entry)),
                        stop=Decimal(str(stop)),
                        targets=[Decimal(str(x)) for x in targets],
                        limits=limits,
                        costs=costs,
                        rules=sym_rules,
                        portfolio=PortfolioState(
                            open_positions=len(positions),
                            open_exposure=Decimal(str(open_exposure)),
                            realized_pnl_today=Decimal(str(min(0.0, realized_today))),
                        ),
                    )
                    status, reasons_, qty_d, risk_d = (
                        sized.status,
                        sized.reasons,
                        sized.quantity,
                        sized.risk_amount,
                    )
            except ValueError:
                skip("invalid plan")
                continue
            if status != "ok":
                skip(reason_group(reasons_[0]) if reasons_ else "blocked by risk limits")
                continue
            qty = float(qty_d)
            if not futures and entry * qty * (1 + config.fee) > cash:
                skip("not enough cash")
                continue
            p = open_position(
                symbol=sym,
                signal_time=int(b.open_time[sig_i]),
                time=t,
                ref_open=ref,
                entry=entry,
                stop=stop,
                targets=targets,
                quantity=qty,
                risk_amount=float(risk_d),
                plan=plan,
                rules=xr,
                reasons=signals[sym].reasons(sig_i),
                side=side,
                atr=feature(sym, "atr", sig_i),
            )
            cash -= side * entry * qty + p.entry_fee
            positions[sym] = p
            if futures:
                margins[sym] = float(sized_f.margin)
        pending = []
        if funding:
            settle_funding(t)

        # 2) manage open positions on this bar
        for sym in list(positions):
            p = positions[sym]
            b = m15[sym]
            if not tl.present[sym][k]:
                if t > int(b.open_time[-1]):  # this symbol's data ended (e.g. delisted)
                    book(
                        p,
                        [
                            close(
                                p,
                                int(b.open_time[-1]),
                                float(b.close[-1]),
                                p.quantity,
                                "data_end",
                                market=True,
                                rules=xr,
                            )
                        ],
                    )
                    trades.append(to_trade(p, "data_end"))
                    del positions[sym]
                    margins.pop(sym, None)
                continue
            i = int(tl.index[sym][k])
            fills, reason = step(
                p, t, float(b.open[i]), float(b.high[i]), float(b.low[i]), float(b.close[i]), plan, xr
            )
            book(p, fills)
            if reason is not None:
                trades.append(to_trade(p, reason))
                del positions[sym]
                margins.pop(sym, None)
                cooldown_until[sym] = k + config.cooldown_bars

        # 3) end of the window: close what is left at this bar's close
        last_bar = k == len(tl.times) - 1
        if last_bar:
            for sym in list(positions):
                p = positions.pop(sym)
                c = float(m15[sym].close[tl.index[sym][k]])
                book(p, [close(p, t, c, p.quantity, "end", market=True, rules=xr)])
                trades.append(to_trade(p, "end"))
                margins.pop(sym, None)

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
