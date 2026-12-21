"""Benchmarks for a backtest: what simply holding would have done, and what random entries with the same exit
plan would have done.

* Buy and hold: buy at the first 15m open of the period, sell at the last 15m close, market cost and fee
  paid on both sides. Funding is ignored. The worst drop is measured on hourly closes.
* Basket: the same, split equally over the tested symbols that had data at the start.
* Random entries: for every period the headline result covers, each symbol gets as many entries as the
  strategy actually traded there, placed on random bars where the strategy could have decided (the close of
  its entry timeframe). Random entries that land while a position is still open are skipped, so when too few
  trades result, more entries are offered (up to 4x) to get close to the strategy's number of trades. Same
  side, same exit plan, same costs and risk. Seeds are fixed, so a rerun gives the same numbers.

If the strategy is not clearly better than random entries, its entries add nothing: the result comes from the
market, the exit plan or luck."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from valtrixo.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from valtrixo.backtest.metrics import compute_metrics
from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import ExitPlan
from valtrixo.signals.strategies import ENTRY_TF, SignalSet

H1_MS = Timeframe.H1.milliseconds
MAX_RANDOM_RUNS = 50


@dataclass(frozen=True)
class Segment:
    start_ms: int
    end_ms: int
    plan: ExitPlan


def hold_curve(
    m15: Bars, h1: Bars, start_ms: int, end_ms: int, cost: float
) -> tuple[float, np.ndarray] | None:
    """(net return as a fraction, hourly value curve starting near 1) for buying at the start and selling at
    the end; None when the symbol has no data in the first day of the period."""
    i = int(np.searchsorted(m15.open_time, start_ms))
    j = int(np.searchsorted(m15.open_time, end_ms)) - 1
    if i >= len(m15) or j <= i or m15.open_time[i] - start_ms > 24 * H1_MS:
        return None
    paid = float(m15.open[i]) * (1 + cost)
    grid = np.arange(start_ms - start_ms % H1_MS, end_ms, H1_MS, dtype=np.int64)
    k = np.searchsorted(h1.open_time, grid, side="right") - 1
    known = (k >= 0) & (h1.open_time[np.maximum(k, 0)] >= start_ms - start_ms % H1_MS)
    curve = np.where(known, h1.close[np.maximum(k, 0)], float(m15.open[i])) / paid
    final = float(m15.close[j]) * (1 - cost) / paid
    return final - 1, np.append(curve, final)


def max_drawdown_pct(curve: np.ndarray) -> float:
    if len(curve) == 0:
        return 0.0
    peak = np.maximum.accumulate(curve)
    return float(np.max(1 - curve / peak) * 100)


def buy_and_hold(
    data: Mapping[str, Mapping[Timeframe, Bars]], start_ms: int, end_ms: int, cost: float
) -> dict[str, Any] | None:
    parts = {
        sym: r
        for sym, frames in data.items()
        if (r := hold_curve(frames[ENTRY_TF], frames[Timeframe.H1], start_ms, end_ms, cost)) is not None
    }
    if not parts:
        return None
    curve = np.mean([c for _, c in parts.values()], axis=0)
    return {
        "return_pct": round(float(np.mean([r for r, _ in parts.values()])) * 100, 2),
        "max_drawdown_pct": round(max_drawdown_pct(curve), 2),
        "symbols": sorted(parts),
    }


def decision_bars(open_time: np.ndarray, tf: Timeframe) -> np.ndarray:
    """15m bars on which a strategy with entry timeframe ``tf`` can decide (its bar has just closed)."""
    closes = open_time + ENTRY_TF.milliseconds
    return np.asarray(closes % tf.milliseconds == 0)


def random_signals(
    signals: Mapping[str, SignalSet],
    counts: Mapping[str, int],
    start_ms: int,
    end_ms: int,
    tf: Timeframe,
    rng: np.random.Generator,
) -> dict[str, SignalSet]:
    out: dict[str, SignalSet] = {}
    for sym, s in signals.items():
        entry = np.zeros(len(s.open_time), dtype=bool)
        n = counts.get(sym, 0)
        if n:
            ok = decision_bars(s.open_time, tf) & (s.open_time >= start_ms) & (s.open_time < end_ms)
            atr = s.features.get("atr")
            if atr is not None:
                ok &= np.isfinite(atr) & (atr > 0)
            idx = np.flatnonzero(ok)
            if len(idx):
                entry[rng.choice(idx, size=min(n, len(idx)), replace=False)] = True
        out[sym] = replace(s, entry=entry)
    return out


def random_entries(
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    segments: Sequence[Segment],
    strategy_trades: Sequence[Any],
    tf: Timeframe,
    runs: int,
) -> list[dict[str, Any]]:
    """One row per random run: trades, average R and the compounded result over the segments."""
    rows: list[dict[str, Any]] = []
    counts = []
    for seg in segments:
        c: dict[str, int] = {}
        for t in strategy_trades:
            if seg.start_ms <= t.entry_time < seg.end_ms:
                c[t.symbol] = c.get(t.symbol, 0) + 1
        counts.append(c)
    for seed in range(runs):
        rng = np.random.default_rng(seed)
        rs: list[float] = []
        growth = 1.0
        for seg, c in zip(segments, counts, strict=True):
            if not c:
                continue
            seg_config = replace(config, start_ms=seg.start_ms, end_ms=seg.end_ms, exit_plan=seg.plan)
            want = sum(c.values())
            res = run_backtest(
                None, data, seg_config, signals=random_signals(signals, c, seg.start_ms, seg.end_ms, tf, rng)
            )
            got = len(res.trades)
            if 0 < got < 0.9 * want:
                # random entries often land while a position is still open and are skipped; offer more so the
                # number of trades taken is close to the strategy's
                scale = min(4.0, 1.1 * want / got)
                more = {sym: max(1, round(n * scale)) for sym, n in c.items()}
                res = run_backtest(
                    None,
                    data,
                    seg_config,
                    signals=random_signals(signals, more, seg.start_ms, seg.end_ms, tf, rng),
                )
            rs += [t.r_multiple for t in res.trades]
            growth *= 1 + compute_metrics(res)["total_return_pct"] / 100
        rows.append(
            {
                "trades": len(rs),
                "expectancy_r": round(float(np.mean(rs)), 3) if rs else None,
                "total_return_pct": round((growth - 1) * 100, 2),
            }
        )
    return rows


def summarize_random(rows: Sequence[Mapping[str, Any]], strategy_r: float | None) -> dict[str, Any] | None:
    valid = [r for r in rows if r["expectancy_r"] is not None]
    if not valid:
        return None
    avg_r = [float(r["expectancy_r"]) for r in valid]
    ret = [float(r["total_return_pct"]) for r in valid]
    return {
        "runs": len(valid),
        "avg_trades": round(float(np.mean([r["trades"] for r in valid])), 1),
        "expectancy_r_mean": round(float(np.mean(avg_r)), 3),
        "expectancy_r_best": round(max(avg_r), 3),
        "total_return_pct_mean": round(float(np.mean(ret)), 2),
        "beaten": None if strategy_r is None else sum(strategy_r > r for r in avg_r),
    }


def compute_benchmarks(
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    btc: Mapping[Timeframe, Bars] | None,
    config: BacktestConfig,
    segments: Sequence[Segment],
    result: BacktestResult,
    strategy_metrics: Mapping[str, Any],
    tf: Timeframe,
    runs: int = 10,
) -> dict[str, Any]:
    """Benchmarks over ``segments`` (the periods behind the headline result)."""
    start = min(s.start_ms for s in segments)
    end = max(s.end_ms for s in segments)
    cost = config.fee + config.market_cost
    strategy_r = strategy_metrics.get("expectancy_r") if strategy_metrics.get("trades") else None
    rows = random_entries(
        signals, data, config, segments, result.trades, tf, max(0, min(runs, MAX_RANDOM_RUNS))
    )
    return {
        "start_ms": start,
        "end_ms": end,
        "strategy": {
            "trades": strategy_metrics.get("trades", 0),
            "expectancy_r": strategy_r,
            "total_return_pct": strategy_metrics.get("total_return_pct"),
            "max_drawdown_pct": strategy_metrics.get("max_drawdown_pct"),
        },
        "btc_hold": buy_and_hold({"BTCUSDT": btc}, start, end, cost) if btc is not None else None,
        "basket_hold": buy_and_hold(data, start, end, cost),
        "random": summarize_random(rows, strategy_r),
        "random_runs": rows,
    }
