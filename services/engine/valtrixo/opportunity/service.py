"""One cycle of the opportunity tracker, a few minutes after every full hour.

1. Write the market regime of days that have ended.
2. Per pair: follow the opportunities that run on the newest candles, then look at every 15m close since the
   last cycle for new ones, judge why each became a signal or not, and write all of it in one transaction.

What it reads belongs to the main worker, and it reads it in read-only transactions. What it writes is its own
four tables. It sends nothing and asks Binance only for funding and for candles of coins that left the
universe. When it stops for a while it continues where it was, up to four days back.

No transaction is open while it waits for Binance, and none lasts for a whole cycle: an open one keeps
PostgreSQL from cleaning up after every other program, the main worker included.

One opportunity at a time: while one of a strategy runs on a pair, a new setup of the same strategy there is
only counted on it (``repeats``), as the history test does. A setup that became a signal always gets a row.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from valtrixo.ai.context import MIN_BARS
from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    Asset,
    FuturesMetric,
    FuturesSymbol,
    MarketRegime,
    ModeTrade,
    Opportunity,
    RiskSettings,
    SetupRecord,
    Signal,
)
from valtrixo.db.session import session_factory
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import DAILY_BARS, ModesPaper, selected, usable_reports
from valtrixo.decision.service import RECORD_MAX_AGE, DecisionService, _Market, _Pair
from valtrixo.forecast.history import BTC
from valtrixo.market.binance_futures import Premium
from valtrixo.opportunity import detect, follow, gates, regime
from valtrixo.opportunity.source import BinanceSource, SourceError, check_candles, merge
from valtrixo.paper.live import CANDLES, SignalEngine, _Run
from valtrixo.risk.sizing import PortfolioState
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import REQUIRED_TFS

if TYPE_CHECKING:
    from valtrixo.opportunity.detect import Found, Frames

log = logging.getLogger("valtrixo.opportunity")
M15 = Timeframe.M15.milliseconds
DELAY_MS = 5 * MINUTE_MS  # after the hour, so that the main worker has the candles and has decided
WORKER_WAIT_MS = 25 * MINUTE_MS  # and if it has not by then, the tracker goes on without it
LOOK_BACK_MS = 6 * HOUR_MS  # the engines may decide on a close hours later; their signals are still linked
LATE_MS = 90 * MINUTE_MS  # found later than this: spread, forecast and portfolio of that moment are gone
CATCH_UP_MS = 4 * DAY_MS
HOLD_MS = 6 * HOUR_MS  # a close whose candles are not complete yet is waited for this long
FETCH_AFTER_MS = 6 * HOUR_MS  # candles missing longer than this are asked from Binance
REGIME_DAYS = 1500
GIVE_UP_AFTER = 14 * 24  # hourly cycles without the data an opportunity needs; then it ends without a result
WORKER = "worker"  # key of the state row of the process itself
NO_DATA = "no_data"  # exit reason of an opportunity whose end could not be found out
RESTS = "binance_rests_until"  # in its details: Binance asked to be left alone
WAITING = "waiting_for_data"  # in its details: which opportunities, and for how many cycles
FACTS = (
    *rec.NEEDED,
    "structure_stop",
    "breakout_level",
    "level",
    "range_top",
    "range_floor",
    "rsi",
    "rsi2",
    "change_7d",
    "change_30d",
    detect.LATE_TREND_FACT,
    detect.HELD_FACT,
)


class _Borrowed:
    """What the tracker needs of the signal engine: its sizing sums and a clock. No Telegram, no candles."""

    _sizing = SignalEngine._sizing

    def __init__(self, clock: Callable[[], int]) -> None:
        self.clock = clock


@dataclass(slots=True)
class _Close:
    """What was known at one candle close of a market."""

    records: dict[str, SetupRecord]
    quotes: dict[str, tuple[float | None, float | None]]  # 24h volume, spread
    metrics: dict[str, FuturesMetric]
    modes: gates.Modes
    regime: MarketRegime | None


@dataclass(slots=True)
class _Cycle:
    now: int
    until: int  # the newest close it looks at
    risk: RiskSettings
    portfolio: PortfolioState
    costs: dict[str, ExecutionRules]
    markets: list[str]
    symbols: dict[str, set[str]]
    assets: dict[str, dict[str, Asset]]
    contracts: dict[str, FuturesSymbol]
    cursors: dict[str, int]
    details: dict[str, dict[str, Any]]
    rows: dict[tuple[str, str], list[Opportunity]]
    signals: dict[str, list[tuple[Signal, str]]]
    trades: list[ModeTrade]
    last_trend: dict[str, ModeTrade]
    reports: dict[str, SetupRecord]
    chosen: list[str]
    notes: dict[str, tuple[int, str]]
    live: dict[str, set[str]]
    forecasts: dict[str, dict[str, list[dict[str, Any]]]]
    regimes: dict[str, list[MarketRegime]]
    btc: dict[str, Frames]
    btc_days: Bars | None = None  # Spot, for the market filter of long-term opportunities
    closes: dict[tuple[str, int], _Close] = field(default_factory=dict)
    btc_at: dict[tuple[str, int], Frames] = field(default_factory=dict)
    coins: dict[tuple[str, int], set[str]] = field(default_factory=dict)
    ends: dict[int, int] = field(default_factory=dict)  # by id() of a row that waits for its funding
    counts: dict[str, int] = field(default_factory=dict)
    waited: dict[str, int] = field(default_factory=dict)  # cycles, by opportunity, before this one
    waits: dict[str, int] = field(default_factory=dict)  # and with it

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] = self.counts.get(name, 0) + n


def _ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


def _clean(features: dict[str, float], names: Iterable[str]) -> dict[str, float]:
    out = {}
    for n in names:
        x = features.get(n)
        if x is not None and math.isfinite(x):
            out[n] = float(f"{x:.8g}")
    return out


class OpportunityTracker:
    def __init__(
        self,
        settings: Settings,
        db: AsyncEngine,
        *,
        source: BinanceSource | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.db = db
        self.sessions = session_factory(db)
        self.clock = clock
        self.source = source or BinanceSource(settings, clock=clock)
        borrowed = cast(SignalEngine, _Borrowed(clock))
        self.engine = DecisionService(settings, borrowed)
        self.modes = ModesPaper(settings, borrowed)
        self.holes: set[tuple[str, str, str, int]] = set()  # candles that Binance does not have either
        self.silent: dict[tuple[str, str], tuple[int, int]] = {}  # last candle of a pair, and when it was so

    # ------------------------------------------------------------------------------------- transactions
    @asynccontextmanager
    async def reading(self) -> AsyncIterator[AsyncSession]:
        """A transaction in which PostgreSQL refuses every write."""
        async with self.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await self._limits(session)
            yield session

    @asynccontextmanager
    async def writing(self) -> AsyncIterator[AsyncSession]:
        async with self.sessions() as session, session.begin():
            await self._limits(session)
            yield session

    @staticmethod
    async def _limits(session: AsyncSession) -> None:
        """Never in the way of the main worker for long, whatever goes wrong here."""
        await session.execute(
            text(
                "SELECT set_config('statement_timeout', '30s', true), "
                "set_config('lock_timeout', '3s', true), "
                "set_config('idle_in_transaction_session_timeout', '120s', true), "
                "set_config('application_name', 'valtrixo-opportunities', true)"
            )
        )

    # -------------------------------------------------------------------------------------------- when
    def target(self) -> int:
        return (self.clock() - DELAY_MS) // HOUR_MS * HOUR_MS

    async def due(self) -> int | None:
        """The hour to look at now, or None: done already, or the main worker has not finished with it."""
        until = self.target()
        async with self.reading() as session:
            state = (await orepo.states(session)).get(WORKER)
            if state is not None and state.at is not None and _ms(state.at) >= until:
                return None
            if self.clock() >= until + WORKER_WAIT_MS:
                return until
            bar = await orepo.worker_bar(session)
            decided = bar is not None and _ms(bar) >= until - M15
            return until if decided and await self._modes_decided(session, until) else None

    async def _modes_decided(self, session: AsyncSession, until: int) -> bool:
        """Whether every PAPER mode in use has looked at its newest close. BTC's daily candle may keep one."""
        if not (self.settings.decision_engine_enabled and self.settings.modes_paper_enabled):
            return True
        states = await mrepo.states(session)
        reports, _unproven = await usable_reports(session)
        by_key = {m.key: m for m in selected()}
        for key in self.modes._chosen(reports):
            state, every = states.get(key), by_key[key].every
            if state is not None and _ms(state.day) < until // every * every:
                return False
        return True

    async def tick(self) -> dict[str, Any] | None:
        """A cycle when one is due. None when there was nothing to do."""
        until = await self.due()
        if until is None:
            return None
        return await self.cycle(until)

    async def cycle(self, until: int) -> dict[str, Any]:
        began = time.monotonic()
        self.source.begin()
        self.modes._days_of.clear()
        await self._record_regimes(until)
        c = await self._load(until)
        last = c.details.get(WORKER, {})
        self.source.rest_until(int(last.get(RESTS, 0)))
        c.waited = dict(last.get(WAITING, {}))
        failed: dict[str, str] = {}
        for market, symbol in self._order(c):
            try:
                await self._pair(c, market, symbol)
            except Exception as exc:  # the others go on; this one is tried again in the next cycle
                failed[f"{market}:{symbol}"] = f"{type(exc).__name__}: {exc}"[:200]
                log.exception("opportunity.pair_failed", extra=ctx(market=market, symbol=symbol))
        summary = {
            "until": until,
            "pairs": sum(len(x) for x in c.symbols.values()),
            **c.counts,
            "failed": failed,
            "seconds": round(time.monotonic() - began, 1),
            WAITING: c.waits,
        }
        if self.source.paused_until > self.clock():
            summary[RESTS] = self.source.paused_until
        async with self.writing() as session:
            await orepo.save_state(session, WORKER, ms_to_datetime(until), summary)
        log.info(
            "opportunity.cycle",
            extra=ctx(**{k: v for k, v in summary.items() if k not in ("failed", WAITING)}),
        )
        return summary

    @staticmethod
    def _order(c: _Cycle) -> list[tuple[str, str]]:
        """Every pair to look at. What has waited longest for Binance asks first, or the last ones of the
        alphabet would never get an answer when there is more to ask than a cycle may."""
        waited: dict[tuple[str, str], int] = {}
        for name, n in c.waited.items():
            market, symbol, _ = name.split(":", 2)
            waited[market, symbol] = max(n, waited.get((market, symbol), 0))
        pairs = [
            (m, s)
            for m in c.markets
            for s in sorted(c.symbols[m] | {s for market, s in c.rows if market == m})
        ]
        return sorted(pairs, key=lambda p: -waited.get(p, 0))

    # ------------------------------------------------------------------------------------------ loading
    @staticmethod
    async def _bars(
        session: AsyncSession,
        market: str,
        symbol: str,
        tf: Timeframe,
        limit: int,
        start: int | None,
        end: int,
    ) -> Bars:
        return await ModesPaper._bars(session, market, symbol, tf, limit, start, end - 1)

    async def _frames(
        self, session: AsyncSession, market: str, symbol: str, first: int, until: int
    ) -> Frames:
        """Candles to look at every close from ``first`` to ``until`` with, each with the live engine's
        number of candles before it."""
        span = max(0, until - first)
        return {
            tf: await self._bars(
                session, market, symbol, tf, CANDLES[tf] + span // tf.milliseconds + 2, None, until
            )
            for tf in REQUIRED_TFS
        }

    async def _record_regimes(self, until: int) -> None:
        for market in self._markets():
            async with self.reading() as session:
                last = await orepo.last_regime(session, market)
                btc = await self._bars(session, market, BTC, Timeframe.D1, REGIME_DAYS, None, until)
            btc = btc.until(until - 1)
            found = regime.days_since(btc, _ms(last) if last is not None else 0)
            if not found:
                continue
            rows = [
                {
                    "market": market,
                    "closes_at": ms_to_datetime(r.closes_ms),
                    "version": regime.VERSION,
                    "close": r.close,
                    "ema20": r.ema20,
                    "ema50": r.ema50,
                    "sma200": r.sma200,
                    "volatility_14d": r.volatility_14d,
                    "volatility_ratio": r.volatility_ratio,
                    "trend": r.trend,
                    "volatility": r.volatility,
                    "unstable": r.unstable,
                }
                for r in found
            ]
            async with self.writing() as session:
                await orepo.add_regimes(session, rows)

    def _markets(self) -> list[str]:
        return ["spot", "futures"] if self.settings.futures_enabled else ["spot"]

    async def _load(self, until: int) -> _Cycle:
        markets = self._markets()
        async with self.reading() as session:
            states = await orepo.states(session)
            cursors = {k: _ms(x.at) for k, x in states.items() if k != WORKER and x.at is not None}
            oldest = max(min(cursors.values(), default=until), until - CATCH_UP_MS)
            since = ms_to_datetime(oldest - DAY_MS)
            risk = await trepo.active_risk_settings(session)
            costs = {
                m: rec.costs_for(
                    m,
                    float(risk.futures_fee_rate_pct if m == "futures" else risk.fee_rate_pct),
                    float(risk.futures_maker_fee_pct),
                    float(risk.slippage_bps),
                )
                for m in markets
            }
            rows: dict[tuple[str, str], list[Opportunity]] = {}
            for r in await orepo.unfinished(session, ms_to_datetime(oldest - LOOK_BACK_MS)):
                rows.setdefault((r.market, r.symbol), []).append(r)
            contracts = await orepo.contracts(session)
            reports, _unproven = await usable_reports(session)
            mode_states = await mrepo.states(session)
            c = _Cycle(
                now=self.clock(),
                until=until,
                risk=risk,
                portfolio=(await trepo.portfolio_state(session, ms_to_datetime(until)))[0],
                costs=costs,
                markets=markets,
                symbols={},
                assets={"spot": await orepo.spot_pairs(session)},
                contracts=contracts,
                cursors=cursors,
                details={k: dict(x.details) for k, x in states.items()},
                rows=rows,
                signals={m: await orepo.signals_since(session, m, since) for m in markets},
                trades=await orepo.mode_trades_since(session, since),
                last_trend=await mrepo.last_closed(session, "futures_trend", mo.MODES_VERSION),
                reports=reports,
                chosen=self.modes._chosen(reports),
                notes={k: (_ms(x.day), x.note) for k, x in mode_states.items() if x.note},
                live={m: await orepo.switched_on(session, m) for m in markets},
                forecasts={m: await self.engine._forecasts(session, m) for m in markets},
                regimes={
                    m: await orepo.regimes(session, m, ms_to_datetime(oldest - 3 * DAY_MS)) for m in markets
                },
                btc={m: await self._frames(session, m, BTC, oldest - LOOK_BACK_MS, until) for m in markets},
            )
            ranked = {x for x, a in c.assets["spot"].items() if a.universe_rank is not None}
            c.symbols["spot"] = ranked | await self._mode_coins(session, c, "spot", until)
            if "futures" in markets:
                c.symbols["futures"] = {
                    x for x, k in contracts.items() if k.in_universe and k.universe_rank is not None
                }
                c.assets["futures"] = await orepo.assets(session, c.symbols["futures"])
            weeks = [_ms(r.signal_at) for x in rows.values() for r in x if r.kind == "weeks" and _runs(r)]
            days = (until - min(weeks, default=until)) // DAY_MS + CATCH_UP_MS // DAY_MS + mo.MARKET_DAYS + 5
            c.btc_days = await self._bars(session, "spot", BTC, Timeframe.D1, int(days), None, until)
        return c

    async def _mode_coins(self, session: AsyncSession, c: _Cycle, market: str, at: int) -> set[str]:
        """Pairs that any PAPER mode of this market looks at."""
        out: set[str] = set()
        for m in selected():
            if m.market == market and m.term != "trend":
                out |= await self._coins(session, c, m, at)
        return out

    async def _coins(self, session: AsyncSession, c: _Cycle, m: mo.Mode, at: int) -> set[str]:
        key = (m.key, ms_to_datetime(at).year * 12 + ms_to_datetime(at).month)
        if key not in c.coins:
            c.coins[key] = set(await self.modes._coins(session, m, at))
        return c.coins[key]

    async def _close(self, c: _Cycle, market: str, at: int) -> _Close:
        """What was known at one close, read once for all pairs."""
        found = c.closes.get((market, at))
        if found is not None:
            return found
        when = ms_to_datetime(at)
        async with self.reading() as session:
            records = await orepo.records_at(session, market, dr.ENGINE_VERSION, when, RECORD_MAX_AGE)
            quotes = await orepo.spot_quotes(session, c.symbols[market], when) if market == "spot" else {}
            metrics = await orepo.metrics_at(session, c.symbols[market], when) if market == "futures" else {}
            coins = {
                m.key: await self._coins(session, c, m, at)
                for m in selected()
                if m.market == market and m.term != "trend"
            }
        healthy = mo.market_now(detect.window(c.btc[market][Timeframe.D1], at, DAILY_BARS))
        modes = gates.Modes(
            reports=c.reports,
            chosen=c.chosen,
            strong=healthy["strong"] if healthy else None,
            coins=coins,
            trades=c.trades,
            notes={k: note for k, (day, note) in c.notes.items() if day == at},
            trials_on=self.settings.trial_modes_enabled,
        )
        known = [r for r in c.regimes[market] if _ms(r.closes_at) <= at < _ms(r.closes_at) + 2 * DAY_MS]
        found = _Close(records, quotes, metrics, modes, known[-1] if known else None)
        c.closes[market, at] = found
        return found

    # ------------------------------------------------------------------------------------------ one pair
    async def _pair(self, c: _Cycle, market: str, symbol: str) -> None:
        key = f"{market}:{symbol}"
        rows = c.rows.setdefault((market, symbol), [])
        running = [r for r in rows if _runs(r)]
        details = dict(c.details.get(key, {}))
        cursor = c.cursors.get(key)
        before = ms_to_datetime(cursor) if cursor is not None else None
        scanned = symbol in c.symbols[market]
        if not scanned and not running:
            return
        if cursor is None or not scanned:
            cursor = c.until if scanned else None  # a new pair is looked at from the next close on
            details["since"] = c.until
        elif c.until - cursor > CATCH_UP_MS:
            lost = (c.until - CATCH_UP_MS - cursor) // M15
            details["skipped"] = int(details.get("skipped", 0)) + lost
            c.add("skipped", lost)
            details["since"] = cursor = c.until - CATCH_UP_MS
        first = cursor + M15 if cursor is not None else c.until
        again = self._unlinked(c, market, symbol, rows, cursor, int(details.get("since", 0)))
        first = min([first, *again])
        async with self.reading() as session:
            frames = await self._frames(session, market, symbol, first, c.until)
            plans = [_ms(r.signal_at) for r in running if r.kind == "plan"]
            m15 = frames[Timeframe.M15]
            if plans and (not len(m15) or min(plans) < int(m15.open_time[0])):
                start = min(plans) - HOUR_MS  # with some that are known, to begin a question to Binance with
                size = (c.until - start) // M15 + 1
                more = await self._bars(session, market, symbol, Timeframe.M15, size, start, c.until)
                m15 = merge(more, m15)
            d1 = frames[Timeframe.D1]
            daily = [_ms(r.signal_at) for r in running if r.kind != "plan"]
            if daily:
                size = max((c.until - min(daily)) // DAY_MS + tr.WARMUP_DAYS + 5, DAILY_BARS)
                d1 = await self._bars(session, market, symbol, Timeframe.D1, size, None, c.until)
        candles = _Candles(m15.until(c.until - 1), d1.until(c.until - 1))
        if running:
            await self._complete(c, market, symbol, candles, plans, daily)
        for r in running:
            await self._advance(c, r, candles)
        new: list[Opportunity] = []
        for at in again:
            await self._link(c, market, symbol, at, frames, candles, rows, new)
        if cursor is not None:
            cursor = await self._look(c, market, symbol, frames, candles, rows, new, cursor, details)
        async with self.writing() as session:
            if not await orepo.untouched(session, key, before, [r.id for r in running]):
                log.warning("opportunity.taken", extra=ctx(market=market, symbol=symbol))
                c.add("taken")  # by a second tracker that was faster: what it wrote counts
                return
            session.add_all([*rows, *new])
            await session.flush()
            told = {id(r): r for r in (*running, *new)} | candles.linked
            await orepo.add_events(
                session, [e for r in told.values() for e in candles.events_of(r, ms_to_datetime(c.now))]
            )
            if cursor is not None:
                await orepo.save_state(session, key, ms_to_datetime(cursor), details)
        rows += new

    async def _complete(
        self,
        c: _Cycle,
        market: str,
        symbol: str,
        x: _Candles,
        plans: list[int],
        daily: list[int],
    ) -> None:
        """Fill what the database lacks of the candles that running opportunities need."""
        starts, anchor = plans, None
        if daily:
            day = c.until // DAY_MS * DAY_MS
            x.d1, x.d1_to = await self._fill(c, market, symbol, x.d1, min(daily), day)
            newest = int(x.d1.open_time[-1]) + DAY_MS if len(x.d1) else min(daily)
            starts = [*plans, min(newest, c.until)]
            if len(x.d1):  # a day ends at the close of its last quarter hour
                anchor = (newest - M15, float(x.d1.close[-1]))
        x.m15, x.m15_to = await self._fill(c, market, symbol, x.m15, min(starts), c.until, anchor)

    def missing(self, market: str, symbol: str, b: Bars, start: int, end: int) -> list[int]:
        """Candles of [start, end) that ``b`` lacks, without those that never existed."""
        want = np.arange(start, end, b.timeframe.milliseconds, dtype=np.int64)
        lost = want[~np.isin(want, b.open_time)].tolist()
        return [t for t in lost if (market, symbol, b.timeframe.value, t) not in self.holes]

    async def _fill(
        self,
        c: _Cycle,
        market: str,
        symbol: str,
        b: Bars,
        start: int,
        end: int,
        anchor: tuple[int, float] | None = None,
    ) -> tuple[Bars, int]:
        """``b`` with the candles it lacks in [start, end), and how far it is complete now."""
        lost = self.missing(market, symbol, b, start, end)
        if not lost:
            return b, end
        away = symbol not in c.symbols[market]
        if not away and c.now - (lost[0] + b.timeframe.milliseconds) < FETCH_AFTER_MS:
            return b, lost[0]  # the main worker fills short gaps by itself
        try:
            return await self.fetch(market, symbol, b, lost, end, anchor), end
        except SourceError as exc:
            log.info("opportunity.no_candles", extra=ctx(market=market, symbol=symbol, why=str(exc)[:160]))
            return b, lost[0]

    async def fetch(
        self,
        market: str,
        symbol: str,
        b: Bars,
        lost: list[int],
        end: int,
        anchor: tuple[int, float] | None = None,
    ) -> Bars:
        """``b`` with the candles ``lost`` from Binance. Asked from the last candle that is known, so that an
        empty or shortened answer is noticed (``source.check_candles``) instead of taken for a coin that did
        not trade. Only what lies before a later candle of the same answer is remembered as never traded."""
        tf = b.timeframe
        i = int(np.searchsorted(b.open_time, lost[0])) - 1
        if i >= 0 and (anchor is None or not b.open_time[i] < anchor[0] < lost[0]):
            anchor = int(b.open_time[i]), float(b.close[i])  # the nearest one before
        if anchor is None:
            raise SourceError("no candle is known to begin with")
        got = await self.source.candles(market, symbol, tf, anchor[0], end)
        check_candles(got, b.open_time[(b.open_time >= anchor[0]) & (b.open_time < end)], anchor)
        there, last = set(got.open_time.tolist()), int(got.open_time[-1])
        self.holes |= {(market, symbol, tf.value, t) for t in lost if t not in there and t < last}
        return merge(b, got)

    # ---------------------------------------------------------------------------------------- following
    async def _advance(self, c: _Cycle, r: Opportunity, x: _Candles) -> None:
        """Work out how far an opportunity has come and write it on its row."""
        costs, side, signal = follow.costs_from(r.costs), 1 if r.side == "long" else -1, _ms(r.signal_at)
        complete = x.m15_to >= c.until and (r.kind == "plan" or x.d1_to >= c.until // DAY_MS * DAY_MS)

        def ended(p: follow.Path) -> follow.Path:
            """No candles for days, and Binance has none either: the coin has stopped trading. Two cycles in
            a row have to say so, because it cannot be taken back."""
            if not complete or not len(x.m15):
                return p
            last = int(x.m15.open_time[-1]) + M15
            if c.until - last < pp.GONE_MS:
                return p
            seen, first = self.silent.setdefault((r.market, r.symbol), (last, c.until))
            if seen != last:
                self.silent[r.market, r.symbol] = last, c.until
            if seen != last or first == c.until:
                return p
            return follow.stopped_trading(p, float(x.m15.close[-1]), last, c.until)

        path = ended(self._path(c, r, x, costs, side, signal))
        if path.state == "closed" and r.market == "futures":
            assert path.entry_ms is not None and path.end_ms is not None
            try:
                paid = await self.source.funding(r.symbol, path.entry_ms, path.end_ms)
            except SourceError as exc:
                log.info("opportunity.no_funding", extra=ctx(symbol=r.symbol, why=str(exc)[:160]))
                c.ends[id(r)] = path.end_ms
                self._wait(c, r, x, "funding", path.end_ms)
                return  # still open here: its result is not known yet
            path = ended(self._path(c, r, x, costs, side, signal, paid))
            x.settled[id(r)] = len(paid.time)
        r.waits_for = None
        self._write(r, path, min(x.m15_to, c.until))
        x.paths[id(r)] = path
        if path.over:
            c.add(path.state)
        elif not complete:
            self._wait(c, r, x, "candles", x.m15_to if r.kind == "plan" else min(x.m15_to, x.d1_to))

    def _wait(self, c: _Cycle, r: Opportunity, x: _Candles, what: str, known_to: int) -> None:
        """It waits for candles or funding, for two weeks of cycles at most. Then it ends without a result,
        because any result would be made up."""
        name = f"{r.market}:{r.symbol}:{r.side}:{r.strategy}:{_ms(r.signal_at)}"
        n = c.waited.get(name, 0) + 1
        if n <= GIVE_UP_AFTER:
            r.waits_for, c.waits[name] = what, n
            c.add("waiting")
            return
        path = follow.Path(end_ms=known_to, reason=NO_DATA, state="missed", stop=r.stop)
        path.steps.append(follow.Step("missed", known_to, None))
        r.waits_for = None
        self._write(r, path, known_to)
        x.paths[id(r)] = path
        c.add(NO_DATA)

    def _path(
        self,
        c: _Cycle,
        r: Opportunity,
        x: _Candles,
        costs: ExecutionRules,
        side: int,
        signal: int,
        funding: Any = None,
    ) -> follow.Path:
        m15 = x.m15.until(x.m15_to - 1)
        if r.kind == "plan":
            return follow.follow_plan(
                m15, r.strategy, side, signal, r.price, r.atr, r.structure_stop, costs, funding
            )
        d1 = x.d1.until(x.d1_to - 1)
        if r.kind == "weeks":
            btc = c.btc_days
            assert btc is not None
            if r.market_exit and len(btc):
                d1 = d1.until(int(btc.close_time[-1]))  # a day is judged only when BTC's candle is there too
            market = mo.Market.of(btc) if r.market_exit else follow.always(d1)
            return follow.follow_weeks(d1, m15, signal, r.atr, market, costs)
        rule = mo.rule_of("futures_trend")
        return follow.follow_trend(d1, m15, signal, r.atr, side, rule, costs, funding)

    @staticmethod
    def _write(r: Opportunity, p: follow.Path, to_ms: int) -> None:
        r.state, r.hits, r.targets = p.state, p.hits, p.targets
        r.entry_at = ms_to_datetime(p.entry_ms) if p.entry_ms is not None else None
        r.entry_ref, r.entry_price = p.entry_ref, p.entry
        r.stop, r.stop_distance = p.stop, p.stop_distance
        r.ended_at = ms_to_datetime(p.end_ms) if p.end_ms is not None else None
        r.exit_price, r.exit_reason = p.exit, p.reason
        r.result, r.result_r, r.funding = p.result, p.result_r, p.funding
        r.best, r.worst = p.best, p.worst
        r.followed_to = ms_to_datetime(min(to_ms, p.end_ms) if p.end_ms is not None else to_ms)

    # ------------------------------------------------------------------------------------------- finding
    def _unlinked(
        self, c: _Cycle, market: str, symbol: str, rows: list[Opportunity], cursor: int | None, since: int
    ) -> list[int]:
        """Closes that were looked at already, of which an engine made a signal only afterwards."""
        if cursor is None:
            return []
        known = {(x["kind"], x["id"]) for r in rows for x in r.refs}
        made = {("signal", s.id): _ms(s.data_as_of) for s, x in c.signals[market] if x == symbol}
        made |= {
            ("mode_trade", t.id): _ms(t.signal_at)
            for t in c.trades
            if (t.market, t.symbol) == (market, symbol) and t.taken and t.order_until is None
        }
        first = max(cursor - LOOK_BACK_MS, since)
        return sorted({at for key, at in made.items() if first < at <= cursor and key not in known})

    async def _link(
        self,
        c: _Cycle,
        market: str,
        symbol: str,
        at: int,
        frames: Frames,
        x: _Candles,
        rows: list[Opportunity],
        new: list[Opportunity],
    ) -> None:
        """The setups of a close that became a signal late: they are issued ones after all."""
        own, btc = detect.frames_at(frames, at), detect.frames_at(c.btc[market], at)
        if detect.missing_at(own, at) or detect.missing_at(btc, at):
            return
        found = self._setups(own, btc, market, symbol, at)
        if found:
            await self._take(c, found, own, x, [*rows, *new], new, late=True)

    @staticmethod
    def _setups(own: Frames, btc: Frames, market: str, symbol: str, at: int) -> list[Found]:
        """Every setup on a pair at one close, by the short-term strategies and the two daily rules."""
        found = detect.plan_setups(own, btc, market, symbol, at)
        if at % DAY_MS == 0:
            d1, daily = own[Timeframe.D1], None
            if market == "spot":
                daily = detect.weeks_setup(d1, symbol, at)
            elif symbol in tr.COINS:
                daily = detect.trend_setup(d1, symbol, mo.rule_of("futures_trend"), at)
            found += [daily] if daily is not None else []
        return found

    async def _look(
        self,
        c: _Cycle,
        market: str,
        symbol: str,
        frames: Frames,
        x: _Candles,
        rows: list[Opportunity],
        new: list[Opportunity],
        cursor: int,
        details: dict[str, Any],
    ) -> int:
        """Every close after ``cursor``. Returns the last one that needs no second look."""
        for at in range(cursor + M15, c.until + 1, M15):
            own = detect.frames_at(frames, at)
            btc = c.btc_at.get((market, at))
            if btc is None:
                btc = c.btc_at[market, at] = detect.frames_at(c.btc[market], at)
            if any(len(f[tf]) < MIN_BARS[tf] for f in (own, btc) for tf in REQUIRED_TFS):
                details["too_new"] = True
                details["since"] = cursor = at
                continue
            if detect.missing_at(own, at) or detect.missing_at(btc, at):
                if c.now - at < HOLD_MS:
                    c.add("held")
                    break  # the candles may still come; look again in the next cycle
                details["skipped"] = int(details.get("skipped", 0)) + 1
                c.add("skipped")
                details["since"] = cursor = at  # without a gap from here on
                continue
            details.pop("too_new", None)
            found = self._setups(own, btc, market, symbol, at)
            if found:
                await self._take(c, found, own, x, [*rows, *new], new)
            cursor = at
        return cursor

    async def _take(
        self,
        c: _Cycle,
        found: list[Found],
        own: Frames,
        x: _Candles,
        rows: list[Opportunity],
        new: list[Opportunity],
        *,
        late: bool = False,
    ) -> None:
        """Rows for the setups of one close, unless the same one is running already. ``late``: the close was
        looked at before, and only what became a signal since then counts."""
        at, market = found[0].signal_ms, found[0].market
        known = await self._close(c, market, at)
        judged = [self._judge(c, known, f) for f in found]
        for j in judged:
            f = j.found
            same = [r for r in rows if (r.strategy, r.side) == (f.strategy, mo.SIDE_WORD[f.side])]
            written = next((r for r in same if _ms(r.signal_at) == at), None)
            if written is not None and not late:
                continue
            refs, reasons = self._why(c, known, j, judged, own)
            if written is not None:
                if refs and refs != written.refs:
                    written.verdict, written.refs, written.reasons = "issued", refs, reasons
                    x.linked[id(written)] = written
                    c.add("linked")
                continue
            if late and not refs:
                continue
            busy = [r for r in same if _ms(r.signal_at) < at and self._end(c, r) > at]
            if f.complete:
                busy = [] if refs else [r for r in busy if r.complete]
            if busy:
                busy[-1].repeats = (busy[-1].repeats or 0) + 1
                busy[-1].last_seen_at = ms_to_datetime(at)
                c.add("repeats")
                continue
            row = self._row(c, known, j, refs, reasons)
            self._gaps(c, row, x)
            await self._advance(c, row, x)
            new.append(row)
            rows.append(row)
            c.add("found")
            c.add(row.verdict)

    def _gaps(self, c: _Cycle, r: Opportunity, x: _Candles) -> None:
        """How far the candles after a new opportunity are complete. What is missing is filled next time."""

        def to(b: Bars, start: int, end: int) -> int:
            return next(iter(self.missing(r.market, r.symbol, b, start, end)), end)

        start = _ms(r.signal_at)
        if r.kind != "plan":
            x.d1_to = min(x.d1_to, to(x.d1, start, c.until // DAY_MS * DAY_MS))
            newest = int(x.d1.open_time[-1]) + DAY_MS if len(x.d1) else start
            start = max(start, min(newest, x.d1_to))
        x.m15_to = min(x.m15_to, to(x.m15, start, c.until))

    @staticmethod
    def _end(c: _Cycle, r: Opportunity) -> int:
        """When an opportunity stopped being in the way of the next one."""
        return _ms(r.ended_at) if r.ended_at is not None else c.ends.get(id(r), 2**62)

    def _row(
        self, c: _Cycle, known: _Close, j: gates.Judged, refs: list[Any], reasons: list[Any]
    ) -> Opportunity:
        f, when = j.found, ms_to_datetime(j.found.signal_ms)
        volume, spread = known.quotes.get(f.symbol, (None, None))
        facts: dict[str, Any] = _clean(f.features, FACTS)
        if f.market == "futures":
            m, k = known.metrics.get(f.symbol), c.contracts.get(f.symbol)
            volume = _float(k.quote_volume_24h) if k else None
            spread = _float(k.spread_bps) if k and not self._late(c, f) else None
            if m is not None:
                more = {
                    "funding_rate": m.funding_rate,
                    "basis_bps": m.basis_bps,
                    "open_interest_usdt": m.open_interest_usdt,
                }
                facts |= {n: float(v) for n, v in more.items() if v is not None}
        facts |= {n: v for n, v in (("quote_volume_24h", volume), ("spread_bps", spread)) if v is not None}
        if f.setup is not None:
            facts["confluence"] = f.setup.confluence
        r = known.regime
        # the filter that kept a long-term buy back would also sell it at once
        weak = f.kind == "weeks" and known.modes.strong is False
        return Opportunity(
            market=f.market,
            symbol=f.symbol,
            side=mo.SIDE_WORD[f.side],
            strategy=f.strategy,
            timeframe=f.timeframe,
            kind=f.kind,
            detector=detect.VERSION,
            signal_at=when,
            detected_at=ms_to_datetime(c.now),
            late=self._late(c, f),
            complete=f.complete,
            price=f.price,
            atr=f.atr,
            structure_stop=f.structure,
            facts=facts,
            verdict="issued" if refs else "rejected",
            reasons=reasons,
            refs=refs,
            score=j.score,
            regime_at=r.closes_at if r else None,
            regime_trend=r.trend if r else None,
            regime_volatility=r.volatility if r else None,
            costs=follow.costs_dict(c.costs[f.market]),
            market_exit=not weak,
            state="waiting",
            targets=[],
            hits=[],
            repeats=0,
            last_seen_at=when,
        )

    # ------------------------------------------------------------------------------------------- judging
    @staticmethod
    def _late(c: _Cycle, f: Found) -> bool:
        return c.now - f.signal_ms > LATE_MS

    def _judge(self, c: _Cycle, known: _Close, f: Found) -> gates.Judged:
        """What the decision engine 1.0 says of a setup, by its own ``_judge``. The futures price is the
        contract's close instead of the mark price of that second, which nobody stored."""
        if f.setup is None or not self.settings.decision_engine_enabled:
            return gates.Judged(f, None)
        late = self._late(c, f)
        volume, spread = known.quotes.get(f.symbol, (None, None))
        premium: dict[str, Premium] = {}
        contract = c.contracts.get(f.symbol)
        if f.market == "futures":
            m = known.metrics.get(f.symbol)
            premium[f.symbol] = Premium(f.price, float(m.funding_rate or 0) if m else 0.0, 0)
            volume = _float(contract.quote_volume_24h) if contract else None
            spread = _float(contract.spread_bps) if contract else None
        asset = c.assets[f.market].get(f.symbol) or Asset(symbol=f.symbol)
        run = _Run(
            bar=f.signal_ms - M15,
            risk=c.risk,
            spot=c.costs["spot"],
            fut=c.costs.get("futures", c.costs["spot"]),
            contracts=c.contracts,
            premium=premium,
            summary={},
        )
        market = _Market(
            name=f.market,
            keys=dr.sources(f.market),
            records=known.records,
            forecasts={} if late else c.forecasts[f.market],
            open={},
            state=PortfolioState() if late else c.portfolio,
        )
        got = self.engine._judge(run, market, _Pair(asset, volume or 0.0, None if late else spread), f.setup)
        if got is None:
            return gates.Judged(f, None)
        return gates.Judged(f, list(got.checks.blocked), got.card.total, got.rank)

    def _why(
        self, c: _Cycle, known: _Close, j: gates.Judged, judged: list[gates.Judged], own: Frames
    ) -> tuple[list[Any], list[Any]]:
        """(signals it became, reasons it was refused for), over every way a setup can become a signal."""
        f = j.found
        if not f.complete:
            return [], [gates.STRATEGY_BTC]
        if f.strategy in dr.detectors(f.market):
            return [], [gates.RECORDED_ONLY]
        refs: list[Any] = []
        reasons: list[Any] = []

        def way(got: tuple[list[Any], list[Any]]) -> None:
            refs.extend(got[0])
            reasons.extend(got[1])

        signals = c.signals[f.market]
        engine_on = self.settings.decision_engine_enabled
        if f.strategy in dr.sources(f.market):
            if engine_on:
                rivals = [x for x in judged if x is not j and x.found.setup is not None]
                way(gates.engine_way(j, rivals, signals, max_open=c.risk.max_open_positions))
            else:
                reasons.append(gates.reason("engine", "off", "Mesin keputusan dimatikan."))
        elif f.kind == "plan" and f.timeframe == Timeframe.M15.value:
            text_ = "Mesin lama tidak memakai strategi 15 menit: rekam jejaknya tidak bisa diukur."
            reasons.append(gates.reason("engine", "not_measured", text_))
        if f.kind == "plan":
            way(gates.user_way(f, f.strategy in c.live[f.market], signals))
        if f.kind == "trend":
            self._held_back(c, f, own[Timeframe.D1])
        if engine_on and self.settings.modes_paper_enabled:
            way(gates.paper_way(f, known.modes))
        elif any(gates._uses(m, f) for m in selected()):
            reasons.append(gates.reason("paper", "off", "Mode PAPER dimatikan."))
        return refs, reasons

    @staticmethod
    def _held_back(c: _Cycle, f: Found, d1: Bars) -> None:
        """Whether the mode's last stop on this side keeps it from entering again, as ``ModesPaper._trend``
        looks at it."""
        t = c.last_trend.get(f.symbol)
        if t is None or t.exit_at is None or (t.exit_reason, t.side) != ("stop", mo.SIDE_WORD[f.side]):
            return
        if _ms(t.exit_at) <= f.signal_ms and tr.held_back(
            d1, mo.rule_of("futures_trend"), f.side, _ms(t.exit_at)
        ):
            f.features[detect.HELD_FACT] = 1.0


@dataclass(slots=True)
class _Candles:
    """A pair's candles to follow opportunities on, and up to where they are complete."""

    m15: Bars
    d1: Bars
    m15_to: int = 2**62  # not looked at yet
    d1_to: int = 2**62
    paths: dict[int, follow.Path] = field(default_factory=dict)
    linked: dict[int, Opportunity] = field(default_factory=dict)  # became a signal after it was written
    settled: dict[int, int] = field(default_factory=dict)  # how many settlements its funding consists of

    def events_of(self, r: Opportunity, now: datetime) -> list[dict[str, Any]]:
        first = {
            "opportunity_id": r.id,
            "stage": "found",
            "occurred_at": r.signal_at,
            "price": r.price,
            "details": {"verdict": r.verdict, "refs": r.refs},
        }
        path = self.paths.get(id(r))
        end = {"reason": r.exit_reason, "result": r.result, "result_r": r.result_r}
        if id(r) in self.settled:
            end["settlements"] = self.settled[id(r)]
        linked = first | {"stage": "linked", "occurred_at": now, "price": None}
        return ([linked] if id(r) in self.linked else [first]) + [
            {
                "opportunity_id": r.id,
                "stage": s.stage,
                "occurred_at": ms_to_datetime(s.at_ms),
                "price": s.price,
                "details": end if s.stage in ("closed", "missed") else {},
            }
            for s in (path.steps if path else [])
        ]


def _runs(r: Opportunity) -> bool:
    return r.state in orepo.RUNNING


def _float(x: Decimal | None) -> float | None:
    return float(x) if x is not None else None
