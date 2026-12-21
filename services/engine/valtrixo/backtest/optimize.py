"""Choosing stop and take-profit percentages without fooling ourselves.

* ``grid``: every combination of the given percentages on one period. Useful to see which areas work, but
  the best row is optimistic by construction.
* ``out_of_sample``: pick the best combination on the first part of the period, then report how it did on
  the untouched remainder.
* ``walk_forward``: repeat that on rolling windows (choose on the past, trade the next slice), so every
  reported trade was taken with settings chosen before it happened.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from valtrixo.backtest.benchmarks import Segment, compute_benchmarks
from valtrixo.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from valtrixo.backtest.metrics import compute_metrics
from valtrixo.backtest.patterns import pattern_report
from valtrixo.backtest.positions import Trade
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import ExitPlan, TakeProfit
from valtrixo.signals.strategies import SignalSet, Strategy

MAX_COMBINATIONS = 300
MIN_TRADES_TO_RANK = 10


@dataclass(frozen=True)
class GridSpec:
    """Exit plans to try. With ``stop_mode`` "pct" the stops and TP1 are percentages; with "atr" the stop is
    each of ``atr_mults`` x ATR and TP1 each of ``tp1_rs`` (R multiples); with "structure" the stop sits below
    the setup's low and TP1 is each of ``tp1_rs``. TP2 is TP1 x each of ``tp2_multiples``. A TP1 of None means
    no fixed target (the trailing stop decides). Trailing is each of ``trail_pcts`` (percent) and each of
    ``trail_atr_mults`` (multiples of ATR)."""

    stop_pcts: tuple[float, ...] = (0.03, 0.05, 0.08)
    tp1_pcts: tuple[float, ...] = (0.03, 0.05, 0.08)
    tp2_multiples: tuple[float, ...] = (2.0,)  # TP2 = TP1 x this
    trail_pcts: tuple[float | None, ...] = (None, 0.04)
    max_hold_hours: tuple[float, ...] = (48.0, 168.0)
    fractions: tuple[float, float] = (0.5, 0.3)  # sold at TP1, TP2; the rest trails (or exits on time)
    stop_mode: str = "pct"
    atr_mults: tuple[float, ...] = (1.5, 2.0, 3.0)
    tp1_rs: tuple[float | None, ...] = (1.0, 1.5, 2.0)
    trail_atr_mults: tuple[float, ...] = ()

    def plans(self) -> list[ExitPlan]:
        out: list[ExitPlan] = []
        if self.stop_mode == "pct":
            stops: list[tuple[float, float]] = [(sp, 2.0) for sp in self.stop_pcts]
            tp1s: tuple[float | None, ...] = self.tp1_pcts
        elif self.stop_mode == "atr":
            stops = [(0.05, m) for m in self.atr_mults]
            tp1s = self.tp1_rs
        elif self.stop_mode == "structure":
            stops = [(0.05, 2.0)]
            tp1s = self.tp1_rs
        else:
            raise ValueError("grid stop_mode must be pct, atr or structure")
        in_r = self.stop_mode != "pct"
        trails: list[tuple[float | None, float | None]] = [(t, None) for t in self.trail_pcts]
        trails += [(None, m) for m in self.trail_atr_mults if m is not None]
        trails = trails or [(None, None)]
        seen: set[str] = set()
        for (stop, mult_atr), tp1, mult, (trail, trail_atr), hold in itertools.product(
            stops, tp1s, self.tp2_multiples, trails, self.max_hold_hours
        ):
            tps = (
                (TakeProfit(tp1, self.fractions[0]), TakeProfit(round(tp1 * mult, 6), self.fractions[1]))
                if tp1 is not None
                else ()
            )
            plan = ExitPlan(
                stop,
                tps,
                trail_pct=trail,
                max_hold_hours=hold,
                stop_mode=self.stop_mode,  # type: ignore[arg-type]
                atr_mult=mult_atr,
                targets_in_r=in_r,
                trail_atr_mult=trail_atr,
                breakeven_after_tp1=bool(tps),
            )
            if plan.label() not in seen:  # without targets the TP2 multiple changes nothing
                seen.add(plan.label())
                out.append(plan)
        if len(out) > MAX_COMBINATIONS:
            raise ValueError(f"{len(out)} kombinasi; batasnya {MAX_COMBINATIONS}. Kurangi pilihannya.")
        return out

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> GridSpec:
        def floats(key: str, default: tuple[Any, ...]) -> tuple[Any, ...]:
            v = d.get(key)
            if v is None:
                return default
            return tuple(None if x in (None, "", "none") else float(x) for x in v)

        base = cls()
        fr = d.get("fractions")
        return cls(
            stop_pcts=floats("stop_pcts", base.stop_pcts),
            tp1_pcts=floats("tp1_pcts", base.tp1_pcts),
            tp2_multiples=floats("tp2_multiples", base.tp2_multiples),
            trail_pcts=floats("trail_pcts", base.trail_pcts),
            max_hold_hours=floats("max_hold_hours", base.max_hold_hours),
            fractions=(float(fr[0]), float(fr[1])) if fr else base.fractions,
            stop_mode=str(d.get("stop_mode") or "pct"),
            atr_mults=floats("atr_mults", base.atr_mults),
            tp1_rs=floats("tp1_rs", base.tp1_rs),
            trail_atr_mults=tuple(x for x in floats("trail_atr_mults", ()) if x is not None),
        )


def score(m: Mapping[str, Any]) -> float:
    """Ranking objective: average R per trade, only for samples big enough to mean something."""
    if m["trades"] < MIN_TRADES_TO_RANK or m["expectancy_r"] is None:
        return float("-inf")
    return float(m["expectancy_r"])


def summarize_plan(plan: ExitPlan) -> str:
    return plan.label()


def grid(
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    spec: GridSpec,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for plan in spec.plans():
        res = run_backtest(None, data, replace(config, exit_plan=plan), signals=signals)
        m = compute_metrics(res)
        rows.append({"plan": plan.to_dict(), "label": summarize_plan(plan), "score": score(m), "metrics": m})
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows


def _pick(rows: Sequence[dict[str, Any]], fallback: ExitPlan) -> tuple[ExitPlan, bool]:
    if rows and rows[0]["score"] != float("-inf"):
        return ExitPlan.from_dict(rows[0]["plan"]), True
    return fallback, False


def out_of_sample(
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    spec: GridSpec,
    in_sample_fraction: float = 0.7,
) -> dict[str, Any]:
    if not 0.3 <= in_sample_fraction <= 0.9:
        raise ValueError("in-sample share must be between 30% and 90%")
    split = config.start_ms + int((config.end_ms - config.start_ms) * in_sample_fraction)
    split -= split % Timeframe.M15.milliseconds
    is_rows = grid(signals, data, replace(config, end_ms=split), spec)
    plan, ranked = _pick(is_rows, config.exit_plan)
    oos = run_backtest(None, data, replace(config, start_ms=split, exit_plan=plan), signals=signals)
    oos_m = compute_metrics(oos)
    best_is = is_rows[0]["metrics"] if is_rows else None
    notes = []
    if not ranked:
        notes.append(
            "Tidak ada kombinasi dengan trade yang cukup di data pemilihan; exit plan yang diatur dipakai."
        )
    if (
        best_is
        and best_is["expectancy_r"] is not None
        and oos_m["expectancy_r"] is not None
        and oos_m["expectancy_r"] < best_is["expectancy_r"] / 2
    ):
        notes.append("Out-of-sample results are less than half as good as in-sample: likely overfitted.")
    return {
        "split_ms": split,
        "chosen_plan": plan.to_dict(),
        "chosen_label": summarize_plan(plan),
        "in_sample": {"best": best_is, "top": [{k: r[k] for k in ("label", "score")} for r in is_rows[:10]]},
        "out_of_sample": oos_m,
        "result": oos,
        "notes": notes,
    }


def walk_forward(
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    spec: GridSpec,
    folds: int = 4,
    train_folds: int = 2,
) -> dict[str, Any]:
    """Split the period into ``folds + train_folds`` slices; for each test slice choose on the previous
    ``train_folds`` slices. Test slices are chained so equity carries over."""
    if folds < 2 or train_folds < 1:
        raise ValueError("walk-forward needs at least 2 test folds and 1 training fold")
    total = folds + train_folds
    span = (config.end_ms - config.start_ms) // total
    span -= span % Timeframe.M15.milliseconds
    if span < 7 * 86_400_000:
        raise ValueError("each walk-forward slice must cover at least a week; use a longer period")
    equity = config.initial_equity
    fold_rows: list[dict[str, Any]] = []
    trades: list[Trade] = []
    last: BacktestResult | None = None
    times: list[Any] = []
    values: list[Any] = []
    exposure: list[Any] = []
    skipped: dict[str, int] = {}
    found = 0
    for f in range(folds):
        test_start = config.start_ms + (f + train_folds) * span
        test_end = config.end_ms if f == folds - 1 else test_start + span
        train = replace(
            config, start_ms=test_start - train_folds * span, end_ms=test_start, initial_equity=equity
        )
        rows = grid(signals, data, train, spec)
        plan, ranked = _pick(rows, config.exit_plan)
        res = run_backtest(
            None,
            data,
            replace(config, start_ms=test_start, end_ms=test_end, exit_plan=plan, initial_equity=equity),
            signals=signals,
        )
        m = compute_metrics(res)
        fold_rows.append(
            {
                "fold": f + 1,
                "train_start_ms": train.start_ms,
                "test_start_ms": test_start,
                "test_end_ms": test_end,
                "chosen_label": summarize_plan(plan),
                "chosen_plan": plan.to_dict(),
                "ranked": ranked,
                "train_expectancy_r": rows[0]["metrics"]["expectancy_r"] if rows else None,
                "test": {
                    k: m[k]
                    for k in (
                        "trades",
                        "win_rate_pct",
                        "total_return_pct",
                        "expectancy_r",
                        "profit_factor",
                        "max_drawdown_pct",
                    )
                },
            }
        )
        trades += res.trades
        times.append(res.equity_time)
        values.append(res.equity)
        exposure.append(res.exposure)
        found += res.signals_found
        for k, v in res.skipped.items():
            skipped[k] = skipped.get(k, 0) + v
        equity = float(res.equity[-1]) if len(res.equity) else equity
        last = res
    assert last is not None
    combined = BacktestResult(
        config=replace(config, start_ms=config.start_ms + train_folds * span),
        trades=trades,
        equity_time=np.concatenate(times),
        equity=np.concatenate(values),
        exposure=np.concatenate(exposure),
        skipped=skipped,
        symbols=last.symbols,
        signals_found=found,
    )
    return {"folds": fold_rows, "combined": compute_metrics(combined), "result": combined}


def run_mode(
    mode: str,
    strategy: Strategy,
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    *,
    btc: Mapping[Timeframe, Bars] | None = None,
    spec: GridSpec | None = None,
    options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one of: historical, grid, out_of_sample, walk_forward, pattern_report. Returns a JSON-ready
    summary plus the BacktestResult whose trades and equity curve should be stored (under ``result``).

    With ``options["holdout_days"]`` the last days of the period are kept out of every choice; the chosen exit
    plan is then run once on them and reported under ``holdout``."""
    opts = options or {}
    if mode == "pattern_report":
        report = pattern_report(
            data,
            btc,
            config.start_ms,
            config.end_ms,
            barrier=float(opts.get("barrier_pct", 2.0)) / 100,
            horizon_hours=float(opts.get("horizon_hours", 48)),
            round_trip_cost=2 * (config.fee + config.market_cost),
        )
        empty = BacktestResult(
            config, [], np.array([], np.int64), np.array([]), np.array([], np.int32), {}, sorted(data)
        )
        return {
            "metrics": {"trades": 0, "patterns_found": report["patterns_found"]},
            "pattern_report": report,
            "result": empty,
        }
    signals = {sym: strategy.evaluate(frames, btc) for sym, frames in data.items()}
    spec = spec or GridSpec()
    holdout_days = int(opts.get("holdout_days", 0) or 0)
    final_end = config.end_ms
    if holdout_days and mode != "historical":
        cut = config.end_ms - holdout_days * DAY_MS
        cut -= cut % Timeframe.M15.milliseconds
        if cut - config.start_ms < 60 * DAY_MS:
            raise ValueError(
                "dengan 6 bulan disisihkan, minimal harus tersisa 60 hari untuk memilih; "
                "pakai periode lebih panjang"
            )
        config = replace(config, end_ms=cut)
    out = _run_selection(mode, signals, data, config, spec, opts)
    headline: tuple[list[Segment], BacktestResult, Mapping[str, Any]] | None = None
    if mode in ("historical", "grid"):
        plan = ExitPlan.from_dict(out["chosen_plan"]) if out.get("chosen_plan") else config.exit_plan
        headline = ([Segment(config.start_ms, config.end_ms, plan)], out["result"], out["metrics"])
    elif mode == "out_of_sample":
        segs = [Segment(int(out["split_ms"]), config.end_ms, ExitPlan.from_dict(out["chosen_plan"]))]
        headline = (segs, out["result"], out["metrics"])
    elif mode == "walk_forward":
        segs = [
            Segment(int(f["test_start_ms"]), int(f["test_end_ms"]), ExitPlan.from_dict(f["chosen_plan"]))
            for f in out["folds"]
        ]
        headline = (segs, out["result"], out["metrics"])
    if holdout_days and mode != "historical":
        plan = ExitPlan.from_dict(out["chosen_plan"]) if out.get("chosen_plan") else config.exit_plan
        hold = run_backtest(
            None,
            data,
            replace(config, start_ms=config.end_ms, end_ms=final_end, exit_plan=plan),
            signals=signals,
        )
        hm = compute_metrics(hold)
        out["holdout"] = {
            "start_ms": config.end_ms,
            "end_ms": final_end,
            "plan_label": plan.label(),
            "metrics": _brief(hm)
            | {"expectancy_r_gross": hm["expectancy_r_gross"], "warnings": hm["warnings"]},
        }
        out.setdefault("notes", []).append(
            f"{holdout_days} hari terakhir tidak dipakai untuk memilih apa pun dan dites sekali di akhir "
            "(lihat Holdout). Percayai hasil itu lebih dari yang lain."
        )
        headline = ([Segment(config.end_ms, final_end, plan)], hold, hm)
    if headline is not None and opts.get("benchmarks", True):
        segs, res, metrics = headline
        out["benchmarks"] = compute_benchmarks(
            signals,
            data,
            btc,
            config,
            segs,
            res,
            metrics,
            strategy.spec.entry_timeframe,
            runs=int(opts.get("random_runs", 10)),
        )
    return out


def _run_selection(
    mode: str,
    signals: Mapping[str, SignalSet],
    data: Mapping[str, Mapping[Timeframe, Bars]],
    config: BacktestConfig,
    spec: GridSpec,
    opts: Mapping[str, Any],
) -> dict[str, Any]:
    if mode == "historical":
        res = run_backtest(None, data, config, signals=signals)
        return {"metrics": compute_metrics(res), "result": res}
    if mode == "grid":
        rows = grid(signals, data, config, spec)
        best_plan, _ = _pick(rows, config.exit_plan)
        res = run_backtest(None, data, replace(config, exit_plan=best_plan), signals=signals)
        return {
            "metrics": compute_metrics(res),
            "grid": [
                {k: r[k] for k in ("label", "plan", "score")} | {"metrics": _brief(r["metrics"])}
                for r in rows
            ],
            "chosen_plan": best_plan.to_dict(),
            "chosen_label": summarize_plan(best_plan),
            "notes": [
                "Kombinasi terbaik dipilih dari data yang sama dengan pengukurannya, jadi terlalu optimis. "
                "Cek dulu dengan out-of-sample atau walk-forward sebelum dipercaya."
            ],
            "result": res,
        }
    if mode == "out_of_sample":
        out = out_of_sample(signals, data, config, spec, float(opts.get("in_sample_fraction", 0.7)))
        return {"metrics": out["out_of_sample"], **{k: v for k, v in out.items() if k != "out_of_sample"}}
    if mode == "walk_forward":
        out = walk_forward(
            signals, data, config, spec, int(opts.get("folds", 4)), int(opts.get("train_folds", 2))
        )
        last = out["folds"][-1]
        return {
            "metrics": out["combined"],
            "folds": out["folds"],
            "result": out["result"],
            "chosen_plan": last["chosen_plan"],
            "chosen_label": last["chosen_label"],
        }
    raise ValueError(
        f"unknown mode {mode!r}; use historical, grid, out_of_sample, walk_forward or pattern_report"
    )


def _brief(m: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "trades",
        "expectancy_r_gross",
        "win_rate_pct",
        "total_return_pct",
        "expectancy_r",
        "profit_factor",
        "max_drawdown_pct",
        "avg_hold_hours",
        "target_hit_rate_pct",
    )
    return {k: m[k] for k in keys}
