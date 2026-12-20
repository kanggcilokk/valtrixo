"""Position sizing: every expected value below is worked out by hand in the comments."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from valtrixo.risk.sizing import (
    CostModel,
    PortfolioState,
    RiskLimits,
    SymbolRules,
    is_multiple,
    plan_long_position,
    round_down,
)

LIMITS = RiskLimits(
    risk_per_trade_pct=D(1),
    max_open_positions=3,
    daily_loss_limit_pct=D(3),
    min_risk_reward=D(2),
    max_portfolio_exposure_pct=D(50),
    consecutive_loss_warning=3,
)
COSTS = CostModel(fee_rate=D("0.001"), slippage=D("0.0005"))  # c = 0.0015 per fill
RULES = SymbolRules(step_size=D("0.01"), min_qty=D("0.01"), min_notional=D(5), tick_size=D("0.01"))


def plan(**kw: object):  # type: ignore[no-untyped-def]
    args: dict[str, object] = {
        "capital": D(10_000),
        "entry": D(100),
        "stop": D(95),
        "targets": [D(115)],
        "limits": LIMITS,
        "costs": COSTS,
        "rules": RULES,
        "portfolio": PortfolioState(),
    }
    args.update(kw)
    return plan_long_position(**args)  # type: ignore[arg-type]


def test_worked_example_with_costs() -> None:
    p = plan()
    # loss/unit = 100 × 1.0015 − 95 × 0.9985 = 100.15 − 94.8575 = 5.2925
    assert p.loss_per_unit == D("5.2925")
    # 100 ÷ 5.2925 = 18.8946… → rounded down to the 0.01 step
    assert p.quantity == D("18.89")
    assert p.notional == D("1889.00")
    assert p.risk_budget == D("100.00")
    assert p.risk_amount == D("99.98")  # 18.89 × 5.2925 = 99.975325
    assert p.risk_pct_of_capital == D("1.00")
    assert p.estimated_costs_if_stopped == D("5.53")  # 18.89 × 0.0015 × (100 + 95) = 5.525325
    assert p.exposure_after_pct == D("18.89")
    # reward/unit = 115 × 0.9985 − 100.15 = 14.6775; R:R = 14.6775 ÷ 5.2925 = 2.773…
    assert p.targets[0].reward_per_unit == D("14.6775")
    assert p.primary_risk_reward == D("2.77")
    assert p.targets[0].profit == D("277.26")  # 14.6775 × 18.89 = 277.257975
    assert p.status == "ok" and p.reasons == [] and p.caps_applied == []


def test_without_costs_matches_the_textbook_formula() -> None:
    p = plan(costs=CostModel(D(0), D(0)))
    assert p.quantity == D("20.00")  # 100 ÷ (100 − 95)
    assert p.primary_risk_reward == D("3.00")  # (115 − 100) ÷ 5


def test_cost_model_from_settings() -> None:
    c = CostModel.from_settings(D("0.1"), D(5), D(2))
    assert (c.fee_rate, c.slippage, c.half_spread, c.per_fill) == (
        D("0.001"),
        D("0.0005"),
        D("0.0001"),
        D("0.0016"),
    )


@pytest.mark.parametrize(
    ("step", "expected"),
    [(D(1), D(18)), (D("0.001"), D("18.894")), (None, D("18.89466225"))],
)
def test_quantity_rounds_down_to_step(step: D | None, expected: D) -> None:
    assert plan(rules=replace(RULES, step_size=step)).quantity == expected


def test_round_down_helpers() -> None:
    assert round_down(D("1.239"), D("0.01")) == D("1.23")
    assert round_down(D("-1"), D("0.01")) == 0
    assert is_multiple(D("95.05"), D("0.01")) and not is_multiple(D("95.005"), D("0.01"))


def test_exposure_cap_shrinks_size_and_says_so() -> None:
    p = plan(portfolio=PortfolioState(open_exposure=D(4500)))  # room = 5,000 − 4,500 = 500
    assert p.quantity == D("5.00") and p.caps_applied == ["max_portfolio_exposure"]
    assert p.risk_amount == D("26.46")  # 5 × 5.2925
    assert p.status == "ok" and any("exposure" in w for w in p.warnings)


def test_exposure_full_blocks() -> None:
    p = plan(portfolio=PortfolioState(open_exposure=D(5000)))
    assert p.status == "blocked" and p.quantity == 0
    assert any("exposure" in r for r in p.reasons)


def test_max_open_positions_blocks() -> None:
    p = plan(portfolio=PortfolioState(open_positions=3))
    assert p.status == "blocked" and "limit is 3" in p.reasons[0]


def test_daily_loss_limit() -> None:
    reached = plan(portfolio=PortfolioState(realized_pnl_today=D(-300)))  # 3% of 10,000
    assert reached.status == "blocked" and "Daily loss limit reached" in reached.reasons[0]
    close = plan(portfolio=PortfolioState(realized_pnl_today=D(-250)))  # 250 + 99.98 > 300
    assert close.status == "ok" and any("daily loss limit" in w for w in close.warnings)


def test_exchange_minimums_block() -> None:
    assert "below the exchange minimum" in plan(rules=replace(RULES, min_notional=D(2000))).reasons[0]
    assert "below the exchange minimum" in plan(rules=replace(RULES, min_qty=D(20))).reasons[0]


def test_tiny_risk_rounds_to_zero() -> None:
    p = plan(capital=D(10), rules=replace(RULES, step_size=D(1)))  # 0.10 risk ÷ 5.29 < 1 unit
    assert p.quantity == 0 and p.status == "blocked" and "rounds down to zero" in p.reasons[0]


def test_risk_reward_below_minimum_blocks() -> None:
    # reward/unit = 106 × 0.9985 − 100.15 = 5.691; 5.691 ÷ 5.2925 = 1.075
    p = plan(targets=[D(106)])
    assert p.primary_risk_reward == D("1.08") and p.status == "blocked"
    assert "1:1.08" in p.reasons[0]


def test_multiple_targets_and_no_target() -> None:
    p = plan(targets=[D(115), D(120), D(130)])
    # TP2: (120 × 0.9985 − 100.15) ÷ 5.2925 = 19.67 ÷ 5.2925 = 3.716; TP3: 29.655 ÷ 5.2925 = 5.603
    assert [t.risk_reward for t in p.targets] == [D("2.77"), D("3.72"), D("5.60")]
    none = plan(targets=[])
    assert none.primary_risk_reward is None and none.status == "ok"
    assert any("No take-profit" in w for w in none.warnings)


def test_warnings_for_tick_size_and_losing_streak() -> None:
    p = plan(stop=D("95.005"), portfolio=PortfolioState(consecutive_losses=3))
    assert any("stop" in w and "tick size" in w for w in p.warnings)
    assert any("3 losing trades in a row" in w for w in p.warnings)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"stop": D(100)}, "long only"),
        ({"stop": D(101)}, "long only"),
        ({"targets": [D(99)]}, "above the entry"),
        ({"targets": [D(120), D(110)]}, "ascending"),
        ({"capital": D(0)}, "capital"),
        ({"entry": D(0), "stop": D(0)}, "greater than zero"),
    ],
)
def test_invalid_inputs_raise(kw: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        plan(**kw)
