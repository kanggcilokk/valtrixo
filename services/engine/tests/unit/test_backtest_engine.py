"""Backtester execution rules, checked trade by trade on hand-made bars."""

from dataclasses import replace

import numpy as np
import pytest

from tests.synthetic import T0, frames_from_15m, manual_bars, trending_15m
from valtrixo.backtest.engine import BacktestConfig, run_backtest
from valtrixo.backtest.metrics import compute_metrics, equity_points, max_drawdown
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import ExitPlan, TakeProfit
from valtrixo.signals.strategies import PullbackV1, SignalSet

M15 = Timeframe.M15.milliseconds
PLAN = ExitPlan(0.05, (TakeProfit(0.05, 0.5), TakeProfit(0.10, 0.5)), trail_pct=None, max_hold_hours=48)


def cfg(**kw: object) -> BacktestConfig:
    base = dict(
        start_ms=T0,
        end_ms=T0 + DAY_MS,
        exit_plan=PLAN,
        initial_equity=1000.0,
        risk_per_trade_pct=1.0,
        fee_rate_pct=0.1,
        slippage_bps=0.0,
        spread_bps=0.0,
        trade_through_bps=0.0,
        cooldown_bars=0,
        daily_loss_limit_pct=50.0,
    )
    base.update(kw)
    return BacktestConfig(**base)  # type: ignore[arg-type]


def run(
    rows: list[tuple[float, float, float, float]],
    entries: list[int],
    config: BacktestConfig,
    symbol: str = "AAAUSDT",
    bars: Bars | None = None,
):  # type: ignore[no-untyped-def]
    b = bars or manual_bars(rows)
    sig = np.zeros(len(b), dtype=bool)
    sig[entries] = True
    s = SignalSet(b.open_time, sig, {}, {"vol_ratio": np.ones(len(b))})
    return run_backtest(None, {symbol: {Timeframe.M15: b}}, config, signals={symbol: s})


FLAT = (100.0, 100.5, 99.5, 100.0)


def test_tp1_then_breakeven_matches_hand_calculation() -> None:
    rows = [FLAT, (100, 101, 99.5, 100.5), (100.5, 105.5, 100, 105), (105, 106, 99.9, 100), FLAT]
    res = run(rows, [0], cfg())
    (t,) = res.trades
    # loss per unit = 100 x 1.001 - 95 x 0.999 = 5.195; qty = floor8(10 / 5.195)
    q = 1.92492781
    assert t.quantity == pytest.approx(q, abs=1e-9)
    assert t.entry_time == T0 + M15 and t.entry_price == 100
    assert [f["reason"] for f in t.fills] == ["tp1", "breakeven"]
    assert [f["price"] for f in t.fills] == [105, 100]
    # proceeds 52.5q + 50q less 0.1% fees; cost 100q + 0.1q fee
    assert t.pnl == pytest.approx(2.2975 * q, rel=1e-9)
    assert t.r_multiple == pytest.approx(2.2975 * q / 10.0, rel=1e-6)
    assert t.exit_reason == "breakeven" and t.targets_hit == ["tp1"]
    assert res.equity[-1] == pytest.approx(1000 + 2.2975 * q, rel=1e-9)


def test_entry_fills_next_open_with_slippage_and_spread() -> None:
    rows = [FLAT, (100, 100.5, 99.5, 100), FLAT, FLAT]
    res = run(rows, [0], cfg(slippage_bps=10, spread_bps=4, end_ms=T0 + 4 * M15))
    (t,) = res.trades
    assert t.entry_price == pytest.approx(100 * 1.0012)  # 10 bps + half of 4 bps
    assert t.exit_reason == "end"
    assert t.fills[0]["price"] == pytest.approx(100 * (1 - 0.0012))
    assert t.slippage_cost == pytest.approx(t.quantity * 100 * 0.0012 * 2)


def test_stop_wins_when_a_bar_touches_stop_and_target() -> None:
    rows = [FLAT, FLAT, (100, 111, 94, 100), FLAT]
    (t,) = run(rows, [0], cfg()).trades
    assert t.exit_reason == "stop" and t.fills[0]["price"] == 95 and t.targets_hit == []
    assert t.r_multiple == pytest.approx(-1.0, abs=0.001)


def test_gap_below_stop_fills_at_the_open() -> None:
    rows = [FLAT, FLAT, (90, 91, 89, 90), FLAT]
    (t,) = run(rows, [0], cfg()).trades
    assert t.exit_reason == "stop" and t.fills[0]["price"] == 90
    assert t.r_multiple < -1.9


def test_target_needs_trade_through() -> None:
    rows = [FLAT, FLAT, (100, 105.0, 99.9, 104), (104, 105.2, 103, 104), FLAT]
    t_strict = run(rows, [0], cfg(trade_through_bps=1)).trades[0]
    assert t_strict.fills[0]["time"] == T0 + 3 * M15  # 105.0 did not trade through 105 x 1.0001; 105.2 did


def test_time_stop_exits_at_close() -> None:
    plan = ExitPlan(0.05, (TakeProfit(0.2, 1.0),), max_hold_hours=0.5)
    rows = [FLAT, FLAT, (100, 101, 99, 100.7), FLAT, FLAT]
    (t,) = run(rows, [0], cfg(exit_plan=plan)).trades
    assert t.exit_reason == "time" and t.fills[0]["price"] == 100.7 and t.hold_hours == 0.25
    assert t.exit_time == T0 + 2 * M15


def test_trailing_stop_moves_up_from_the_next_bar() -> None:
    plan = ExitPlan(0.05, (), trail_pct=0.02, max_hold_hours=48)
    rows = [FLAT, (100, 101, 99.5, 100.5), (100.5, 104, 99.5, 103), (103, 103.5, 101, 102), FLAT]
    (t,) = run(rows, [0], cfg(exit_plan=plan)).trades
    # after bar 1 the stop is 101 x 0.98 = 98.98 (so bar 2's low of 99.5 survives); after bar 2: 101.92
    assert t.exit_reason == "trail" and t.fills[0]["price"] == pytest.approx(104 * 0.98)


def test_remainder_trails_after_last_target() -> None:
    plan = ExitPlan(0.05, (TakeProfit(0.02, 0.5),), trail_pct=0.03, max_hold_hours=48)
    rows = [FLAT, FLAT, (100, 102.5, 100, 102), (102, 106, 101, 105.5), (105.5, 106, 102.5, 103), FLAT]
    (t,) = run(rows, [0], cfg(exit_plan=plan)).trades
    assert [f["reason"] for f in t.fills] == ["tp1", "trail"]
    assert t.fills[1]["price"] == pytest.approx(106 * 0.97)


def test_missing_next_bar_cancels_entry() -> None:
    b = manual_bars([FLAT, FLAT, FLAT])
    gappy = Bars(
        b.timeframe,
        b.open_time + np.array([0, M15, 2 * M15]) * np.array([1, 2, 2]),
        b.open,
        b.high,
        b.low,
        b.close,
        b.volume,
    )
    res = run([], [0], cfg(), bars=gappy)
    assert res.trades == [] and res.skipped == {"candle berikutnya tidak ada (data bolong)": 1}


def test_daily_loss_limit_blocks_more_entries() -> None:
    rows = [FLAT, FLAT, (100, 100, 94, 95), FLAT, FLAT, FLAT]
    res = run(rows, [0, 3], cfg(daily_loss_limit_pct=0.5))
    assert len(res.trades) == 1 and res.skipped == {"batas rugi harian tercapai": 1}


def test_position_limit_prefers_stronger_volume() -> None:
    b = manual_bars([FLAT, FLAT, FLAT, FLAT])
    sig = np.array([True, False, False, False])
    signals = {
        "AAAUSDT": SignalSet(b.open_time, sig, {}, {"vol_ratio": np.full(4, 1.2)}),
        "BBBUSDT": SignalSet(b.open_time, sig, {}, {"vol_ratio": np.full(4, 3.0)}),
    }
    data = {s: {Timeframe.M15: b} for s in signals}
    res = run_backtest(None, data, cfg(max_open_positions=1), signals=signals)
    assert [t.symbol for t in res.trades] == ["BBBUSDT"]
    assert res.skipped == {"batas jumlah posisi tercapai": 1}


def test_no_look_ahead_trades_before_cut_are_identical() -> None:
    m15 = trending_15m(9000)
    frames = frames_from_15m(m15)
    start = int(m15.open_time[5000])
    full = run_backtest(
        PullbackV1(), {"X": frames}, cfg(start_ms=start, end_ms=int(m15.open_time[-1])), btc=frames
    )
    assert len(full.trades) >= 3
    cut_time = int(m15.close_time[7500])
    cut_m15 = m15.until(cut_time)
    cut_frames = frames_from_15m(cut_m15)
    part = run_backtest(
        PullbackV1(), {"X": cut_frames}, cfg(start_ms=start, end_ms=cut_time + 1), btc=cut_frames
    )
    done_before = [t for t in full.trades if t.exit_time < cut_time - 2 * DAY_MS]
    assert done_before
    assert [(t.entry_time, round(t.pnl, 9)) for t in part.trades[: len(done_before)]] == [
        (t.entry_time, round(t.pnl, 9)) for t in done_before
    ]


def test_metrics_on_known_trades() -> None:
    rows = [
        FLAT,
        FLAT,
        (100, 106, 100, 105),
        (105, 111, 104, 110),  # win: TP1 then TP2
        FLAT,
        FLAT,
        (100, 100, 94, 95),
        FLAT,
    ]  # loss: stop
    res = run(rows, [0, 4], cfg())
    m = compute_metrics(res)
    assert m["trades"] == 2 and m["wins"] == 1 and m["win_rate_pct"] == 50
    win, loss = res.trades
    assert win.exit_reason == "tp2" and loss.exit_reason == "stop"
    assert m["profit_factor"] == pytest.approx(win.pnl / -loss.pnl, rel=1e-3)
    assert m["target_hit_rate_pct"] == {"tp1": 50.0, "tp2": 50.0}
    assert m["exit_reasons"] == {"tp2": 1, "stop": 1}
    assert any("Cuma 2 trade" in w for w in m["warnings"])
    assert m["total_fees"] == pytest.approx(win.fees + loss.fees, abs=0.01)


def test_max_drawdown_and_equity_points() -> None:
    dd, length = max_drawdown(np.array([100, 120, 90, 130, 117.0]))
    assert dd == pytest.approx(25.0) and length == 1
    res = run([FLAT] * 3000, [], cfg(end_ms=T0 + 3000 * M15))
    pts = equity_points(res, max_points=500)
    assert len(pts) <= 501 and pts[-1][0] == int(res.equity_time[-1])


def test_config_validation() -> None:
    with pytest.raises(ValueError):
        cfg(end_ms=T0)
    with pytest.raises(ValueError):
        cfg(risk_per_trade_pct=25)
    assert replace(cfg(), max_open_positions=2).max_open_positions == 2
    assert HOUR_MS == 4 * M15


def test_zero_trades_are_explained() -> None:
    rows = [FLAT] * 8
    wide = ExitPlan(0.30, (TakeProfit(0.10, 1.0),), max_hold_hours=48)
    # 1% of 10 USDT with a 30% stop is a 0.33 USDT order: below Binance's 5 USDT minimum, so nothing trades.
    res = run(rows, [0, 3], cfg(initial_equity=10.0, exit_plan=wide))
    m = compute_metrics(res)
    assert m["trades"] == 0 and m["signals_found"] == 2
    assert m["skipped_signals"] == {"order di bawah minimum Binance": 2}
    assert m["warnings"][0].startswith("Ditemukan 2 sinyal entry tapi tidak ada yang diambil")
    assert m["warnings"][0].endswith("Naikkan saldo awal atau risiko per trade.")
    none = compute_metrics(run(rows, [], cfg()))
    assert none["signals_found"] == 0 and "tidak menemukan sinyal entry" in none["warnings"][0]


def test_small_orders_are_flagged_when_some_trades_happen() -> None:
    from valtrixo.backtest.metrics import warnings_for

    base = {
        "trades": 40,
        "profit_factor": 1.2,
        "max_drawdown_pct": 5,
        "costs_pct_of_gross_profit": 10,
        "max_consecutive_losses": 2,
        "signals_found": 60,
    }
    small = "order di bawah minimum Binance"
    w = warnings_for(base | {"skipped_signals": {small: 12, "batas jumlah posisi tercapai": 8}})
    assert w == [
        "12 sinyal dilewati karena nilai order-nya di bawah minimum Binance. "
        "Naikkan saldo awal atau risiko per trade."
    ]


def test_starting_balance_typed_with_a_thousands_dot_is_rejected() -> None:
    with pytest.raises(ValueError, match=r"1000, bukan 1\.000"):
        cfg(initial_equity=1.0)


def test_gross_versus_net_and_cost_warning() -> None:
    # TP1 then TP2 at +5%/+10%: gross R uses reference prices with no fees, slippage or spread.
    rows = [FLAT, FLAT, (100, 106, 100, 105), (105, 111, 104, 110), FLAT]
    res = run(rows, [0], cfg(slippage_bps=10))
    (t,) = res.trades
    # targets sit +5% / +10% above the 100.1 fill (100 open + 10 bps slippage); gross uses the 100 open
    assert t.gross_pnl == pytest.approx(
        t.quantity * (0.5 * 100.1 * 1.05 + 0.5 * 100.1 * 1.10 - 100), rel=1e-9
    )
    assert t.gross_r > t.r_multiple > 0
    m = compute_metrics(res)
    assert m["cost_per_trade_r"] == pytest.approx(t.gross_r - t.r_multiple, abs=1e-3)
    from valtrixo.backtest.metrics import warnings_for

    base = {
        "trades": 50,
        "profit_factor": 0.9,
        "max_drawdown_pct": 5,
        "costs_pct_of_gross_profit": 60,
        "max_consecutive_losses": 2,
        "signals_found": 60,
        "skipped_signals": {},
    }
    assert any(
        "Sebelum biaya" in w for w in warnings_for(base | {"expectancy_r": -0.05, "expectancy_r_gross": 0.03})
    )
    assert any(
        "Bahkan sebelum biaya" in w
        for w in warnings_for(base | {"expectancy_r": -0.1, "expectancy_r_gross": -0.04})
    )


def test_atr_and_structure_stops_with_targets_in_r() -> None:
    b = manual_bars([FLAT, FLAT, (100, 104.5, 99.5, 104), FLAT, FLAT])
    sig = np.array([True, False, False, False, False])
    feats = {"vol_ratio": np.ones(5), "atr": np.full(5, 1.5), "structure_stop": np.full(5, 97.0)}
    atr_plan = ExitPlan(0.05, (TakeProfit(1.0, 1.0),), stop_mode="atr", atr_mult=2.0, targets_in_r=True)
    res = run_backtest(
        None,
        {"X": {Timeframe.M15: b}},
        cfg(exit_plan=atr_plan),
        signals={"X": SignalSet(b.open_time, sig, {}, feats)},
    )
    (t,) = res.trades
    assert t.fills[0]["price"] == pytest.approx(103.0)  # entry 100, stop 100 - 2 x 1.5 = 97, TP1 = 100 + 1R
    st_plan = ExitPlan(0.05, (TakeProfit(1.0, 1.0),), stop_mode="structure", targets_in_r=True)
    res = run_backtest(
        None,
        {"X": {Timeframe.M15: b}},
        cfg(exit_plan=st_plan),
        signals={"X": SignalSet(b.open_time, sig, {}, feats)},
    )
    (t,) = res.trades
    stop = 97.0 * 0.999
    assert t.fills[0]["price"] == pytest.approx(100 + (100 - stop))
    no_ref = {"vol_ratio": np.ones(5)}
    res = run_backtest(
        None,
        {"X": {Timeframe.M15: b}},
        cfg(exit_plan=atr_plan),
        signals={"X": SignalSet(b.open_time, sig, {}, no_ref)},
    )
    assert res.trades == [] and list(res.skipped) == [
        "stop tidak bisa dipasang (terlalu dekat, terlalu jauh atau tidak ada acuan)"
    ]
    assert atr_plan.label() == "stop 2x ATR, +1R tutup 100%, maks 48 jam"
