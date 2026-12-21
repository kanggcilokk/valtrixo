import numpy as np
import pytest

from tests.synthetic import T0, frames_from_15m, manual_bars, trending_15m
from valtrixo.backtest.benchmarks import buy_and_hold, decision_bars, hold_curve, max_drawdown_pct
from valtrixo.backtest.engine import BacktestConfig
from valtrixo.backtest.optimize import run_mode
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.signals.exits import PRESETS
from valtrixo.signals.strategies import get_strategy


def test_hold_curve_pays_costs_both_sides_and_measures_the_drop() -> None:
    # 100 -> 80 -> 120 over three hours of 15m bars
    rows = (
        [(100.0, 100.0, 100.0, 100.0)] * 4
        + [(80.0, 80.0, 80.0, 80.0)] * 4
        + [(120.0, 120.0, 120.0, 120.0)] * 4
    )
    m15 = manual_bars(rows)
    frames = frames_from_15m(m15)
    got = hold_curve(m15, frames[Timeframe.H1], T0, T0 + 3 * HOUR_MS, 0.001)
    assert got is not None
    ret, curve = got
    assert ret == pytest.approx(120 * 0.999 / (100 * 1.001) - 1)
    assert max_drawdown_pct(curve) == pytest.approx(20.0, abs=0.01)
    assert hold_curve(m15, frames[Timeframe.H1], T0 + 5 * DAY_MS, T0 + 6 * DAY_MS, 0.0) is None
    both = buy_and_hold({"A": frames, "B": frames}, T0, T0 + 3 * HOUR_MS, 0.0)
    assert both is not None and both["return_pct"] == pytest.approx(20.0) and both["symbols"] == ["A", "B"]


def test_decision_bars_follow_the_entry_timeframe() -> None:
    times = T0 + np.arange(32, dtype=np.int64) * Timeframe.M15.milliseconds
    assert np.flatnonzero(decision_bars(times, Timeframe.H4)).tolist() == [15, 31]
    assert decision_bars(times, Timeframe.M15).all()


def test_backtests_report_hold_and_random_benchmarks_reproducibly() -> None:
    m15 = trending_15m(n=96 * 200, drift=0.0003, seed=3)
    data = {"AAAUSDT": frames_from_15m(m15)}
    config = BacktestConfig(
        start_ms=T0 + 60 * DAY_MS,
        end_ms=T0 + 199 * DAY_MS,
        exit_plan=PRESETS["trend"],
        initial_equity=1000.0,
        risk_per_trade_pct=1.0,
        fee_rate_pct=0.1,
    )
    strat = get_strategy("trend_4h")
    first = run_mode("historical", strat, data, config, btc=data["AAAUSDT"], options={"random_runs": 4})
    again = run_mode("historical", strat, data, config, btc=data["AAAUSDT"], options={"random_runs": 4})
    b = first["benchmarks"]
    assert b == again["benchmarks"]
    assert b["strategy"]["trades"] == first["metrics"]["trades"] > 0
    assert b["btc_hold"]["return_pct"] > 0  # the synthetic market rises
    assert b["basket_hold"]["symbols"] == ["AAAUSDT"]
    assert b["random"]["runs"] == 4 and 0 <= b["random"]["beaten"] <= 4
    assert all(r["trades"] > 0 for r in b["random_runs"])
    off = run_mode("historical", strat, data, config, options={"benchmarks": False})
    assert "benchmarks" not in off
    assert "benchmarks" not in run_mode("pattern_report", strat, data, config)


def test_trend_strategies_bring_their_own_grid() -> None:
    from datetime import date

    from valtrixo.backtest.runner import BacktestRequest

    def req(strategy: str, grid: dict[str, object]) -> BacktestRequest:
        return BacktestRequest(
            strategy, ["ETHUSDT"], date(2024, 1, 1), date(2024, 6, 1), "grid", grid=dict(grid)
        )

    assert all(not p.take_profits and p.trail_atr_mult for p in req("trend_1d", {}).grid_spec().plans())
    assert all(p.take_profits for p in req("pullback", {}).grid_spec().plans())
    custom = req("trend_1d", {"stop_mode": "pct", "stop_pcts": [0.05], "tp1_pcts": [0.1]}).grid_spec().plans()
    assert len(custom) == 4 and all(p.take_profits for p in custom)
