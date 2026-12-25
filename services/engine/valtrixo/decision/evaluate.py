"""Weekly: measure every strategy's record, test the decision engine on history, and test the two trading
modes (``modes.py``), for both markets.

    python -m valtrixo.decision.evaluate                 # everything
    python -m valtrixo.decision.evaluate --market spot
    python -m valtrixo.decision.evaluate --only modes    # or: engine, holdings
    python -m valtrixo.decision.evaluate --dry-run       # print the results, store nothing

Runs after the forecast training in the same low-priority service and reads the same cached history: three
years of the most liquid pairs of every month, delisted ones included. The weeks mode needs only daily candles
and goes back to 2019; the first run downloads them. The short-term modes are also tested once on July 2020 to
November 2023; that history is kept apart and removed when its results are stored. The rule for coins held for
the long term (``longterm.py``) is tested on the same daily candles since 2019. Does nothing unless
DECISION_ENGINE_ENABLED is on; ``--dry-run`` works without it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import shutil
import sys
from collections.abc import Awaitable, Callable, Container, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import DAY_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.session import create_engine, session_factory
from valtrixo.decision import longterm as lt
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.forecast.history import BTC, Collected, History, HistoryError, in_spans, largest
from valtrixo.forecast.train import (
    DAILY_WARMUP_DAYS,
    FUNDING_WARMUP_DAYS,
    HOURLY_WARMUP_DAYS,
    MARKETS,
    Status,
    lock_history,
    release_memory,
)
from valtrixo.market.onchain import CoinMetrics, OnchainError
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
    spot_value: float  # all open positions together, as a multiple of the capital
    futures_value: float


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
    costs = _costs(market, a)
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
            max_value=a.futures_value if market == "futures" else a.spot_value,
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
        "max_value": a.futures_value if market == "futures" else a.spot_value,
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


# ----------------------------------------------------------------------------------------- the two modes
def _costs(market: str, a: Assumptions) -> ExecutionRules:
    if market == "futures":
        return rec.costs_for(market, a.futures_fee_pct, a.futures_maker_fee_pct, a.slippage_bps)
    return rec.costs_for(market, a.spot_fee_pct, None, a.slippage_bps)


async def evaluate_modes(
    history: History,
    market: str,
    term: str,
    end: int,
    days: int,
    a: Assumptions,
    only: Container[str] | None = None,
    seen: Callable[[mo.Mode, list[mo.ModeTrade], list[mo.ModeTrade]], None] | None = None,
) -> list[dict[str, Any]]:
    """Test the modes of one market and term, with their comparisons, on the same coins. ``only`` names the
    modes to test; None: all but those that ``decision.regimes`` tests apart. ``seen`` gets the trades of
    every mode and the random ones they are compared with."""
    modes = [
        m
        for m in mo.MODES
        if (m.market, m.term) == (market, term) and (not m.apart if only is None else m.key in only)
    ]
    if not modes:
        return []
    weeks = term == "weeks"
    start = mo.WEEKS_START if weeks else end - days * DAY_MS
    daily_from, hourly_from = start - DAILY_WARMUP_DAYS * DAY_MS, start - HOURLY_WARMUP_DAYS * DAY_MS
    found: Collected = await history.collect(market, start, end, daily_from)
    if len(found.spans) < MIN_COINS:
        raise HistoryError(f"hanya {len(found.spans)} koin {market} yang punya histori cukup")
    costs = _costs(market, a)
    btc_d1 = await history.bars(market, BTC, Timeframe.D1, daily_from, end, False)
    healthy = mo.Market.of(btc_d1)
    btc: dict[Timeframe, Bars] = {}
    if not weeks:
        btc_h1 = await history.bars(market, BTC, Timeframe.H1, hourly_from, end, False)
        btc = await asyncio.to_thread(rec.frames_from, btc_h1, btc_d1)
    dead = set(found.delisted)
    daily: dict[str, Bars] = {}
    trades: dict[str, dict[str, list[mo.ModeTrade]]] = {m.key: {} for m in modes}
    pools: dict[str, dict[str, list[list[mo.ModeTrade]]]] = {m.key: {} for m in modes if m.full}
    spans_of = {n: found.spans if n is None else largest(found.places, n) for n in {m.coins for m in modes}}

    async def load(symbol: str) -> None:
        gone, spans = symbol in dead, found.spans[symbol]
        d1 = daily[symbol] = await history.bars(market, symbol, Timeframe.D1, daily_from, end, gone)
        if weeks:
            for m in modes:
                trades[m.key][symbol] = mo.weeks_trades(
                    symbol, d1, healthy, spans, costs, market_filter=m.market_filter, late_days=m.late_days
                )
            return
        h1 = await history.bars(market, symbol, Timeframe.H1, hourly_from, end, gone)
        funding = None
        if market == "futures":
            funding = await history.funding(symbol, start - FUNDING_WARMUP_DAYS * DAY_MS, end, gone)

        def work(side: int, keys: tuple[str, ...], regime: int) -> None:
            coin = mo.DaysCoin(symbol, side, keys, h1, d1, btc, healthy, costs, funding, regime)
            got = coin.setups(spans)
            for m in modes:
                own = spans_of[m.coins].get(symbol, [])
                if (m.side, m.strategies, m.regime) != (side, keys, regime) or not own:
                    continue
                at = in_spans(np.array([t.signal_ms for t, _ok in got], dtype=np.int64), own)
                kept = [
                    t
                    for (t, ok), inside in zip(got, at, strict=True)
                    if inside and (ok or not m.market_filter) and m.orders != "only"
                ]
                if m.orders:
                    placed = coin.orders(keys[0], own)
                    kept += [t for t, ok in placed if ok or not m.market_filter]
                trades[m.key][symbol] = kept
                if m.key in pools:
                    taken = [t for t in mo.one_per_coin(kept) if t.filled and start <= t.signal_ms < end]
                    pools[m.key][symbol] = coin.random(taken, own, m.market_filter)

        for side, keys, regime in sorted({(m.side, m.strategies, m.regime) for m in modes}):
            await asyncio.to_thread(work, side, keys, regime)

    symbols = sorted(found.spans)
    failed = await history.each("uji mode", symbols, load, 2)
    if len(failed) > 0.1 * len(symbols):
        raise HistoryError(f"{len(failed)} dari {len(symbols)} koin gagal diunduh")
    history.progress("menilai hasil")

    def judge_all() -> list[dict[str, Any]]:
        baskets = {n: rec.basket(daily, spans, start, end) for n, spans in spans_of.items()}
        out = []
        for m in modes:
            rows = [t for s in sorted(trades[m.key]) for t in trades[m.key].pop(s)]
            pool = [d for s in sorted(pools[m.key]) for d in pools[m.key].pop(s)] if m.key in pools else None
            coins = {
                "coins": len(spans_of[m.coins]),
                "delisted_coins": len(dead & set(spans_of[m.coins])),
                "delisted_known": found.delisted_known,
            }
            if seen is not None:
                own = [t for t in mo.one_per_coin(rows) if t.filled and start <= t.signal_ms < end]
                seen(m, own, [t for drawn in pool or () for t in drawn])
            told = mo.report(m, rows, start, end, btc_d1, costs, baskets[m.coins], pool)
            out.append(_clean(told | coins))
        return out

    return await asyncio.to_thread(judge_all)


async def evaluate_trend(history: History, end: int, a: Assumptions) -> list[dict[str, Any]]:
    """The mode that is long or short BTC and ETH, with its comparisons, on Binance Futures' own daily candles
    and funding since both contracts have a 100-day average."""
    modes = [m for m in mo.MODES if m.term == "trend"]
    daily_from = tr.START - tr.WARMUP_DAYS * DAY_MS
    daily = {s: await history.bars("futures", s, Timeframe.D1, daily_from, end, False) for s in tr.COINS}
    funding = {s: await history.funding(s, tr.START, end, False) for s in tr.COINS}
    newest = [int(b.open_time[-1]) + DAY_MS if len(b) else 0 for b in daily.values()]
    if min(newest) < end:
        raise HistoryError("candle harian futures BTC atau ETH belum lengkap")
    costs = _costs("futures", a)
    basket = rec.basket(daily, {s: [(tr.START, end)] for s in tr.COINS}, tr.START, end)

    def work() -> list[dict[str, Any]]:
        out = []
        for m in modes:
            rows = [t for s, b in daily.items() for t in tr.trades(s, b, m.trend, costs, funding[s])]
            luck = None
            if m.of is None:
                luck = tr.random_totals(daily, m.trend, costs, funding, end, m.risk)
            told = mo.report(m, rows, tr.START, end, daily[BTC], costs, basket, luck=luck)
            out.append(_clean(told | {"coins": len(tr.COINS), "delisted_coins": 0, "delisted_known": True}))
        return out

    return await asyncio.to_thread(work)


async def older_years(
    history: History, sessions: async_sessionmaker[AsyncSession] | None, market: str, a: Assumptions
) -> dict[str, dict[str, Any]]:
    """The short-term modes on the years before the weekly test, by mode. Measured once each: neither the days
    nor the rules change, and ``MODES`` gets new keys when a rule does."""
    modes = [m for m in mo.MODES if (m.market, m.term) == (market, "days") and not m.apart]
    known: dict[str, dict[str, Any]] = {}
    if sessions is not None:
        async with sessions() as session:
            stored = await drepo.newest_records(session, market, mo.MODES_VERSION)
        for m in modes:
            details = stored[mo.older_key(m)].details if mo.older_key(m) in stored else {}
            if (details.get("from"), details.get("to")) == (mo.OLDER_FROM, mo.OLDER_TO):
                known[m.key] = details
    new = {m.key for m in modes} - set(known)
    if not new:
        return known
    days = (mo.OLDER_TO - mo.OLDER_FROM) // DAY_MS
    found = await evaluate_modes(history, market, "days", mo.OLDER_TO, days, a, new)
    if sessions is not None:
        async with sessions() as session, session.begin():
            await drepo.add_records(session, mode_rows(found, mo.older_key))
    return known | {r["mode"]: r for r in found}


async def btc_mvrv(settings: Settings) -> dict[int, float]:
    """BTC's MVRV on every day since 2018, by the start of the day in ms."""
    client = CoinMetrics(settings.coinmetrics_base_url)
    try:
        start = ms_to_datetime(mo.WEEKS_START - DAILY_WARMUP_DAYS * DAY_MS)
        days = await client.days(["BTC"], start, {"mvrv": "CapMVRVCur"})
    finally:
        await client.aclose()
    return {int(d.day.timestamp() * 1000): d.mvrv for d in days if d.mvrv is not None}


async def evaluate_holdings(
    history: History, end: int, a: Assumptions, mvrv: dict[int, float]
) -> dict[str, Any]:
    """The long-term rule against holding and against the general advice, and how often prices ended inside
    the ranges the page shows."""
    start = mo.WEEKS_START
    daily_from = start - DAILY_WARMUP_DAYS * DAY_MS
    found = await history.collect("spot", start, end, daily_from)
    if len(found.spans) < MIN_COINS:
        raise HistoryError(f"hanya {len(found.spans)} koin spot yang punya histori cukup")
    btc = await history.bars("spot", BTC, Timeframe.D1, daily_from, end, False)
    dead = set(found.delisted)
    daily: dict[str, Bars] = {}

    async def load(symbol: str) -> None:
        daily[symbol] = await history.bars("spot", symbol, Timeframe.D1, daily_from, end, symbol in dead)

    symbols = sorted(found.spans)
    failed = await history.each("uji simpanan", symbols, load, 2)
    if len(failed) > 0.1 * len(symbols):
        raise HistoryError(f"{len(failed)} dari {len(symbols)} koin gagal diunduh")
    history.progress("menilai hasil")
    top = {n: largest(found.places, n) for n in (lt.TEST_COINS, lt.RANGE_COINS)}
    cost = (a.spot_fee_pct + a.slippage_bps / 100) / 100
    told = await asyncio.to_thread(lt.history_test, daily, top, btc, mvrv, start, end, cost)
    coins = {
        "coins": len(top[lt.TEST_COINS]),
        "delisted_coins": len(dead & set(top[lt.TEST_COINS])),
        "delisted_known": found.delisted_known,
    }
    out: dict[str, Any] = _clean(told | coins)
    return out


def holding_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "strategy_key": lt.KEY,
        "market": "spot",
        "side": "long",
        "engine_version": lt.VERSION,
        "tier": "report",
        "trades": r["buys"],
        "weeks": (r["to"] - r["from"]) // (7 * DAY_MS),
        "win_rate": r["ways"]["long"]["won"] if r["ways"] else None,
        "data_from": ms_to_datetime(int(r["from"])),
        "data_to": ms_to_datetime(int(r["to"])),
        "details": r,
    }


def describe_holding(r: dict[str, Any]) -> str:
    ways = ", ".join(
        f"{name} {w['average_pct']:+.0f}% (tengah {w['middle_pct']:+.0f}%, sepersepuluh terburuk "
        f"{w['worst_tenth_pct']:+.0f}%)"
        for name, w in r["ways"].items()
    )
    failed = [c["code"] for c in r["checks"] if not c["passed"]]
    ranges = ", ".join(f"{x['days']}h {x['inside']:.0%}" for x in r["ranges"] if x["inside"] is not None)
    return f"{lt.KEY:<26} {r['verdict']:<7} {r['buys']} pembelian: {ways}; di dalam rentang: {ranges}" + (
        f"; tidak lolos: {', '.join(failed)}" if failed else ""
    )


def mode_rows(
    reports: Sequence[dict[str, Any]], key: Callable[[mo.Mode], str] = mo.row_key
) -> list[dict[str, Any]]:
    by_key = {m.key: m for m in mo.MODES}
    return [
        {
            "strategy_key": key(by_key[r["mode"]]),
            "market": by_key[r["mode"]].market,
            "side": r["side"],
            "engine_version": mo.MODES_VERSION,
            "tier": "report",
            "trades": r["trades"],
            "weeks": (r["to"] - r["from"]) // (7 * DAY_MS),
            "win_rate": r["win_rate"],
            "profit_factor": r["profit_factor"],
            "data_from": ms_to_datetime(int(r["from"])),
            "data_to": ms_to_datetime(int(r["to"])),
            "details": r,
        }
        for r in reports
    ]


def describe_mode(r: dict[str, Any]) -> str:
    a, btc = r["account"], r["hold_btc"]
    failed = [c["code"] for c in r["checks"] if not c["passed"]]
    older = r.get("older")
    before = ""
    if older:
        before = f", 2020-2023 {older['account']['return_pct']:+.1f}% dengan {older['trades']} trade"
        if older["together_beaten"] is not None:
            before += f", dua masa digabung mengalahkan {older['together_beaten']:.1%} masuk acak"
    return (
        f"{r['mode']:<26} {r['verdict']:<7} {a['return_pct']:+.1f}% ({a['yearly_pct']:+.1f}% per tahun), "
        f"penurunan terdalam {a['max_drawdown_pct']:.1f}%, "
        f"biaya dobel {r['double_cost']['return_pct']:+.1f}%, "
        f"BTC {btc.get('return_pct', 0):+.1f}%, {r['trades']} trade"
        + (f", mengalahkan {r['random']['beaten']:.0%} masuk acak" if r["random"] else "")
        + before
        + (f", tidak lolos: {', '.join(failed)}" if failed else "")
    )


async def evaluate(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession] | None,
    *,
    assumptions: Assumptions,
    markets: Sequence[str] = MARKETS,
    end: int | None = None,
    history: History | None = None,
    status: Status | None = None,
    only: str = "all",
    older_history: History | None = None,
    mvrv: Callable[[], Awaitable[dict[int, float]]] | None = None,
) -> tuple[list[Evaluation], list[dict[str, Any]]]:
    """``mvrv`` replaces the download of BTC's MVRV, in tests."""
    end = end if end is not None else now_ms() // DAY_MS * DAY_MS
    status = status or Status(settings.data_dir, write=False)
    own = history is None
    history = history or History(settings)
    folder = Path(settings.data_dir) / "forecast" / "older"
    before = older_history or (History(settings, folder=folder) if own else None)
    complete = sessions is not None and own
    out: list[Evaluation] = []
    reports: list[dict[str, Any]] = []
    markets = [m for m in markets if m != "futures" or settings.futures_enabled]
    try:
        for market in markets if only in ("all", "engine") else ():
            history.progress = lambda text, m=market: status.stage(f"{m}: {text}")  # type: ignore[misc]
            e = await evaluate_market(history, market, end, settings.forecast_train_days, assumptions)
            if sessions is not None:
                async with sessions() as session, session.begin():
                    await drepo.add_records(session, rows_of(e))
            out.append(e)
            print(describe(e), flush=True)
            release_memory()
        if "futures" in markets and only in ("all", "modes", "trend"):
            history.progress = lambda text: status.stage(f"uji BTC dan ETH: {text}")
            try:
                found = await evaluate_trend(history, end, assumptions)
            except HistoryError as exc:  # the other modes do not wait for it; last week's result stays
                log.warning("evaluate.trend_failed", extra=ctx(error=str(exc)))
                print(f"futures_trend: tidak bisa diuji sekarang ({exc})", flush=True)
            else:
                if sessions is not None:
                    async with sessions() as session, session.begin():
                        await drepo.add_records(session, mode_rows(found))
                reports += found
                for r in found:
                    print(describe_mode(r), flush=True)
        for market, term in ((m, t) for t in ("days", "weeks") for m in markets if only in ("all", "modes")):
            label = "jangka panjang" if term == "weeks" else "jangka pendek"
            older: dict[str, dict[str, Any]] = {}
            if term == "days" and before is not None:
                before.progress = lambda text, m=market: status.stage(f"uji {m} 2020-2023: {text}")  # type: ignore[misc]
                try:
                    older = await older_years(before, sessions, market, assumptions)
                except HistoryError as exc:  # the weekly test does not depend on it
                    complete = False
                    log.warning("evaluate.older_failed", extra=ctx(market=market, error=str(exc)))
                release_memory()
            history.progress = lambda text, m=market, w=label: status.stage(f"uji {w} {m}: {text}")  # type: ignore[misc]
            found = await evaluate_modes(
                history, market, term, end, settings.forecast_train_days, assumptions
            )
            if term == "days" and before is not None:
                found = [mo.with_older(r, older.get(r["mode"])) for r in found]
            if sessions is not None and found:
                async with sessions() as session, session.begin():
                    await drepo.add_records(session, mode_rows(found))
            reports += found
            for r in found:
                print(describe_mode(r), flush=True)
            release_memory()
        if only in ("all", "holdings") and "spot" in markets and settings.onchain_enabled:
            history.progress = lambda text: status.stage(f"uji simpanan jangka panjang: {text}")
            try:
                values = await (mvrv() if mvrv is not None else btc_mvrv(settings))
                held = await evaluate_holdings(history, end, assumptions, values)
            except (OnchainError, HistoryError) as exc:  # last week's result stays
                log.warning("evaluate.holdings_failed", extra=ctx(error=str(exc)))
                print(f"{lt.KEY}: tidak bisa diuji sekarang ({exc})", flush=True)
            else:
                if sessions is not None:
                    async with sessions() as session, session.begin():
                        await drepo.add_records(session, [holding_row(held)])
                print(describe_holding(held), flush=True)
            release_memory()
    finally:
        if own:
            await history.aclose()
            if before is not None:
                await before.aclose()
    if (
        complete
        and only in ("all", "modes")
        and set(markets) == {m for m in MARKETS if m != "futures" or settings.futures_enabled}
    ):
        shutil.rmtree(folder, ignore_errors=True)  # its results are stored and its days never change
    return out, reports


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
        spot_value=float(risk.max_portfolio_exposure_pct) / 100,
        futures_value=float(risk.max_portfolio_exposure_pct) / 100 * risk.max_leverage,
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
            only=args.only,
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
    p.add_argument("--only", choices=("all", "engine", "modes", "trend", "holdings"), default="all")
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
