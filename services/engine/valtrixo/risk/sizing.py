"""Spot position sizing (long only). Pure Decimal arithmetic, no I/O.

    risk amount    = capital x risk %
    loss per unit  = entry x (1 + c) - stop x (1 - c)        c = fee + slippage + half spread, per fill
    quantity       = risk amount / loss per unit, rounded DOWN to the exchange step size
    reward per unit = target x (1 - c) - entry x (1 + c)
    R:R            = reward per unit / loss per unit

Then the quantity is capped by the remaining portfolio-exposure room and checked against the exchange's
minimum quantity and minimum order value. Limits are never relaxed: a plan that breaks one is returned
with ``status = "blocked"`` and the reasons, never silently resized past a limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Literal

ZERO = Decimal(0)
HUNDRED = Decimal(100)
BPS = Decimal(10_000)
CENT = Decimal("0.01")
DEFAULT_QTY_STEP = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class CostModel:
    """Per-fill costs as fractions (0.001 = 0.1%)."""

    fee_rate: Decimal
    slippage: Decimal
    half_spread: Decimal = ZERO

    @classmethod
    def from_settings(
        cls, fee_rate_pct: Decimal, slippage_bps: Decimal, spread_bps: Decimal | None
    ) -> CostModel:
        half = (spread_bps or ZERO) / 2 / BPS
        return cls(fee_rate=fee_rate_pct / HUNDRED, slippage=slippage_bps / BPS, half_spread=half)

    @property
    def per_fill(self) -> Decimal:
        return self.fee_rate + self.slippage + self.half_spread


@dataclass(frozen=True, slots=True)
class SymbolRules:
    """Binance filters: LOT_SIZE.stepSize / minQty, NOTIONAL.minNotional, PRICE_FILTER.tickSize."""

    step_size: Decimal | None = None
    min_qty: Decimal | None = None
    min_notional: Decimal | None = None
    tick_size: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RiskLimits:
    risk_per_trade_pct: Decimal
    max_open_positions: int
    daily_loss_limit_pct: Decimal
    min_risk_reward: Decimal
    max_portfolio_exposure_pct: Decimal
    consecutive_loss_warning: int


@dataclass(frozen=True, slots=True)
class PortfolioState:
    open_positions: int = 0
    open_exposure: Decimal = ZERO  # quote value of open positions at entry
    realized_pnl_today: Decimal = ZERO  # UTC day, after fees
    consecutive_losses: int = 0


@dataclass(frozen=True, slots=True)
class TargetPlan:
    price: Decimal
    reward_per_unit: Decimal
    risk_reward: Decimal
    profit: Decimal  # if the whole quantity exits here, after costs


@dataclass(slots=True)
class PositionPlan:
    status: Literal["ok", "blocked"]
    quantity: Decimal
    notional: Decimal
    risk_budget: Decimal  # capital x risk %
    risk_amount: Decimal  # actual loss if stopped out, after costs and rounding
    risk_pct_of_capital: Decimal
    price_risk_per_unit: Decimal  # entry - stop
    loss_per_unit: Decimal  # including costs
    estimated_costs_if_stopped: Decimal
    exposure_after_pct: Decimal
    targets: list[TargetPlan]
    primary_risk_reward: Decimal | None
    caps_applied: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)  # why the plan is blocked
    warnings: list[str] = field(default_factory=list)


def round_down(value: Decimal, step: Decimal | None) -> Decimal:
    """Largest multiple of ``step`` that is <= ``value`` (exchange quantity rounding)."""
    step = step if step and step > 0 else DEFAULT_QTY_STEP
    if value <= 0:
        return ZERO
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def is_multiple(value: Decimal, step: Decimal) -> bool:
    return step > 0 and (value / step) == (value / step).to_integral_value()


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def plan_long_position(
    *,
    capital: Decimal,
    entry: Decimal,
    stop: Decimal,
    targets: list[Decimal],
    limits: RiskLimits,
    costs: CostModel,
    rules: SymbolRules,
    portfolio: PortfolioState,
) -> PositionPlan:
    if capital <= 0:
        raise ValueError("modal trading harus lebih dari nol; isi di Pengaturan > Modal & risiko")
    if entry <= 0 or stop <= 0:
        raise ValueError("entry dan stop loss harus lebih dari nol")
    if stop >= entry:
        raise ValueError("posisi spot hanya long: stop loss harus di bawah entry")
    if any(t <= entry for t in targets):
        raise ValueError("semua take profit harus di atas entry")
    if targets != sorted(targets):
        raise ValueError("take profit harus urut naik (TP1 < TP2 < TP3)")

    c = costs.per_fill
    reasons: list[str] = []
    warnings: list[str] = []
    caps: list[str] = []

    risk_budget = capital * limits.risk_per_trade_pct / HUNDRED
    loss_per_unit = entry * (1 + c) - stop * (1 - c)
    quantity = round_down(risk_budget / loss_per_unit, rules.step_size)

    exposure_room = capital * limits.max_portfolio_exposure_pct / HUNDRED - portfolio.open_exposure
    if exposure_room <= 0:
        quantity = ZERO
        reasons.append("Eksposur portofolio maksimal sudah tercapai.")
    elif quantity * entry > exposure_room:
        quantity = round_down(exposure_room / entry, rules.step_size)
        caps.append("max_portfolio_exposure")
        warnings.append(
            "Ukuran dikurangi supaya tetap di bawah eksposur maksimal; risiko trade ini lebih kecil dari "
            "rencana."
        )

    if portfolio.open_positions >= limits.max_open_positions:
        reasons.append(
            f"Sudah ada {portfolio.open_positions} posisi terbuka; batasnya {limits.max_open_positions}."
        )

    daily_limit = capital * limits.daily_loss_limit_pct / HUNDRED
    loss_today = max(ZERO, -portfolio.realized_pnl_today)
    if loss_today >= daily_limit:
        reasons.append(
            f"Batas rugi harian tercapai: rugi {money(loss_today)} hari ini, batasnya {money(daily_limit)}."
        )

    notional = quantity * entry
    if quantity <= 0 and not reasons:
        reasons.append("Ukuran posisi jadi nol setelah dibulatkan, pada jarak stop ini.")
    if rules.min_qty is not None and 0 < quantity < rules.min_qty:
        reasons.append(
            f"Jumlah {quantity.normalize()} di bawah minimum exchange {rules.min_qty.normalize()}."
        )
    if rules.min_notional is not None and 0 < notional < rules.min_notional:
        reasons.append(
            f"Nilai order {money(notional)} di bawah minimum exchange {rules.min_notional.normalize()}."
        )

    risk_amount = quantity * loss_per_unit
    if loss_today < daily_limit and loss_today + risk_amount > daily_limit:
        warnings.append("Kalau trade ini kena stop, rugi hari ini akan melewati batas rugi harian.")

    target_plans: list[TargetPlan] = []
    for t in targets:
        reward = t * (1 - c) - entry * (1 + c)
        target_plans.append(
            TargetPlan(t, reward, (reward / loss_per_unit).quantize(CENT), money(reward * quantity))
        )
    primary = target_plans[0].risk_reward if target_plans else None
    if primary is None:
        warnings.append("Take profit tidak diisi, jadi risk/reward tidak dicek.")
    elif primary < limits.min_risk_reward:
        reasons.append(
            f"Risk/reward ke TP1 cuma 1:{primary}; minimalnya 1:{limits.min_risk_reward.normalize()}."
        )

    if rules.tick_size:
        off_tick = [
            label
            for label, price in [("entry", entry), ("stop", stop)]
            + [(f"TP{i + 1}", t) for i, t in enumerate(targets)]
            if not is_multiple(price, rules.tick_size)
        ]
        if off_tick:
            warnings.append(
                f"{', '.join(off_tick)} bukan kelipatan tick size {rules.tick_size.normalize()}; "
                "exchange akan menolak atau membulatkan harga itu."
            )
    if portfolio.consecutive_losses >= limits.consecutive_loss_warning:
        warnings.append(
            f"Sudah kalah {portfolio.consecutive_losses} kali beruntun. Pertimbangkan istirahat dulu "
            "sebelum trade berikutnya."
        )

    return PositionPlan(
        status="blocked" if reasons else "ok",
        quantity=quantity,
        notional=money(notional),
        risk_budget=money(risk_budget),
        risk_amount=money(risk_amount),
        risk_pct_of_capital=(risk_amount / capital * HUNDRED).quantize(CENT),
        price_risk_per_unit=entry - stop,
        loss_per_unit=loss_per_unit,
        estimated_costs_if_stopped=money(quantity * c * (entry + stop)),
        exposure_after_pct=((portfolio.open_exposure + notional) / capital * HUNDRED).quantize(CENT),
        targets=target_plans,
        primary_risk_reward=primary,
        caps_applied=caps,
        reasons=reasons,
        warnings=warnings,
    )
