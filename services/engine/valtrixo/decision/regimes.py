"""Weekly, after the evaluation: which strategy earned in which kind of market, and the test of the short mode
for a weak BTC (docs/REGIMES.md).

    python -m valtrixo.decision.regimes                # everything
    python -m valtrixo.decision.regimes --market spot
    python -m valtrixo.decision.regimes --dry-run      # print the results, store nothing

A run of its own, off until REGIME_TESTS_ENABLED is true. It reads the history that the weekly evaluation has
downloaded and changes nothing of that evaluation: its records and reports, and so the modes on PAPER, stay as
they are. What it writes:

- ``strategy_permits``: six cells per strategy (``decision.permits``), for the short-term strategies of the
  engine, the detectors that are only recorded and the modes that may run on PAPER, over the last three years;
- the same cells for July 2020 to November 2023, once: those days do not change. Their history is kept apart
  and removed when the cells are stored;
- the report of the modes marked ``apart`` in ``setup_records``, next to those of the other modes and judged
  by the same conditions. A mode that fails is not used. One that passes does not start by itself either:
  PAPER takes only the modes named in ``paper_service.PAPER_GROUPS``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import sys
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import DAY_MS, Timeframe, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db.session import create_engine, session_factory
from valtrixo.decision import evaluate as ev
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import PAPER_MODES
from valtrixo.forecast.history import BTC, History, HistoryError, in_spans
from valtrixo.forecast.train import (
    DAILY_WARMUP_DAYS,
    FUNDING_WARMUP_DAYS,
    HOURLY_WARMUP_DAYS,
    MARKETS,
    Status,
    lock_history,
    release_memory,
)
from valtrixo.opportunity import regime
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import any_strategy

log = logging.getLogger("valtrixo.decision.regimes")
DRAWS = 3  # random moments per real trade
RECENT, OLDER = "recent", "older"
NAMES = {"futures_weak_short": "Futures SHORT saat BTC lemah"}  # of the modes that are not on PAPER


@dataclass(slots=True)
class Tested:
    """The trades of one strategy or mode in one period, and random ones like them."""

    key: str
    side: str
    trades: list[pm.Result] = field(default_factory=list)
    random: list[pm.Result] = field(default_factory=list)


def looked_at(market: str) -> list[str]:
    """The strategies of the engine, and the detectors."""
    return [*dr.sources(market), *dr.detectors(market)]


def measured(market: str) -> dict[str, str]:
    """What gets cells in a market: strategies by key, modes as ``mode:key``, with their side."""
    names = {k: any_strategy(k).spec.side for k in looked_at(market)}
    apart = [m.key for m in mo.MODES if m.apart and m.of is None]
    modes = {m.key: m for m in mo.MODES}
    for k in (*PAPER_MODES, *apart):
        if modes[k].market == market:
            names[mo.row_key(modes[k])] = mo.SIDE_WORD[modes[k].side]
    return names


def strictness() -> float:
    return pm.strictness(sum(len(measured(m)) for m in MARKETS))


async def days_of(history: History, market: str, start: int, end: int) -> tuple[pm.Days, Bars]:
    """The regimes of every day from ``start`` to ``end``, from as many days before as the live ones use."""
    btc = await history.bars(market, BTC, Timeframe.D1, start - (regime.WINDOW + 1) * DAY_MS, end, False)
    found = await asyncio.to_thread(regime.days_since, btc, start - 2 * DAY_MS)
    if not found:
        raise HistoryError(f"candle harian BTC {market} belum cukup untuk menghitung kondisi pasar")
    return pm.Days(found), btc


def random_like(
    symbol: str,
    h1: Bars,
    trades: Sequence[rec.SetupTrade],
    kept: dict[str, tuple[np.ndarray, np.ndarray | None]],
    spans: list[tuple[int, int]],
    costs: Any,
    funding: Any,
) -> dict[str, list[pm.Result]]:
    """For each trade of a strategy on this coin ``DRAWS`` trades at random moments at which the coin counted,
    with the same stop and exits. The same candles always give the same draws."""
    if not trades:
        return {}
    b = rec.quarter_hours(h1)
    counted = in_spans(b.open_time + rec.M15, spans)
    cost = 2 * (costs.fee + costs.market_cost)
    out: dict[str, list[pm.Result]] = {}
    for key in dict.fromkeys(t.key for t in trades):
        atr, structure = kept[key]
        side = any_strategy(key).spec.sign
        at = np.flatnonzero(counted & np.isfinite(atr))
        if not len(at):
            continue
        rng = np.random.default_rng(zlib.crc32(f"{symbol}{key}".encode()))
        for i in rng.choice(at, DRAWS * sum(t.key == key for t in trades)).tolist():
            level = float(structure[i]) if structure is not None else float("nan")
            got = rec.simulate(b, i, key, side, float(atr[i]), level, costs, funding)
            if got is not None:
                signal = int(b.open_time[i]) + rec.M15
                out.setdefault(key, []).append(pm.Result(signal, got.r, got.r - cost / got.stop_distance))
    return out


async def strategies(
    history: History, market: str, start: int, end: int, a: ev.Assumptions
) -> dict[str, Tested]:
    """The engine's short-term strategies, simulated as the weekly evaluation does it: every setup of the
    coins that counted, one trade at a time per coin."""
    daily_from = start - DAILY_WARMUP_DAYS * DAY_MS
    hourly_from = start - HOURLY_WARMUP_DAYS * DAY_MS
    found = await history.collect(market, start, end, daily_from)
    if len(found.spans) < ev.MIN_COINS:
        raise HistoryError(f"hanya {len(found.spans)} koin {market} yang punya histori cukup")
    costs = ev._costs(market, a)
    cost = 2 * (costs.fee + costs.market_cost)
    btc_h1 = await history.bars(market, BTC, Timeframe.H1, hourly_from, end, False)
    btc_d1 = await history.bars(market, BTC, Timeframe.D1, daily_from, end, False)
    btc = await asyncio.to_thread(rec.frames_from, btc_h1, btc_d1)
    dead = set(found.delisted)
    out = {k: Tested(k, any_strategy(k).spec.side) for k in looked_at(market)}
    new = dr.detectors(market)

    async def load(symbol: str) -> None:
        gone, spans = symbol in dead, found.spans[symbol]
        h1 = await history.bars(market, symbol, Timeframe.H1, hourly_from, end, gone)
        d1 = await history.bars(market, symbol, Timeframe.D1, daily_from, end, gone)
        funding = None
        if market == "futures":
            funding = await history.funding(symbol, start - FUNDING_WARMUP_DAYS * DAY_MS, end, gone)

        def work() -> tuple[list[rec.SetupTrade], dict[str, list[pm.Result]]]:
            kept: dict[str, tuple[np.ndarray, np.ndarray | None]] = {}
            got = rec.setup_trades(symbol, market, h1, d1, btc, spans, costs, funding, kept, new)
            alone = rec.one_at_a_time(got)
            return alone, random_like(symbol, h1, alone, kept, spans, costs, funding)

        trades, random = await asyncio.to_thread(work)
        for t in trades:
            out[t.key].trades.append(pm.Result(t.signal_ms, t.r, t.r - cost / t.stop_distance))
        for key, rows in random.items():
            out[key].random += rows

    symbols = sorted(found.spans)
    failed = await history.each("strategi per kondisi pasar", symbols, load, 2)
    if len(failed) > 0.1 * len(symbols):
        raise HistoryError(f"{len(failed)} dari {len(symbols)} koin gagal diunduh")
    return out


async def modes(
    history: History, market: str, start: int, end: int, a: ev.Assumptions, terms: Sequence[str]
) -> tuple[dict[str, Tested], list[dict[str, Any]]]:
    """The modes that may run on PAPER and those tested apart, by the code of their own test. Also returns the
    reports of the ones tested apart."""
    names = measured(market)
    costs = ev._costs(market, a)
    cost = 2 * (costs.fee + costs.market_cost)
    out: dict[str, Tested] = {}

    def seen(m: mo.Mode, trades: list[mo.ModeTrade], random: list[mo.ModeTrade]) -> None:
        key = mo.row_key(m)
        if key in names:
            made = pm.from_modes(trades, cost), pm.from_modes(random, cost)
            out[key] = Tested(key, names[key], *made)

    apart = {m.key for m in mo.MODES if m.apart}
    only = {*PAPER_MODES, *apart}
    reports: list[dict[str, Any]] = []
    for term in terms:
        found = await ev.evaluate_modes(history, market, term, end, (end - start) // DAY_MS, a, only, seen)
        reports += [r for r in found if r["mode"] in apart]
    return out, reports


async def trend(history: History, end: int, a: ev.Assumptions) -> Tested:
    """The BTC and ETH mode since its contracts have their averages."""
    m = next(m for m in mo.MODES if m.term == "trend" and m.of is None)
    costs = ev._costs("futures", a)
    rows: list[mo.ModeTrade] = []
    for symbol in tr.COINS:
        d1 = await history.bars(
            "futures", symbol, Timeframe.D1, tr.START - tr.WARMUP_DAYS * DAY_MS, end, False
        )
        funding = await history.funding(symbol, tr.START, end, False)
        rows += await asyncio.to_thread(tr.trades, symbol, d1, m.trend, costs, funding)
    return Tested(
        mo.row_key(m), mo.SIDE_WORD[m.side], pm.from_modes(rows, 2 * (costs.fee + costs.market_cost))
    )


Cells = dict[str, list[pm.Cell]]  # of every strategy, in the order of ``permits.CELLS``


def _cells(tested: dict[str, Tested], days: pm.Days, start: int, end: int) -> Cells:
    return {k: pm.cells(t.trades, t.random, days, start, end) for k, t in tested.items()}


async def period(
    history: History, market: str, start: int, end: int, a: ev.Assumptions, name: str
) -> tuple[Cells, list[dict[str, Any]]]:
    """Every cell of a market over [start, end), and the reports of the modes that are tested apart."""
    days, _btc = await days_of(history, market, start, end)
    tested = await strategies(history, market, start, end, a)
    release_memory()
    more, reports = await modes(history, market, start, end, a, ("days",))
    release_memory()
    tested |= more
    # the modes that read daily candles only go back further than either period
    if market == "spot":
        since = mo.WEEKS_START
        weeks, _none = await modes(history, market, since, end, a, ("weeks",))
        tested |= weeks
    else:
        t = await trend(history, end, a)
        tested[t.key] = t
    release_memory()
    history.progress(f"menilai kondisi pasar ({name})")
    return await asyncio.to_thread(_cells, tested, days, start, end), reports


def rows_of(
    market: str, name: str, found: Cells, older: Cells | None, span: tuple[int, int]
) -> list[dict[str, Any]]:
    sides, z = measured(market), strictness()
    before = older or {}
    return [
        ev._clean(
            pm.row(market, key, sides[key], name, c, before[key][i] if key in before else None, z, span)
        )
        for key, cells in found.items()
        for i, c in enumerate(cells)
    ]


def stored_cells(rows: Sequence[Any]) -> Cells:
    """Cells of the older years as they were stored. Only what a verdict needs of them comes back."""
    out: Cells = {}
    order = {c: i for i, c in enumerate(pm.CELLS)}
    for r in sorted(rows, key=lambda r: (r.strategy_key, order[(r.kind, r.regime)])):
        stats = rec.Stats(r.trades, r.weeks, r.mean_r, r.low_r, r.win_rate, r.profit_factor)
        dear = r.details.get("double_cost_r")
        out.setdefault(r.strategy_key, []).append(
            pm.Cell(r.kind, r.regime, stats, 0, dear, (None, None), r.random_r, 0, 0)
        )
    return {k: v for k, v in out.items() if len(v) == len(pm.CELLS)}


# --------------------------------------------------------------------------------------------- the whole run
async def stored(
    sessions: async_sessionmaker[AsyncSession] | None, market: str
) -> tuple[Cells, dict[str, dict[str, Any]]]:
    """What of the older years has been measured before."""
    if sessions is None:
        return {}, {}
    async with sessions() as session:
        cells = stored_cells(await drepo.newest_permits(session, pm.VERSION, OLDER, market))
        records = await drepo.newest_records(session, market, mo.MODES_VERSION)
    apart = [m for m in mo.MODES if m.apart and m.market == market]
    reports = {m.key: records[mo.older_key(m)].details for m in apart if mo.older_key(m) in records}
    return cells, reports


async def older(
    history: History, sessions: async_sessionmaker[AsyncSession] | None, market: str, a: ev.Assumptions
) -> tuple[Cells, dict[str, dict[str, Any]]]:
    """The cells, and the reports of the modes tested apart, of the older years. Measured once, and again when
    something new is looked at: neither the days nor the conditions change."""
    span = (mo.OLDER_FROM, mo.OLDER_TO)
    apart = [m for m in mo.MODES if m.apart and m.market == market]
    cells, reports = await stored(sessions, market)
    if set(measured(market)) <= set(cells) and len(reports) == len(apart):
        return cells, reports
    found, told = await period(history, market, *span, a, OLDER)
    if sessions is not None:
        async with sessions() as session, session.begin():
            await drepo.add_permits(session, rows_of(market, OLDER, found, None, span))
            await drepo.add_records(session, ev.mode_rows(told, mo.older_key))
    return found, {r["mode"]: r for r in told}


async def run(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession] | None,
    *,
    assumptions: ev.Assumptions,
    markets: Sequence[str] = MARKETS,
    end: int | None = None,
    history: History | None = None,
    older_history: History | None = None,
    status: Status | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every cell of the last three years as a row, and the reports of the modes tested apart."""
    end = end if end is not None else now_ms() // DAY_MS * DAY_MS
    start = end - settings.forecast_train_days * DAY_MS
    status = status or Status(settings.data_dir, write=False)
    own = history is None
    history = history or History(settings)
    folder = Path(settings.data_dir) / "forecast" / "older-regimes"
    before = older_history or (History(settings, folder=folder) if own else None)
    markets = [m for m in markets if m != "futures" or settings.futures_enabled]
    complete = sessions is not None and own
    out: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    try:
        for market in markets:
            was: Cells | None = None
            told_before: dict[str, dict[str, Any]] = {}
            if before is not None:
                before.progress = lambda text, m=market: status.stage(f"{m} 2020-2023: {text}")  # type: ignore[misc]
                try:
                    was, told_before = await older(before, sessions, market, assumptions)
                except HistoryError as exc:  # what was never measured cannot be more than a candidate
                    complete = False
                    was, told_before = await stored(sessions, market)
                    log.warning("regimes.older_failed", extra=ctx(market=market, error=str(exc)))
                release_memory()
            history.progress = lambda text, m=market: status.stage(f"{m}: {text}")  # type: ignore[misc]
            found, told = await period(history, market, start, end, assumptions, RECENT)
            told = [mo.with_older(r, told_before.get(r["mode"])) for r in told]
            rows = rows_of(market, RECENT, found, was, (start, end))
            if sessions is not None:
                async with sessions() as session, session.begin():
                    await drepo.add_permits(session, rows)
                    await drepo.add_records(session, ev.mode_rows(told))
            out += rows
            reports += told
            print("\n".join([*map(describe, rows), *map(ev.describe_mode, told)]), flush=True)
            release_memory()
    finally:
        if own:
            await history.aclose()
            if before is not None:
                await before.aclose()
    if complete and set(markets) == {m for m in MARKETS if m != "futures" or settings.futures_enabled}:
        shutil.rmtree(folder, ignore_errors=True)  # its cells are stored and its days never change
    return out, reports


def describe(r: dict[str, Any]) -> str:
    def n(x: float | None) -> str:
        return "-" if x is None else f"{x:+.3f}R"

    d = r["details"]
    missed = [k for k, met in r["checks"].items() if not met]
    return (
        f"{r['market']:<7} {r['strategy_key']:<26} {r['regime']:<8} {r['verdict']:<9} "
        f"{r['trades']:>5} trade, "
        f"rata-rata {n(r['mean_r'])} (bawah {n(r['low_r'])}), acak {n(r['random_r'])}, "
        f"biaya dobel {n(d['double_cost_r'])}, 2020-2023 {n((d['older'] or {}).get('mean_r'))}"
        + (f", belum: {', '.join(missed)}" if missed else "")
    )


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    db = create_engine(settings)
    status = Status(settings.data_dir, write=not args.dry_run, name="regimes")
    try:
        sessions = session_factory(db)
        async with sessions() as session:
            assumptions = await ev.assumptions_from(session, settings)
        await run(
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
        log.exception("regimes.failed", extra=ctx(market=args.market))
        return 1
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    p = argparse.ArgumentParser(prog="python -m valtrixo.decision.regimes")
    p.add_argument("--market", choices=("all", *MARKETS), default="all")
    p.add_argument("--dry-run", action="store_true", help="print the results and store nothing")
    args = p.parse_args(argv)
    if not settings.regime_tests_enabled and not args.dry_run:
        print("REGIME_TESTS_ENABLED belum true di .env, jadi tidak ada yang dihitung.")
        return 0
    lock = lock_history(settings.data_dir)
    if lock is None:
        print("Training atau perhitungan lain masih berjalan.")
        return 0
    with lock:
        return asyncio.run(_run(settings, args))


if __name__ == "__main__":
    sys.exit(main())
