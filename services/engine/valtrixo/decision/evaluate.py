"""Weekly: measure every strategy's record and test the decision engine on history, for both markets.

    python -m valtrixo.decision.evaluate                 # both markets
    python -m valtrixo.decision.evaluate --market spot
    python -m valtrixo.decision.evaluate --dry-run       # print the results, store nothing

Runs after the forecast training in the same low-priority service and reads the same cached history: three
years of the most liquid pairs of every month, delisted ones included. Does nothing unless
DECISION_ENGINE_ENABLED is on; ``--dry-run`` works without it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import DAY_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.session import create_engine, session_factory
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.forecast.history import BTC, Collected, History, HistoryError
from valtrixo.forecast.train import (
    DAILY_WARMUP_DAYS,
    FUNDING_WARMUP_DAYS,
    HOURLY_WARMUP_DAYS,
    MARKETS,
    Status,
    lock_history,
    release_memory,
)
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import STRATEGIES

log = logging.getLogger("valtrixo.decision.evaluate")
MIN_COINS = 10
ENGINE = "engine"


@dataclass(frozen=True, slots=True)
class Assumptions:
    """From the owner's risk settings, so the test matches what the live engine does."""

    spot_fee_pct: float
    futures_fee_pct: float
    futures_maker_fee_pct: float
    slippage_bps: float
    risk_pct: float
    max_open: int
    min_reward_risk: float
    min_score: float


@dataclass(frozen=True, slots=True)
class Evaluation:
    market: str
    start: int
    end: int
    records: dict[str, rec.Stats]
    report: dict[str, Any]


def _clean(value: Any) -> Any:
    """JSON has no NaN or infinity."""
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    return [_clean(v) for v in value] if isinstance(value, list | tuple) else value


async def evaluate_market(history: History, market: str, end: int, days: int, a: Assumptions) -> Evaluation:
    start = end - days * DAY_MS
    daily_from, hourly_from = start - DAILY_WARMUP_DAYS * DAY_MS, start - HOURLY_WARMUP_DAYS * DAY_MS
    found: Collected = await history.collect(market, start, end, daily_from)
    if len(found.spans) < MIN_COINS:
        raise HistoryError(f"hanya {len(found.spans)} koin {market} yang punya histori cukup")
    costs = (
        rec.costs_for(market, a.futures_fee_pct, a.futures_maker_fee_pct, a.slippage_bps)
        if market == "futures"
        else rec.costs_for(market, a.spot_fee_pct, None, a.slippage_bps)
    )
    btc_h1 = await history.bars(market, BTC, Timeframe.H1, hourly_from, end, False)
    btc_d1 = await history.bars(market, BTC, Timeframe.D1, daily_from, end, False)
    btc = await asyncio.to_thread(rec.frames_from, btc_h1, btc_d1)
    dead = set(found.delisted)
    trades: dict[str, list[rec.SetupTrade]] = {}
    daily: dict[str, Bars] = {}

    async def load(symbol: str) -> None:
        gone = symbol in dead
        h1 = await history.bars(market, symbol, Timeframe.H1, hourly_from, end, gone)
        daily[symbol] = await history.bars(market, symbol, Timeframe.D1, daily_from, end, gone)
        funding = None
        if market == "futures":
            funding = await history.funding(symbol, start - FUNDING_WARMUP_DAYS * DAY_MS, end, gone)
        trades[symbol] = await asyncio.to_thread(
            rec.setup_trades, symbol, market, h1, daily[symbol], btc, found.spans[symbol], costs, funding
        )

    symbols = sorted(found.spans)
    failed = await history.each("setup strategi", symbols, load, 2)
    if len(failed) > 0.1 * len(symbols):
        raise HistoryError(f"{len(failed)} dari {len(symbols)} koin gagal diunduh")
    history.progress("rekam jejak dan uji engine")
    everything = [t for s in sorted(trades) for t in trades.pop(s)]
    keys = dr.sources(market)

    def work() -> tuple[dict[str, rec.Stats], dict[str, Any]]:
        records = rec.records_at(rec.one_at_a_time(everything), end, keys)
        test_from = max(end - rec.TEST_DAYS * DAY_MS, start + 180 * DAY_MS)
        report = rec.walk_forward(
            everything,
            test_from,
            end,
            keys=keys,
            min_score=a.min_score,
            min_reward_risk=a.min_reward_risk,
            risk_pct=a.risk_pct,
            max_open=a.max_open,
        )
        inside = btc_d1.close[(btc_d1.open_time >= test_from) & (btc_d1.close_time < end)]
        report["hold_btc"] = rec.hold(inside)
        report["hold_basket"] = rec.basket(daily, found.spans, test_from, end)
        return records, report

    records, report = await asyncio.to_thread(work)
    report |= {
        "coins": len(found.spans),
        "delisted_coins": len(found.delisted),
        "delisted_known": found.delisted_known,
        "setups": len(everything),
        "max_open": a.max_open,
        "risk_pct": a.risk_pct,
        "min_score": a.min_score,
        "min_reward_risk": a.min_reward_risk,
    }
    return Evaluation(market, start, end, records, _clean(report))


def rows_of(e: Evaluation) -> list[dict[str, Any]]:
    base = {
        "market": e.market,
        "engine_version": dr.ENGINE_VERSION,
        "data_from": ms_to_datetime(max(e.start, e.end - rec.LOOKBACK_DAYS * DAY_MS)),
        "data_to": ms_to_datetime(e.end),
    }
    out = [
        base
        | _clean(s.to_dict())
        | {"strategy_key": k, "side": STRATEGIES[k].spec.side, "tier": s.tier, "details": {}}
        for k, s in e.records.items()
    ]
    whole = {k: v for k, v in e.report["engine"].items() if k in rec.Stats(0, 0).to_dict()}
    out.append(
        base
        | whole
        | {
            "strategy_key": ENGINE,
            "side": "both" if e.market == "futures" else "long",
            "tier": "report",
            "data_from": ms_to_datetime(int(e.report["from"])),
            "details": e.report,
        }
    )
    return out


def describe(e: Evaluation) -> str:
    def r(x: float | None) -> str:
        return "-" if x is None else f"{x:+.3f}R"

    def line(name: str, tail: str, trades: int, mean: float | None, low: float | None) -> str:
        return f"{e.market:<7} {name:<22} {trades} trade, rata-rata {r(mean)} (batas bawah {r(low)}), {tail}"

    lines = [line(k, s.tier, s.trades, s.mean_r, s.low_r) for k, s in e.records.items()]
    t = e.report["engine"]
    result = f"hasil {t['return_pct']:+.1f}%, penurunan terdalam {t['max_drawdown_pct']:.1f}%"
    lines.append(line(ENGINE, result, t["trades"], t["mean_r"], t["low_r"]))
    return "\n".join(lines)


async def evaluate(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession] | None,
    *,
    assumptions: Assumptions,
    markets: Sequence[str] = MARKETS,
    end: int | None = None,
    history: History | None = None,
    status: Status | None = None,
) -> list[Evaluation]:
    end = end if end is not None else now_ms() // DAY_MS * DAY_MS
    status = status or Status(settings.data_dir, write=False)
    own = history is None
    history = history or History(settings)
    out: list[Evaluation] = []
    try:
        for market in markets:
            if market == "futures" and not settings.futures_enabled:
                continue
            history.progress = lambda text, m=market: status.stage(f"{m}: {text}")  # type: ignore[misc]
            e = await evaluate_market(history, market, end, settings.forecast_train_days, assumptions)
            if sessions is not None:
                async with sessions() as session, session.begin():
                    await drepo.add_records(session, rows_of(e))
            out.append(e)
            print(describe(e), flush=True)
            release_memory()
    finally:
        if own:
            await history.aclose()
    return out


async def assumptions_from(session: AsyncSession, settings: Settings) -> Assumptions:
    risk = await trepo.active_risk_settings(session)
    return Assumptions(
        spot_fee_pct=float(risk.fee_rate_pct),
        futures_fee_pct=float(risk.futures_fee_rate_pct),
        futures_maker_fee_pct=float(risk.futures_maker_fee_pct),
        slippage_bps=float(risk.slippage_bps),
        risk_pct=float(risk.risk_per_trade_pct),
        max_open=risk.max_open_positions,
        min_reward_risk=float(risk.min_risk_reward),
        min_score=settings.decision_min_score,
    )


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    db = create_engine(settings)
    status = Status(settings.data_dir, write=not args.dry_run, name="evaluation")
    try:
        sessions = session_factory(db)
        async with sessions() as session:
            assumptions = await assumptions_from(session, settings)
        await evaluate(
            settings,
            None if args.dry_run else sessions,
            assumptions=assumptions,
            markets=MARKETS if args.market == "all" else (args.market,),
            status=status,
        )
        status.finish(None)
        return 0
    except Exception as exc:
        status.finish(str(exc) if isinstance(exc, HistoryError) else f"{type(exc).__name__}: {exc}")
        log.exception("evaluate.failed", extra=ctx(market=args.market))
        return 1
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    p = argparse.ArgumentParser(prog="python -m valtrixo.decision.evaluate")
    p.add_argument("--market", choices=("all", *MARKETS), default="all")
    p.add_argument("--dry-run", action="store_true", help="print the results and store nothing")
    args = p.parse_args(argv)
    if not settings.decision_engine_enabled and not args.dry_run:
        print("DECISION_ENGINE_ENABLED belum true di .env, jadi tidak ada yang dihitung.")
        return 0
    lock = lock_history(settings.data_dir)
    if lock is None:
        print("Training atau perhitungan lain masih berjalan.")
        return 0
    with lock:
        return asyncio.run(_run(settings, args))


if __name__ == "__main__":
    sys.exit(main())
