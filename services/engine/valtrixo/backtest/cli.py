"""Command line for historical data and backtests.

    python -m valtrixo.backtest download --symbols BTCUSDT,ETHUSDT --start 2024-01-01 --end 2025-06-30
    python -m valtrixo.backtest run --strategy pullback --preset standard --symbols ETHUSDT,SOLUSDT \\
        --start 2024-06-01 --end 2025-06-30 [--mode walk_forward] [--json result.json]

Results are printed and optionally written as JSON. Nothing here touches an exchange account.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from typing import Any

from valtrixo.backtest.archive import BinanceArchive
from valtrixo.backtest.runner import MODES, WARMUP_DAYS, BacktestRequest, execute
from valtrixo.core.config import get_settings
from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.exits import PRESETS
from valtrixo.signals.strategies import STRATEGIES

# enough history before the start for every strategy (long-term ones need the 200-day average)
DOWNLOAD_WARMUP_DAYS = max(WARMUP_DAYS, *(s.spec.warmup_days for s in STRATEGIES.values()))


def _symbols(s: str) -> list[str]:
    return [x.strip().upper() for x in s.split(",") if x.strip()]


def _print_metrics(m: dict[str, Any]) -> None:
    rows = [
        ("Trades", m["trades"]),
        ("Win rate %", m["win_rate_pct"]),
        ("Total return %", m["total_return_pct"]),
        ("Max drawdown %", m["max_drawdown_pct"]),
        ("Profit factor", m["profit_factor"]),
        ("Expectancy (R)", m["expectancy_r"]),
        ("Expectancy % per trade", m["expectancy_pct"]),
        ("Average hold (h)", m["avg_hold_hours"]),
        ("Target hit rate %", m["target_hit_rate_pct"]),
        ("Exit reasons", m["exit_reasons"]),
        ("Fees", m["total_fees"]),
        ("Slippage", m["total_slippage"]),
    ]
    for k, v in rows:
        print(f"  {k:<24} {v}")
    for w in m.get("warnings", []):
        print(f"  ! {w}")


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    p = argparse.ArgumentParser(prog="python -m valtrixo.backtest")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("download", help="download and verify 15m history into the data directory")
    d.add_argument("--symbols", required=True, type=_symbols)
    d.add_argument("--start", required=True, type=date.fromisoformat)
    d.add_argument("--end", required=True, type=date.fromisoformat)

    r = sub.add_parser("run", help="run a backtest")
    r.add_argument("--strategy", required=True, choices=sorted(STRATEGIES))
    r.add_argument("--symbols", required=True, type=_symbols)
    r.add_argument("--start", required=True, type=date.fromisoformat)
    r.add_argument("--end", required=True, type=date.fromisoformat)
    r.add_argument("--mode", default="historical", choices=MODES)
    r.add_argument("--preset", default="standard", choices=sorted(PRESETS))
    r.add_argument("--equity", type=float, default=1000.0)
    r.add_argument("--risk", type=float, default=1.0, help="risk per trade in percent")
    r.add_argument("--max-positions", type=int, default=3)
    r.add_argument("--offline", action="store_true", help="use cached files only")
    r.add_argument("--json", help="write the full result to this file")

    args = p.parse_args(argv)
    offline = bool(getattr(args, "offline", False))
    with BinanceArchive(settings.binance_archive_base_url, settings.data_dir, offline=offline) as archive:
        if args.cmd == "download":
            for sym in args.symbols:
                bars, rep = archive.load(
                    sym, Timeframe.M15, args.start - timedelta(days=DOWNLOAD_WARMUP_DAYS), args.end
                )
                print(
                    f"{sym}: {len(bars)} bars, {rep.files_used} files, {len(rep.files_missing)} missing, "
                    f"{rep.missing_bars} missing bars, {rep.rows_rejected} rejected rows"
                )
            return 0
        req = BacktestRequest(
            strategy=args.strategy,
            symbols=args.symbols,
            start=args.start,
            end=args.end,
            mode=args.mode,
            preset=args.preset,
            risk={
                "initial_equity": args.equity,
                "risk_per_trade_pct": args.risk,
                "max_open_positions": args.max_positions,
            },
        )
        out = execute(req, archive, progress=lambda m: print(m, file=sys.stderr))
    result = out.pop("result")
    print(f"\n{args.strategy} / {args.mode} / {', '.join(out['symbols_tested'])}")
    if "chosen_label" in out:
        print(f"  Chosen exit plan: {out['chosen_label']}")
    _print_metrics(out["metrics"])
    for n in out.get("notes", []):
        print(f"  - {n}")
    if args.json:
        out["trades"] = [t.to_dict() for t in result.trades]
        with open(args.json, "w") as fh:
            json.dump(out, fh, indent=2, default=str)
        print(f"\nWrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
