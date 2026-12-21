"""Backtest metrics and warnings. Every figure is derived from simulated trades and the equity curve."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

import numpy as np

from valtrixo.backtest.engine import BacktestResult
from valtrixo.core.timeframes import DAY_MS

MIN_TRADES = 30


def _r(x: float, nd: int = 4) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), nd)


def daily_equity(result: BacktestResult) -> list[tuple[int, float]]:
    """Equity at the last bar of each UTC day: [(day start ms, equity)]."""
    if len(result.equity_time) == 0:
        return []
    days = result.equity_time // DAY_MS
    last = np.flatnonzero(np.append(days[1:] != days[:-1], True))
    return [(int(days[i] * DAY_MS), float(result.equity[i])) for i in last]


def max_drawdown(equity: np.ndarray) -> tuple[float, int]:
    """Largest peak-to-trough fall in percent, and its length in bars."""
    if len(equity) == 0:
        return 0.0, 0
    peak = np.maximum.accumulate(equity)
    dd = (equity - peak) / peak
    trough = int(np.argmin(dd))
    start = int(np.argmax(equity[: trough + 1])) if trough > 0 else 0
    return float(-dd[trough] * 100), trough - start


def compute_metrics(result: BacktestResult) -> dict[str, Any]:
    cfg = result.config
    trades = result.trades
    eq = result.equity
    start_eq = cfg.initial_equity
    end_eq = float(eq[-1]) if len(eq) else start_eq
    days = max((cfg.end_ms - cfg.start_ms) / DAY_MS, 1e-9)

    pnl = np.array([t.pnl for t in trades])
    pct = np.array([t.pnl_pct for t in trades])
    r = np.array([t.r_multiple for t in trades])
    gross_r = np.array([t.gross_r for t in trades])
    gross_pnl = np.array([t.gross_pnl for t in trades])
    gross_wins, gross_losses = float(gross_pnl[gross_pnl > 0].sum()), float(-gross_pnl[gross_pnl <= 0].sum())
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    gross_win, gross_loss = float(wins.sum()), float(-losses.sum())
    fees = sum(t.fees for t in trades)
    slip = sum(t.slippage_cost for t in trades)

    daily = daily_equity(result)
    dvals = np.array([start_eq] + [v for _, v in daily])
    rets = np.diff(dvals) / dvals[:-1] if len(dvals) > 1 else np.array([])
    sharpe = sortino = None
    if len(rets) > 1 and rets.std(ddof=1) > 0:
        sharpe = rets.mean() / rets.std(ddof=1) * math.sqrt(365)
        downside = rets[rets < 0]
        if len(downside) > 1 and downside.std(ddof=1) > 0:
            sortino = rets.mean() / downside.std(ddof=1) * math.sqrt(365)

    dd_pct, dd_bars = max_drawdown(eq)
    streak = worst = 0
    for x in pnl:
        streak = streak + 1 if x <= 0 else 0
        worst = max(worst, streak)

    total_return = (end_eq / start_eq - 1) * 100
    cagr = ((end_eq / start_eq) ** (365 / days) - 1) * 100 if days >= 30 and end_eq > 0 else None
    n = len(trades)
    tp_labels = sorted(
        {label for t in trades for label in t.targets_hit}
        | {f"tp{i + 1}" for i in range(len(cfg.exit_plan.take_profits))}
    )
    by_symbol: dict[str, dict[str, Any]] = {}
    for t in trades:
        s = by_symbol.setdefault(t.symbol, {"trades": 0, "wins": 0, "pnl": 0.0})
        s["trades"] += 1
        s["wins"] += t.pnl > 0
        s["pnl"] += t.pnl
    for s in by_symbol.values():
        s["win_rate_pct"] = _r(s["wins"] / s["trades"] * 100, 2)
        s["pnl"] = _r(s["pnl"], 2)

    metrics: dict[str, Any] = {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": _r(len(wins) / n * 100, 2) if n else None,
        "total_return_pct": _r(total_return, 2),
        "cagr_pct": _r(cagr, 2) if cagr is not None else None,
        "final_equity": _r(end_eq, 2),
        "net_profit": _r(end_eq - start_eq, 2),
        "max_drawdown_pct": _r(dd_pct, 2),
        "max_drawdown_days": _r(dd_bars * 15 / 1440, 1),
        "profit_factor": _r(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "expectancy": _r(float(pnl.mean()), 4) if n else None,
        "expectancy_pct": _r(float(pct.mean()), 3) if n else None,
        "expectancy_r": _r(float(r.mean()), 3) if n else None,
        "expectancy_r_gross": _r(float(gross_r.mean()), 3) if n else None,
        "profit_factor_gross": _r(gross_wins / gross_losses, 3) if gross_losses > 0 else None,
        "cost_per_trade_r": _r(float((gross_r - r).mean()), 3) if n else None,
        "net_profit_gross_approx": _r(float(gross_pnl.sum()), 2) if n else None,
        "avg_win_pct": _r(float(pct[pnl > 0].mean()), 3) if len(wins) else None,
        "avg_loss_pct": _r(float(pct[pnl <= 0].mean()), 3) if len(losses) else None,
        "best_trade_pct": _r(float(pct.max()), 3) if n else None,
        "worst_trade_pct": _r(float(pct.min()), 3) if n else None,
        "max_consecutive_losses": worst,
        "sharpe": _r(sharpe, 3) if sharpe is not None else None,
        "sortino": _r(sortino, 3) if sortino is not None else None,
        "avg_hold_hours": _r(float(np.mean([t.hold_hours for t in trades])), 2) if n else None,
        "max_hold_hours": _r(float(np.max([t.hold_hours for t in trades])), 2) if n else None,
        "time_in_market_pct": _r(float((result.exposure > 0).mean() * 100), 2)
        if len(result.exposure)
        else 0.0,
        "trades_per_week": _r(n / days * 7, 2),
        "total_fees": _r(fees, 2),
        "total_slippage": _r(slip, 2),
        "total_funding": _r(float(sum(t.funding for t in trades)), 2),
        "market": cfg.market,
        "costs_pct_of_gross_profit": _r((fees + slip) / gross_win * 100, 2) if gross_win > 0 else None,
        "target_hit_rate_pct": {
            label: _r(sum(label in t.targets_hit for t in trades) / n * 100, 2) if n else None
            for label in tp_labels
        },
        "exit_reasons": dict(Counter(t.exit_reason for t in trades)),
        "signals_found": result.signals_found,
        "skipped_signals": dict(sorted(result.skipped.items(), key=lambda kv: -kv[1])),
        "by_symbol": dict(sorted(by_symbol.items(), key=lambda kv: -(kv[1]["pnl"] or 0))),
        "period_days": _r(days, 1),
    }
    metrics["warnings"] = warnings_for(metrics)
    return metrics


def warnings_for(m: dict[str, Any]) -> list[str]:
    w: list[str] = []
    skipped: dict[str, int] = m.get("skipped_signals") or {}
    found = m.get("signals_found") or 0
    if m["trades"] == 0:
        if found == 0:
            w.append(
                "Strategi tidak menemukan sinyal entry di periode ini: syaratnya tidak pernah terpenuhi "
                "bersamaan di pair ini. Coba tambah pair, perpanjang periode, atau ganti strategi."
            )
        else:
            top, count = next(iter(skipped.items()), ("tidak diketahui", found))
            hint = " Naikkan saldo awal atau risiko per trade." if top.startswith("order di bawah") else ""
            w.append(
                f"Ditemukan {found} sinyal entry tapi tidak ada yang diambil. "
                f"Alasan paling sering: {top} ({count}x).{hint}"
            )
    elif m["trades"] < MIN_TRADES:
        w.append(f"Cuma {m['trades']} trade. Di bawah {MIN_TRADES} trade, hasilnya belum bisa dipercaya.")
    net_r, gross_r = m.get("expectancy_r"), m.get("expectancy_r_gross")
    if m["trades"] >= 10 and net_r is not None and gross_r is not None and net_r < 0:
        if gross_r > 0:
            w.append(
                f"Sebelum biaya rata-rata trade untung {gross_r:+.2f}R; fee, slippage dan spread membuatnya "
                f"jadi {net_r:+.2f}R. Biaya lebih kecil atau gerak per trade lebih besar bisa mengubah "
                "hasilnya."
            )
        else:
            w.append(
                f"Bahkan sebelum biaya rata-rata trade sudah rugi ({gross_r:+.2f}R): entry-nya sendiri tidak "
                "punya edge di periode ini."
            )
    small = sum(v for k, v in skipped.items() if k.startswith("order di bawah"))
    if m["trades"] > 0 and small:
        w.append(
            f"{small} sinyal dilewati karena nilai order-nya di bawah minimum Binance. "
            "Naikkan saldo awal atau risiko per trade."
        )
    if m["profit_factor"] is not None and m["profit_factor"] < 1:
        w.append("Profit factor di bawah 1 setelah biaya: setup ini rugi di tes.")
    if (m["max_drawdown_pct"] or 0) > 20:
        w.append(f"Drawdown terdalam {m['max_drawdown_pct']}%. Saat live, siap-siap lebih dalam.")
    if (m["costs_pct_of_gross_profit"] or 0) > 50:
        w.append("Fee dan slippage memakan lebih dari separuh profit kotor; edge kecil hilang saat live.")
    if (m["max_consecutive_losses"] or 0) >= 6:
        w.append(
            f"Di tes sempat kalah {m['max_consecutive_losses']} kali beruntun; siapkan risiko untuk yang "
            "lebih buruk."
        )
    return w


def equity_points(result: BacktestResult, max_points: int = 1500) -> list[list[float]]:
    """Downsampled equity curve [[time ms, equity], ...] for charts, always keeping the low points."""
    t, e = result.equity_time, result.equity
    if len(t) <= max_points:
        return [[int(a), round(float(b), 2)] for a, b in zip(t, e, strict=True)]
    step = math.ceil(len(t) / max_points)
    out: list[list[float]] = []
    for i in range(0, len(t), step):
        j = i + int(np.argmin(e[i : i + step]))
        out.append([int(t[j]), round(float(e[j]), 2)])
    if out[-1][0] != int(t[-1]):
        out.append([int(t[-1]), round(float(e[-1]), 2)])
    return out
