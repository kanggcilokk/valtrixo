"""Short positions, maker/taker fees, funding and the futures leverage recommendation."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from valtrixo.backtest.positions import (
    ExecutionRules,
    apply_funding,
    entry_price,
    open_position,
    step,
    to_trade,
)
from valtrixo.risk.futures import liquidation_price, plan_futures_position, safe_leverage
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules
from valtrixo.signals.exits import ExitPlan, TakeProfit

BAR = 15 * 60_000
FUT = ExecutionRules(fee=0.0005, market_cost=0.0006, trade_through=0.0001, maker_fee=0.0002)
PLAN = ExitPlan(0.03, (TakeProfit(0.03, 0.5), TakeProfit(0.06, 0.5)), trail_pct=None, max_hold_hours=48)
LIMITS = RiskLimits(D(1), 3, D(3), D(0), D(100), 3)
COSTS = CostModel(D("0.0005"), D("0.0005"), D("0.0001"))


def short_at(ref: float, plan: ExitPlan = PLAN) -> tuple[float, float, list[float]]:
    entry = entry_price(ref, FUT, side=-1)
    levels = plan.levels(entry, side=-1)
    assert levels is not None
    return entry, levels[0], levels[1]


def test_short_levels_mirror_the_long_ones() -> None:
    entry, stop, targets = short_at(100.0)
    assert entry == pytest.approx(99.94)  # a market sell fills below the open
    assert stop == pytest.approx(entry * 1.03) and targets == pytest.approx([entry * 0.97, entry * 0.94])
    r = ExitPlan(0.05, (TakeProfit(1.0, 0.5), TakeProfit(2.0, 0.5)), stop_mode="atr", targets_in_r=True)
    stop_r, tps_r = r.levels(100.0, atr=1.5, side=-1) or (0, [])
    assert stop_r == pytest.approx(103.0) and tps_r == pytest.approx([97.0, 94.0])
    s = ExitPlan(0.05, (TakeProfit(1.0, 1.0),), stop_mode="structure", targets_in_r=True)
    stop_s, _ = s.levels(100.0, structure_stop=102.0, side=-1) or (0, [])
    assert stop_s == pytest.approx(102.0 * 1.001)
    assert s.levels(100.0, structure_stop=99.0, side=-1) is None  # a "high" below the entry is no stop


def test_short_target_then_breakeven_stop_with_maker_fee() -> None:
    entry, stop, targets = short_at(100.0)
    p = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=entry,
        stop=stop,
        targets=targets,
        quantity=2.0,
        risk_amount=6.5,
        plan=PLAN,
        rules=FUT,
        side=-1,
    )
    fills, reason = step(p, BAR, 100.0, 100.5, entry * 0.97 * 0.999, 97.5, PLAN, FUT)
    assert reason is None and [f.reason for f in fills] == ["tp1"] and p.quantity == pytest.approx(1.0)
    assert fills[0].fee == pytest.approx(entry * 0.97 * 1.0 * 0.0002)  # limit fill pays the maker fee
    assert p.next_stop == pytest.approx(entry)  # break-even applies from the next bar
    fills, reason = step(p, 2 * BAR, 98.0, entry + 0.5, 97.8, 99.9, PLAN, FUT)
    assert reason == "breakeven" and fills[0].ref == pytest.approx(entry)
    assert fills[0].price == pytest.approx(entry * 1.0006)  # buying back costs slippage and half the spread
    tr = to_trade(p, reason)
    expected = (entry - entry * 0.97) * 1.0 + (entry - entry * 1.0006) * 1.0
    fees = entry * 2 * 0.0005 + entry * 0.97 * 0.0002 + entry * 1.0006 * 0.0005
    assert tr.side == -1 and tr.pnl == pytest.approx(expected - fees)
    assert tr.mfe_pct > 2.9 and tr.mae_pct < 0


def test_short_stop_gap_and_trailing() -> None:
    entry, stop, targets = short_at(100.0)
    p = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=entry,
        stop=stop,
        targets=targets,
        quantity=1.0,
        risk_amount=3.5,
        plan=PLAN,
        rules=FUT,
        side=-1,
    )
    step(p, BAR, 100.0, 101.0, 99.0, 100.5, PLAN, FUT)
    fills, reason = step(p, 2 * BAR, 105.0, 106.0, 104.0, 105.0, PLAN, FUT)  # gapped above the stop
    assert reason == "stop" and fills[0].ref == 105.0 and fills[0].price == pytest.approx(105.0 * 1.0006)
    assert to_trade(p, reason).r_multiple < -1

    trail = ExitPlan(0.03, (), trail_pct=0.02, max_hold_hours=48)
    e = entry_price(100.0, FUT, side=-1)
    q = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=e,
        stop=e * 1.03,
        targets=[],
        quantity=1.0,
        risk_amount=3.0,
        plan=trail,
        rules=FUT,
        side=-1,
    )
    step(q, BAR, 100.0, 100.2, 95.0, 95.5, trail, FUT)
    assert q.next_stop == pytest.approx(95.0 * 1.02)
    fills, reason = step(q, 2 * BAR, 95.5, 97.5, 95.2, 97.0, trail, FUT)
    assert reason == "trail" and fills[0].ref == pytest.approx(96.9)
    assert to_trade(q, reason).pnl > 0


def test_funding_paid_by_longs_and_received_by_shorts() -> None:
    long = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=100.0,
        stop=97.0,
        targets=[],
        quantity=2.0,
        risk_amount=6.0,
        plan=ExitPlan(0.03, ()),
        rules=FUT,
    )
    short = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=100.0,
        stop=103.0,
        targets=[],
        quantity=2.0,
        risk_amount=6.0,
        plan=ExitPlan(0.03, ()),
        rules=FUT,
        side=-1,
    )
    assert apply_funding(long, 0.0001, 101.0) == pytest.approx(0.0202)
    assert apply_funding(short, 0.0001, 101.0) == pytest.approx(-0.0202)
    for p in (long, short):
        step(p, BAR + 48 * 3_600_000, 100.0, 100.0, 100.0, 100.0, ExitPlan(0.03, (), max_hold_hours=1), FUT)
    assert to_trade(long, "time").funding == pytest.approx(0.0202)
    assert to_trade(short, "time").pnl - to_trade(long, "time").pnl == pytest.approx(0.0404, abs=1e-3)


def test_leverage_recommendation_example() -> None:
    plan = plan_futures_position(
        capital=D(1000),
        entry=D(100),
        stop=D(98),
        targets=[D(104)],
        side="long",
        limits=LIMITS,
        costs=COSTS,
        maker_fee_rate=D("0.0002"),
        rules=SymbolRules(D("0.001")),
        portfolio=PortfolioState(),
    )
    assert plan.status == "ok" and plan.leverage == 2  # 451 USDT of position, 333 USDT of margin per trade
    assert plan.notional == D("450.80") and plan.margin == D("225.40")
    assert plan.liquidation_price == D("51.00")  # 100 x (1 - 1/2 + 1%)
    assert plan.risk_amount <= D(10) and plan.risk_amount > D("9.99")
    assert plan.max_safe_leverage == 20 and plan.targets[0].risk_reward > D("1.7")

    short = plan_futures_position(
        capital=D(1000),
        entry=D(100),
        stop=D(102),
        targets=[D(96), D(94)],
        side="short",
        limits=LIMITS,
        costs=COSTS,
        maker_fee_rate=D("0.0002"),
        rules=SymbolRules(D("0.001")),
        portfolio=PortfolioState(),
        funding_rate=D("0.0001"),
    )
    assert short.leverage == 2 and short.liquidation_price == D("149.00")
    assert short.funding_per_8h is not None and short.funding_per_8h < 0  # shorts receive a positive rate


def test_leverage_caps_reduce_the_size() -> None:
    tight = plan_futures_position(
        capital=D(1000),
        entry=D(100),
        stop=D("99.5"),
        targets=[D(101)],
        side="long",
        limits=LIMITS,
        costs=COSTS,
        maker_fee_rate=D("0.0002"),
        rules=SymbolRules(D("0.001")),
        portfolio=PortfolioState(),
    )
    assert tight.leverage == 3 and tight.notional == D("999.90") and "leverage" in tight.caps_applied
    assert tight.risk_amount < D(10) and "leverage maksimalmu 3x" in tight.warnings[0]
    assert safe_leverage(D("0.04"), D("0.01"), D(2)) == 11
    # liquidation stays at least twice as far as the stop at the safe cap
    wide = plan_futures_position(
        capital=D(1000),
        entry=D(100),
        stop=D(80),
        targets=[D(130)],
        side="long",
        limits=LIMITS,
        costs=COSTS,
        maker_fee_rate=D("0.0002"),
        rules=SymbolRules(D("0.001")),
        portfolio=PortfolioState(),
        max_leverage=10,
    )
    assert wide.max_safe_leverage == 2 and wide.leverage <= 2
    assert D(100) - wide.liquidation_price >= 2 * (D(100) - D(80)) - D("1.01")
    assert liquidation_price(D(100), 1, D("0.01"), -1) == D("199.00")
    full = plan_futures_position(
        capital=D(1000),
        entry=D(100),
        stop=D(98),
        targets=[D(104)],
        side="long",
        limits=LIMITS,
        costs=COSTS,
        maker_fee_rate=D("0.0002"),
        rules=SymbolRules(D("0.001")),
        portfolio=PortfolioState(open_positions=1, open_exposure=D(1000)),
    )
    assert full.status == "blocked" and "Margin habis" in full.reasons[0]
    with pytest.raises(ValueError, match="di atas entry untuk short"):
        plan_futures_position(
            capital=D(1000),
            entry=D(100),
            stop=D(98),
            targets=[D(96)],
            side="short",
            limits=LIMITS,
            costs=COSTS,
            maker_fee_rate=D("0.0002"),
            rules=SymbolRules(),
            portfolio=PortfolioState(),
        )


def test_atr_trailing_stop_without_targets_long_and_short() -> None:
    plan = ExitPlan(0.05, (), stop_mode="atr", atr_mult=2.0, trail_atr_mult=3.0, breakeven_after_tp1=False)
    assert plan.label() == "stop 2x ATR, trail 3x ATR, maks 48 jam"
    assert ExitPlan.from_dict(plan.to_dict()) == plan
    with pytest.raises(ValueError, match="not both"):
        ExitPlan(0.05, (), trail_pct=0.04, trail_atr_mult=3.0)
    stop, targets = plan.levels(100.0, atr=2.0) or (0, [1.0])
    assert stop == pytest.approx(96.0) and targets == []
    rules = ExecutionRules(fee=0.0, market_cost=0.0, trade_through=0.0)
    p = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=100.0,
        stop=stop,
        targets=[],
        quantity=1.0,
        risk_amount=4.0,
        plan=plan,
        rules=rules,
        atr=2.0,
    )
    assert p.trail_active and p.trail_distance == pytest.approx(6.0)
    step(p, BAR, 100.0, 101.0, 99.0, 100.5, plan, rules)
    assert p.next_stop is None  # 101 - 6 = 95 is below the 96 stop: nothing changes yet
    step(p, 2 * BAR, 101.0, 110.0, 100.5, 109.0, plan, rules)
    assert p.next_stop == pytest.approx(104.0)
    fills, reason = step(p, 3 * BAR, 108.0, 108.5, 103.0, 103.5, plan, rules)
    assert reason == "trail" and fills[0].price == pytest.approx(104.0)
    assert to_trade(p, reason).r_multiple == pytest.approx(1.0)

    s = open_position(
        symbol="X",
        signal_time=0,
        time=BAR,
        ref_open=100.0,
        entry=100.0,
        stop=104.0,
        targets=[],
        quantity=1.0,
        risk_amount=4.0,
        plan=plan,
        rules=rules,
        side=-1,
        atr=2.0,
    )
    step(s, BAR, 100.0, 100.5, 90.0, 91.0, plan, rules)
    assert s.next_stop == pytest.approx(96.0)
    fills, reason = step(s, 2 * BAR, 92.0, 97.0, 91.5, 96.5, plan, rules)
    assert reason == "trail" and to_trade(s, reason).pnl == pytest.approx(4.0)


def test_trend_grid_tries_no_target_and_atr_trails() -> None:
    from valtrixo.backtest.optimize import GridSpec
    from valtrixo.signals.strategies import TREND_GRID

    plans = GridSpec.from_dict(TREND_GRID).plans()
    labels = [p.label() for p in plans]
    assert len(plans) == 12 and len(set(labels)) == 12
    assert all(p.trail_atr_mult for p in plans)
    assert all(not p.take_profits for p in plans)
    assert "stop 3x ATR, trail 4x ATR, maks 14 hari" in labels
