"""Candle pattern report: do bullish 1H patterns move price up more often than an ordinary hour does?

For every pattern (and, as the baseline, for every hour) the entry is the next 15m open after the 1H candle
closes. Within the horizon, whichever comes first, +barrier or -barrier, decides the outcome; if one 15m bar
touches both, the loss is assumed first. Results are reported after the round-trip trading cost. A pattern
with an edge reaches the upper barrier first clearly more often than the baseline does.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals import candles
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import context_features

BASELINE = "every hour (baseline)"


def barrier_outcome(
    m15: Bars, start: int, up: float, down: float, horizon: int
) -> tuple[str, float, float | None]:
    """(outcome, result before costs, 24h move) for an entry at ``m15.open[start]``."""
    entry = float(m15.open[start])
    end = start + horizon
    hi, lo = m15.high[start:end], m15.low[start:end]
    up_hits = np.flatnonzero(hi >= entry * (1 + up))
    dn_hits = np.flatnonzero(lo <= entry * (1 - down))
    u = int(up_hits[0]) if len(up_hits) else horizon
    d = int(dn_hits[0]) if len(dn_hits) else horizon
    day = start + 96 - 1
    move_24h = float(m15.close[day]) / entry - 1 if day < len(m15) else None
    if d < horizon and d <= u:
        return "down", -down, move_24h
    if u < horizon:
        return "up", up, move_24h
    if end > len(m15):
        return "incomplete", 0.0, move_24h
    return "timeout", float(m15.close[end - 1]) / entry - 1, move_24h


def pattern_report(
    data: Mapping[str, Mapping[Timeframe, Bars]],
    btc: Mapping[Timeframe, Bars] | None,
    start_ms: int,
    end_ms: int,
    *,
    barrier: float = 0.02,
    horizon_hours: float = 48,
    round_trip_cost: float = 0.0032,
) -> dict[str, Any]:
    horizon = int(horizon_hours * 4)
    groups: dict[tuple[str, str], dict[str, Any]] = {}

    def add(name: str, context: str, outcome: str, result: float, move: float | None) -> None:
        g = groups.setdefault(
            (name, context), {"n": 0, "up": 0, "down": 0, "timeout": 0, "net": [], "moves": []}
        )
        g["n"] += 1
        g[outcome] += 1
        g["net"].append(result - round_trip_cost)
        if move is not None:
            g["moves"].append(move)

    for frames in data.values():
        h1, m15 = frames[Timeframe.H1], frames[Timeframe.M15]
        code, _ = candles.detect(h1)
        f = context_features(frames, btc, Timeframe.H1)
        with np.errstate(invalid="ignore"):
            uptrend = (f["d1_close"] > f["d1_ema50"]) & (f["h4_ema20"] > f["h4_ema50"])
        nxt = h1.close_time + 1
        entry_idx = np.searchsorted(m15.open_time, nxt)
        in_window = (h1.close_time >= start_ms) & (h1.close_time < end_ms)
        for j in np.flatnonzero(in_window):
            s = int(entry_idx[j])
            if s >= len(m15) or int(m15.open_time[s]) != int(nxt[j]):
                continue
            outcome, result, move = barrier_outcome(m15, s, barrier, barrier, horizon)
            if outcome == "incomplete":
                continue
            names = [BASELINE]
            if code[j] > 0:
                names.append(candles.PATTERN_NAMES[int(code[j])])
            for name in names:
                add(name, "all", outcome, result, move)
                if uptrend[j]:
                    add(name, "uptrend", outcome, result, move)

    def pct(a: int, n: int) -> float | None:
        return round(a / n * 100, 2) if n else None

    rows = []
    base_up = {ctx: pct(g["up"], g["n"]) for (name, ctx), g in groups.items() if name == BASELINE}
    for (name, ctx), g in sorted(groups.items(), key=lambda kv: (kv[0][0] != BASELINE, kv[0][0], kv[0][1])):
        up_rate = pct(g["up"], g["n"])
        base = base_up.get(ctx)
        rows.append(
            {
                "pattern": name,
                "context": ctx,
                "count": g["n"],
                "up_first_pct": up_rate,
                "down_first_pct": pct(g["down"], g["n"]),
                "timeout_pct": pct(g["timeout"], g["n"]),
                "avg_result_after_costs_pct": round(float(np.mean(g["net"])) * 100, 3) if g["net"] else None,
                "avg_24h_move_pct": round(float(np.mean(g["moves"])) * 100, 3) if g["moves"] else None,
                "edge_vs_baseline_pp": round(up_rate - base, 2)
                if up_rate is not None and base is not None
                else None,
            }
        )
    patterns = sum(r["count"] for r in rows if r["pattern"] != BASELINE and r["context"] == "all")
    return {
        "barrier_pct": barrier * 100,
        "horizon_hours": horizon_hours,
        "round_trip_cost_pct": round(round_trip_cost * 100, 3),
        "patterns_found": patterns,
        "rows": rows,
        "how_to_read": (
            f"Entry at the next 15m open after the 1H pattern closes; +{barrier * 100:g}% or "
            f"-{barrier * 100:g}% within {horizon_hours:g} hours decides the outcome (loss first if both "
            "in one bar). A pattern only carries information if it reaches the upper barrier first clearly "
            "more often than the baseline, over hundreds of cases, and its average result after costs is "
            "above zero."
        ),
    }
