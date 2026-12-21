"""USDT-M futures position sizing with a leverage recommendation (long or short, isolated margin).

Pure Decimal arithmetic, no I/O. The loss at the stop is set by the risk per trade, exactly as in spot;
leverage only decides how much margin the position locks:

    risk amount     = capital x risk %
    loss per unit   = |entry - stop| plus taker fee, slippage and half the spread on both fills
    quantity        = risk amount / loss per unit, rounded DOWN to the step size
    margin budget   = capital / max open positions, and never more than the margin still free
    leverage        = the smallest whole number that fits the position into the margin budget

Leverage is capped twice: by your maximum, and so that the (approximate, isolated-margin) liquidation price
is at least ``liq_buffer`` times farther from the entry than the stop:

    liquidation distance ~= 1 / leverage - maintenance margin rate  >=  liq_buffer x stop distance

When the position needs more leverage than the cap allows, the quantity is reduced (the trade then risks
less than planned, and says so). Limits are never relaxed silently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from valtrixo.risk.sizing import (
    CENT,
    HUNDRED,
    ZERO,
    CostModel,
    PortfolioState,
    RiskLimits,
    SymbolRules,
    TargetPlan,
    is_multiple,
    money,
    round_down,
)

ONE = Decimal(1)
MAX_EXCHANGE_LEVERAGE = 125


@dataclass(slots=True)
class FuturesPlan:
    status: Literal["ok", "blocked"]
    side: Literal["long", "short"]
    quantity: Decimal
    notional: Decimal
    leverage: int  # recommended
    max_safe_leverage: int  # highest leverage that keeps liquidation beyond the buffer
    margin: Decimal  # notional / leverage, locked in the isolated position
    margin_budget: Decimal
    liquidation_price: Decimal  # approximate, isolated margin
    liquidation_distance_pct: Decimal
    stop_distance_pct: Decimal
    risk_budget: Decimal
    risk_amount: Decimal
    risk_pct_of_capital: Decimal
    loss_per_unit: Decimal
    targets: list[TargetPlan]
    primary_risk_reward: Decimal | None
    funding_per_8h: Decimal | None  # paid (positive) or received (negative) at the current rate
    caps_applied: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def safe_leverage(stop_distance: Decimal, maintenance_margin: Decimal, liq_buffer: Decimal) -> int:
    """Highest whole leverage whose liquidation distance stays at least ``liq_buffer`` x the stop distance."""
    need = liq_buffer * stop_distance + maintenance_margin
    if need <= 0:
        return MAX_EXCHANGE_LEVERAGE
    return max(1, min(MAX_EXCHANGE_LEVERAGE, int((ONE / need).to_integral_value(rounding=ROUND_FLOOR))))


def liquidation_price(entry: Decimal, leverage: int, maintenance_margin: Decimal, side: int) -> Decimal:
    """Approximate isolated-margin liquidation price (ignores fees and the exchange's margin tiers)."""
    move = ONE / Decimal(leverage) - maintenance_margin
    return max(ZERO, entry * (1 - side * move))


def plan_futures_position(
    *,
    capital: Decimal,
    entry: Decimal,
    stop: Decimal,
    targets: list[Decimal],
    side: Literal["long", "short"],
    limits: RiskLimits,
    costs: CostModel,
    maker_fee_rate: Decimal,
    rules: SymbolRules,
    portfolio: PortfolioState,
    max_leverage: int = 3,
    maintenance_margin: Decimal = Decimal("0.01"),
    liq_buffer: Decimal = Decimal(2),
    funding_rate: Decimal | None = None,
) -> FuturesPlan:
    """``portfolio.open_exposure`` is the margin already locked in open futures positions."""
    s = 1 if side == "long" else -1
    if capital <= 0:
        raise ValueError("modal trading harus lebih dari nol; isi di Pengaturan > Modal & risiko")
    if entry <= 0 or stop <= 0:
        raise ValueError("entry dan stop loss harus lebih dari nol")
    if s * (entry - stop) <= 0:
        raise ValueError("stop loss harus di bawah entry untuk long dan di atas entry untuk short")
    if any(s * (t - entry) <= 0 for t in targets):
        raise ValueError("take profit harus di atas entry untuk long dan di bawah entry untuk short")
    if targets != sorted(targets, reverse=s < 0):
        raise ValueError("take profit harus urut dari yang terdekat (TP1 dulu)")
    if not 1 <= max_leverage <= MAX_EXCHANGE_LEVERAGE:
        raise ValueError("leverage maksimal harus antara 1 dan 125")

    c = costs.per_fill
    reasons: list[str] = []
    warnings: list[str] = []
    caps: list[str] = []

    risk_budget = capital * limits.risk_per_trade_pct / HUNDRED
    loss_per_unit = s * (entry - stop) + c * (entry + stop)
    quantity = round_down(risk_budget / loss_per_unit, rules.step_size)
    stop_distance = s * (entry - stop) / entry

    safe = safe_leverage(stop_distance, maintenance_margin, liq_buffer)
    cap = min(max_leverage, safe)
    per_trade = capital / Decimal(max(1, limits.max_open_positions))
    free = capital * limits.max_portfolio_exposure_pct / HUNDRED - portfolio.open_exposure
    margin_budget = min(per_trade, free)
    if margin_budget <= 0:
        quantity = ZERO
        reasons.append("Margin habis: posisi futures yang terbuka sudah memakai eksposur maksimalmu.")
        margin_budget = ZERO
    elif quantity * entry > margin_budget * cap:
        quantity = round_down(margin_budget * cap / entry, rules.step_size)
        why = (
            f"dengan stop {(stop_distance * HUNDRED).quantize(CENT)}% yang aman paling tinggi {cap}x"
            if safe < max_leverage
            else f"leverage maksimalmu {max_leverage}x"
        )
        caps.append("leverage")
        warnings.append(
            f"Ukuran dikurangi karena {why}; risiko trade ini lebih kecil dari risiko per trade-mu."
        )

    notional = quantity * entry
    leverage = 1
    if margin_budget > 0 and notional > 0:
        leverage = max(1, int((notional / margin_budget).to_integral_value(rounding=ROUND_CEILING)))
        leverage = min(leverage, cap)
    margin = notional / Decimal(leverage) if notional > 0 else ZERO
    liq = liquidation_price(entry, leverage, maintenance_margin, s)
    liq_distance = (ONE / Decimal(leverage) - maintenance_margin) * HUNDRED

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
        reward = s * (t - entry) - c * entry - maker_fee_rate * t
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

    funding = None
    if funding_rate is not None:
        funding = money(s * notional * funding_rate)
        if funding > 0 and risk_amount > 0 and funding * 3 > risk_amount * Decimal("0.1"):
            warnings.append(
                f"Funding untuk arah ini sedang mahal: sekitar {funding} USDT per 8 jam, "
                f"{money(funding * 3)} sehari."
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
                "bulatkan saat memasang order."
            )
    if portfolio.consecutive_losses >= limits.consecutive_loss_warning:
        warnings.append(
            f"Sudah kalah {portfolio.consecutive_losses} kali beruntun. Pertimbangkan istirahat dulu "
            "sebelum trade berikutnya."
        )

    return FuturesPlan(
        status="blocked" if reasons else "ok",
        side=side,
        quantity=quantity,
        notional=money(notional),
        leverage=leverage,
        max_safe_leverage=safe,
        margin=money(margin),
        margin_budget=money(margin_budget),
        liquidation_price=liq,
        liquidation_distance_pct=liq_distance.quantize(CENT),
        stop_distance_pct=(stop_distance * HUNDRED).quantize(CENT),
        risk_budget=money(risk_budget),
        risk_amount=money(risk_amount),
        risk_pct_of_capital=(risk_amount / capital * HUNDRED).quantize(CENT),
        loss_per_unit=loss_per_unit,
        targets=target_plans,
        primary_risk_reward=primary,
        funding_per_8h=funding,
        caps_applied=caps,
        reasons=reasons,
        warnings=warnings,
    )
