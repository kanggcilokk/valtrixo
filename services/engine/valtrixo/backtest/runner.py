"""Glue between the archive, strategies and the backtester, shared by the CLI and the worker."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from valtrixo.backtest.archive import BinanceArchive, LoadReport, fingerprint
from valtrixo.backtest.engine import BacktestConfig
from valtrixo.backtest.optimize import GridSpec, run_mode
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.exits import PRESETS, ExitPlan
from valtrixo.signals.strategies import ENTRY_TF, REQUIRED_TFS, get_strategy

log = logging.getLogger("valtrixo.backtest")

WARMUP_DAYS = 70  # the daily EMA50 needs 50 closed days before the first decision
REGIME_SYMBOL = "BTCUSDT"
FUTURES_TAKER_FEE_PCT = 0.05
FUTURES_MAKER_FEE_PCT = 0.02
MODES = ("historical", "grid", "out_of_sample", "walk_forward", "pattern_report")


@dataclass
class BacktestRequest:
    strategy: str
    symbols: list[str]
    start: date
    end: date  # inclusive
    mode: str = "historical"
    exit_plan: dict[str, Any] | None = None
    preset: str | None = "standard"
    risk: dict[str, Any] = field(default_factory=dict)  # BacktestConfig overrides
    grid: dict[str, Any] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)
    market: str = "spot"  # "spot" or "futures" (USDT-M perpetuals: futures data, fees and funding)

    def validate(self) -> None:
        strategy = get_strategy(self.strategy)
        if self.market not in ("spot", "futures"):
            raise ValueError("market harus spot atau futures")
        if strategy.spec.side == "short" and self.market != "futures":
            raise ValueError(f"{strategy.spec.name} adalah strategi short; tes di market futures")
        if self.market not in strategy.spec.markets:
            raise ValueError(f"{strategy.spec.name} hanya untuk market {strategy.spec.markets[0]}")
        if self.mode not in MODES:
            raise ValueError(f"metode harus salah satu dari {', '.join(MODES)}")
        if not self.symbols:
            raise ValueError("pilih minimal satu pair")
        if len(self.symbols) > 60:
            raise ValueError("maksimal 60 pair per backtest")
        if any(not s.isalnum() or not s.endswith("USDT") or s != s.upper() for s in self.symbols):
            raise ValueError("pair harus pair USDT Binance, misalnya BTCUSDT")
        if self.end < self.start:
            raise ValueError("tanggal akhir tidak boleh sebelum tanggal mulai")
        if (self.end - self.start).days > 3 * 366:
            raise ValueError("backtest maksimal tiga tahun")
        if self.exit_plan is None and self.preset not in (*PRESETS, "default"):
            raise ValueError(
                f"preset tidak dikenal; pakai salah satu dari {', '.join(PRESETS)}, default atau "
                "exit plan custom"
            )
        self.plan()
        self.config()

    def grid_spec(self) -> GridSpec:
        """Exit plans to try: the request's grid, else the strategy's default grid, else the standard one."""
        return GridSpec.from_dict(self.grid or get_strategy(self.strategy).spec.default_grid or {})

    def plan(self) -> ExitPlan:
        if self.exit_plan:
            return ExitPlan.from_dict(self.exit_plan)
        if self.preset == "default":
            return PRESETS[get_strategy(self.strategy).spec.default_preset]
        return PRESETS[self.preset or "standard"]

    def config(self) -> BacktestConfig:
        start_ms = int(
            datetime(self.start.year, self.start.month, self.start.day, tzinfo=UTC).timestamp() * 1000
        )
        end_ms = (
            int(datetime(self.end.year, self.end.month, self.end.day, tzinfo=UTC).timestamp() * 1000) + DAY_MS
        )
        allowed = {
            "initial_equity",
            "risk_per_trade_pct",
            "max_open_positions",
            "max_exposure_pct",
            "daily_loss_limit_pct",
            "fee_rate_pct",
            "slippage_bps",
            "spread_bps",
            "trade_through_bps",
            "cooldown_bars",
            "min_notional",
            "maker_fee_pct",
            "max_leverage",
            "maintenance_margin_pct",
        }
        unknown = set(self.risk) - allowed
        if unknown:
            raise ValueError(f"setelan tidak dikenal: {', '.join(sorted(unknown))}")
        kwargs: dict[str, Any] = {
            k: (int(v) if k in ("max_open_positions", "cooldown_bars", "max_leverage") else float(v))
            for k, v in self.risk.items()
        }
        if self.market == "futures":
            # Binance USDT-M regular-user fees: taker 0.05% (market orders, stops), maker 0.02% (targets)
            kwargs.setdefault("fee_rate_pct", FUTURES_TAKER_FEE_PCT)
            kwargs.setdefault("maker_fee_pct", FUTURES_MAKER_FEE_PCT)
        return BacktestConfig(
            start_ms=start_ms, end_ms=end_ms, exit_plan=self.plan(), market=self.market, **kwargs
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "symbols": self.symbols,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "mode": self.mode,
            "exit_plan": self.exit_plan,
            "preset": self.preset,
            "risk": self.risk,
            "grid": self.grid,
            "options": self.options,
            "market": self.market,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> BacktestRequest:
        return cls(
            strategy=str(d["strategy"]),
            symbols=[str(s).upper() for s in d["symbols"]],
            start=date.fromisoformat(str(d["start"])),
            end=date.fromisoformat(str(d["end"])),
            mode=str(d.get("mode", "historical")),
            exit_plan=d.get("exit_plan"),
            preset=d.get("preset", "standard"),
            risk=dict(d.get("risk") or {}),
            grid=dict(d.get("grid") or {}),
            options=dict(d.get("options") or {}),
            market=str(d.get("market", "spot")),
        )


def build_frames(m15: Bars) -> dict[Timeframe, Bars]:
    return {tf: (m15 if tf is ENTRY_TF else aggregate(m15, tf)) for tf in REQUIRED_TFS}


def data_quality(reports: list[LoadReport]) -> dict[str, Any]:
    return {
        r.symbol: {
            "files": r.files_used,
            "missing_files": len(r.files_missing),
            "rows_rejected": r.rows_rejected,
            "missing_bars": r.missing_bars,
            "gaps": len(r.gaps),
        }
        for r in reports
    }


def execute(
    req: BacktestRequest,
    archive: BinanceArchive,
    *,
    today: date | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Load data, run the requested mode and return a JSON-ready summary plus the result (key ``result``)."""
    req.validate()
    say = progress or (lambda _m: None)
    load_from = req.start - timedelta(days=max(WARMUP_DAYS, get_strategy(req.strategy).spec.warmup_days))
    reports: list[LoadReport] = []
    data: dict[str, dict[Timeframe, Bars]] = {}
    futures = req.market == "futures"
    funding: dict[str, tuple[Any, Any]] = {}
    for sym in dict.fromkeys([*req.symbols, REGIME_SYMBOL]):
        say(f"Memuat {sym} {'futures ' if futures else ''}15m dari {load_from} sampai {req.end}")
        bars, report = archive.load(sym, ENTRY_TF, load_from, req.end, today=today, market=req.market)
        reports.append(report)
        if len(bars) == 0:
            continue
        data[sym] = build_frames(bars)
        if futures and sym in req.symbols:
            times, rates, freport = archive.load_funding(sym, req.start, req.end, today=today)
            reports.append(freport)
            funding[sym] = (times, rates)
    btc = data.get(REGIME_SYMBOL)
    traded = {s: f for s, f in data.items() if s in req.symbols}
    notes: list[str] = []
    if btc is None:
        notes.append("Tidak ada data BTCUSDT, jadi filter pasar BTC tidak aktif di tes ini.")
    no_data = [s for s in req.symbols if s not in traded]
    if no_data:
        notes.append(f"Tidak ada data arsip untuk {', '.join(no_data)} di periode ini; pair itu dilewati.")
    if not traded:
        raise ValueError("tidak ada pair yang punya data di periode ini")
    gaps = sum(r.missing_bars for r in reports if r.symbol in traded)
    if gaps:
        notes.append(f"{gaps} candle 15m hilang di data; entry di dekat data bolong dilewati.")
    if futures:
        missing_funding = sorted({m for r in reports if r.interval == "fundingRate" for m in r.files_missing})
        notes.append(
            "Futures: harga perpetual USDT-M, taker fee untuk market order dan stop, maker fee untuk target, "
            "funding dibayar atau diterima di setiap settlement."
        )
        if missing_funding:
            notes.append(
                f"{len(missing_funding)} file funding bulanan belum terbit (biasanya bulan berjalan); "
                "funding untuk hari-hari itu tidak dihitung."
            )
    say(f"Menjalankan {req.mode} di {len(traded)} pair")
    config = req.config()
    if futures:
        config = replace(config, funding_events=funding)
    out = run_mode(
        req.mode,
        get_strategy(req.strategy),
        traded,
        config,
        btc=btc,
        spec=req.grid_spec(),
        options=req.options,
    )
    out["notes"] = notes + list(out.get("notes", []))
    out["data_quality"] = data_quality(reports)
    out["data_fingerprint"] = fingerprint(reports)
    out["symbols_tested"] = sorted(traded)
    return out
