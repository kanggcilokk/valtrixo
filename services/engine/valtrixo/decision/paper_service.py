"""The modes that passed their history test, live on PAPER (docs/TRADING_MODES.md).

Runs in the signal engine's transaction for every closed 15m candle, after the decision engine and apart from
it: other tables, other messages, no influence on its signals. Per mode:

1. follow the running trades on the newest candles (``decision.paper``);
2. when its candles have closed, decide on new ones by the rules of the history test: the same coins, the
   same market filter, the same limits of the account. The short-term modes do so every hour, the long-term
   mode once a day (00:00 UTC, 07:00 WIB).

The short-term Spot mode also lists buy orders every morning at 00:00 UTC, for coins close below their
level. An order is a trade that waits for its price; when it is hit a message says so, for those who placed
it and for those who did not. Coins without an order get their signal when they break out, at any hour.

The mode for BTC and ETH futures (``decision.trend``) is long, short or out, whatever the market filter says.
It decides once a day and needs only those two contracts.

Each short-term mode has spares: simpler versions of itself. Of them, the first that passed its test opens
trades; the others only follow the ones they still have.

The trials (``modes.TRIALS``) buy what the market filter of the short-term buys holds back. They have an
account of their own, need no passed test (only one, for its figures) and count for nothing: no mode looks
at them.

It never places an order and never touches the portfolio or the journal. Spot modes read Spot candles, the
futures mode the contracts' own. An error in one mode undoes that mode's step only and is tried again with
the next candle.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Container, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import ModeState, ModeTrade, SetupRecord
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import paper_messages as text
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.forecast.features import Funding
from valtrixo.forecast.history import BTC, in_spans, largest, month_starts, places
from valtrixo.market.binance_futures import FuturesError
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import any_strategy

if TYPE_CHECKING:
    from valtrixo.paper.live import SignalEngine, _Run

log = logging.getLogger("valtrixo.decision.paper")
BAR_MS = rec.M15
# Each line: a mode, then its spares. Spot comes first: a futures signal refers to the Spot trade of that coin
PAPER_GROUPS = (
    ("spot_orders", "spot_hours", "spot_days"),
    ("futures_hours_long", "futures_days_long"),
    ("spot_weeks",),
    ("futures_hours_fade", "futures_days_fade"),
    ("futures_trend",),
)
PAPER_MODES = tuple(k for group in PAPER_GROUPS for k in group)
NAMES = {
    "futures_trend": "BTC dan ETH Futures, LONG atau SHORT (dicek tiap hari)",
    "spot_orders": "Spot jangka pendek (order pagi, sisanya dicek tiap jam)",
    "spot_hours": "Spot jangka pendek (dicek tiap jam)",
    "spot_days": "Spot jangka pendek (dicek tiap hari)",
    "futures_hours_long": "Futures LONG (dicek tiap jam)",
    "futures_days_long": "Futures LONG (dicek tiap hari)",
    "spot_weeks": "Spot jangka panjang (dicek tiap hari)",
    "futures_hours_fade": "Futures SHORT (dicek tiap jam)",
    "futures_days_fade": "Futures SHORT (dicek tiap hari)",
    "spot_hours_weak": "Spot jangka pendek",
    "futures_hours_long_weak": "Futures LONG",
}
DAILY_BARS = 300
LIST_LATE_MS = 3 * HOUR_MS  # a list of orders still makes sense this long after midnight UTC
RECENT = {Timeframe.M15: 24, Timeframe.H1: 60, Timeframe.H4: 60}  # what the modes' rules need of a coin


def late_limit(m: mo.Mode) -> int:
    """How long after its candles closed a decision still makes sense; later, the next close decides."""
    if m.every < DAY_MS:
        return HOUR_MS // 2
    return HOUR_MS if m.term == "weeks" else 3 * HOUR_MS


def selected() -> list[mo.Mode]:
    by_key = {m.key: m for m in mo.MODES}
    return [by_key[k] for k in PAPER_MODES]


def trials() -> list[mo.Mode]:
    by_key = {m.key: m for m in mo.MODES}
    return [by_key[k] for k in mo.TRIALS]


def active(passed: Container[str]) -> list[str]:
    """Of every group the first mode that may run by its history test (record keys in ``passed``)."""
    by_key = {m.key: m for m in mo.MODES}
    found = (next((k for k in g if mo.row_key(by_key[k]) in passed), None) for g in PAPER_GROUPS)
    return [k for k in found if k is not None]


async def usable_reports(session: AsyncSession) -> tuple[dict[str, SetupRecord], set[str]]:
    """The history test of every mode that may open PAPER trades, by record key, and which of those keys have
    not passed it."""
    passed = await mrepo.passed_reports(session, mo.MODES_VERSION)
    keys = {mo.row_key(m): m.key for m in selected() if mo.row_key(m) not in passed and m.key in mo.UNPROVEN}
    newest = await mrepo.tests(session, mo.MODES_VERSION, list(keys)) if keys else {}
    unproven = {k: r for k, r in newest.items() if mo.runs_unproven(keys[k], r.details)}
    return passed | unproven, set(unproven)


def siblings(key: str) -> tuple[str, ...]:
    return next(g for g in PAPER_GROUPS if key in g)


def _ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


@dataclass(slots=True)
class _Candidate:
    symbol: str
    price: float
    atr: float
    volume: float
    side: int = 0  # of a mode that takes both sides; 0: the mode's own


class ModesPaper:
    def __init__(self, settings: Settings, engine: SignalEngine) -> None:
        self.settings = settings
        self.engine = engine
        self._days_of: dict[tuple[str, str], Bars] = {}  # daily candles read in this step
        self._followed: Container[int] = ()  # trades the owner holds themselves

    async def run(self, session: AsyncSession, run: _Run) -> None:
        summary: dict[str, Any] = {}
        run.summary["modes"] = summary
        self._days_of.clear()
        self._followed = await mrepo.followed(session)
        reports, _unproven = await usable_reports(session)
        tested = await mrepo.tests(session, mo.MODES_VERSION, [mo.row_key(m) for m in trials()])
        states = await mrepo.states(session)
        apart = trials() if self.settings.trial_modes_enabled else []
        for m in (*selected(), *apart):
            if m.market == "futures" and not self.settings.futures_enabled:
                continue
            try:
                async with session.begin_nested():
                    known = tested if m.key in mo.TRIALS else reports
                    summary[m.key] = await self._mode(session, run, m, known, states)
            except Exception as exc:  # the decision engine's work in this transaction is kept
                summary[m.key] = {"error": f"{type(exc).__name__}: {exc}"}
                log.exception("modes.failed", extra=ctx(mode=m.key))
        begun = [m for m in apart if summary.get(m.key, {}).get("started")]
        if begun:  # one message for all of them
            body = text.trial_text([(NAMES[m.key], tested[mo.row_key(m)].details) for m in begun])
            await drepo.queue_message(
                session, f"modes:trial:{mo.MODES_VERSION}:{begun[0].key}", "trial", body
            )

    async def _mode(
        self,
        session: AsyncSession,
        run: _Run,
        m: mo.Mode,
        reports: dict[str, SetupRecord],
        states: dict[str, ModeState],
    ) -> dict[str, Any]:
        costs = self._costs(run, m.market)
        for t in await mrepo.running(session, m.key):
            await self._follow(session, run, m, t, costs)
        report = reports.get(mo.row_key(m))
        trial = m.key in mo.TRIALS
        chosen = [m.key] if trial else self._chosen(reports)
        if report is None and trial:
            return {"waiting": "belum diukur di histori"}
        if report is None or m.key not in chosen:
            return {"waiting": "belum lolos uji histori" if report is None else "versi lain yang dipakai"}
        now = run.bar + BAR_MS
        at = now // m.every * m.every  # the close it decides on
        day = at // DAY_MS * DAY_MS
        state = states.get(m.key)
        current = state is not None and state.version == mo.MODES_VERSION
        # the morning's orders can come after the hour was decided on: BTC's 4H candle may be late
        listed = _ms(state.listed_at) if current and state is not None and state.listed_at else 0
        orders_due = bool(m.orders) and listed < day and now - day <= LIST_LATE_MS
        if current and state is not None and _ms(state.day) >= at:
            if orders_due:
                await self._list_orders(session, run, m, state, day, now, report, costs)
            return {"at": at, "strong": state.strong}
        late = now - at
        btc = await self._daily(session, m.market, BTC, DAILY_BARS)
        known = len(btc) and int(btc.open_time[-1]) == day - DAY_MS
        two = await self._coins(session, m, at) if m.term == "trend" else {}
        if m.term == "trend":  # it has only two coins: wait for both
            for b in two.values():
                known = known and len(b) and int(b.open_time[-1]) == day - DAY_MS
        market = mo.market_now(btc) if known else None
        if market is None and (late <= late_limit(m) or state is None):
            return {"waiting": "candle harian BTC belum lengkap"}
        fresh = state is None or state.version != mo.MODES_VERSION
        before = None if fresh or state is None else state.strong
        if state is None:
            state = ModeState(mode=m.key, version=mo.MODES_VERSION, day=ms_to_datetime(at))
            session.add(state)
        if fresh:
            state.version, state.started_at = mo.MODES_VERSION, ms_to_datetime(now)
        state.day, state.note = ms_to_datetime(at), None
        if market is None:
            state.note = "Data harian telat, pengecekan ini dilewati."
            return {"at": at, "skipped": state.note}
        state.strong, state.distance_pct = market["strong"], market["distance_pct"]
        state.since = ms_to_datetime(market["since"])
        await session.flush()
        filtered = [x.key for x in selected() if x.market_filter]  # those that wait for a healthy market
        started = [
            k for k, s in states.items() if s.version == mo.MODES_VERSION and k in filtered and k != m.key
        ]
        first = next((k for k in chosen if k in filtered), None)
        if trial:
            pass  # ``run`` tells of all trials at once, and the market's turns are the modes' to tell
        elif m.term == "trend":
            if fresh:
                key = f"modes:start:{mo.MODES_VERSION}:{m.key}"
                stands = {symbol: tr.now(b, m.trend) for symbol, b in two.items()}
                late_for = [
                    (symbol, mo.SIDE_WORD[1 if x.vote > 0 else -1], x.days)
                    for symbol, x in stands.items()
                    if x is not None and x.days > tr.JOIN_DAYS
                ]
                body = text.trend_start_text(report.details, late_for)
                await drepo.queue_message(session, key, "decision", body)
        elif fresh and started:  # it passed its test after the others had started
            by_key = {x.key: x for x in selected()}
            earlier = [by_key[k].every for k in siblings(m.key) if k in started]
            stops = ("harian" if min(earlier) >= DAY_MS else "per jam") if earlier else None
            body = text.joined_text(NAMES[m.key], stops, orders=bool(m.orders))
            await drepo.queue_message(session, f"modes:start:{mo.MODES_VERSION}:{m.key}", "decision", body)
        elif m.key == first:  # once, not per mode
            told = [k for k in chosen if k in filtered]
            await self._market_message(session, day, before, fresh, market, told)
        new = 0
        if late > late_limit(m):
            state.note = (
                "Mulai dihitung dari candle berikutnya."
                if fresh
                else "Worker telat jalan, pengecekan ini dilewati."
            )
        elif not m.market_filter or market["strong"] == (m.regime > 0):
            new = await self._decide(session, run, m, state, at, now, report, costs)
        if orders_due:
            await self._list_orders(session, run, m, state, day, now, report, costs)
        run.summary["new_signals"] += new
        if new or m.every == DAY_MS:
            log.info("modes.decided", extra=ctx(mode=m.key, at=at, strong=state.strong, new=new))
        return {"at": at, "strong": state.strong, "new": new} | ({"started": True} if trial and fresh else {})

    def _chosen(self, reports: dict[str, SetupRecord]) -> list[str]:
        """The modes that may open trades now."""
        by_key = {m.key: m for m in selected()}
        return [k for k in active(reports) if by_key[k].market == "spot" or self.settings.futures_enabled]

    async def _market_message(
        self,
        session: AsyncSession,
        day: int,
        before: bool | None,
        fresh: bool,
        market: dict[str, Any],
        chosen: Sequence[str],
    ) -> None:
        strong, distance = market["strong"], market["distance_pct"]
        if fresh:
            body = text.start_text([NAMES[k] for k in chosen], strong, distance)
            await drepo.queue_message(session, f"modes:start:{mo.MODES_VERSION}", "decision", body)
        elif before is not None and before != strong:
            await drepo.queue_message(
                session, f"modes:market:{day}", "decision", text.market_text(strong, distance)
            )

    # ------------------------------------------------------------------------------------------ candles
    @staticmethod
    def _costs(run: _Run, market: str) -> ExecutionRules:
        r = run.risk
        if market == "futures":
            return rec.costs_for(
                market, float(r.futures_fee_rate_pct), float(r.futures_maker_fee_pct), float(r.slippage_bps)
            )
        return rec.costs_for(market, float(r.fee_rate_pct), None, float(r.slippage_bps))

    @staticmethod
    async def _bars(
        session: AsyncSession,
        market: str,
        symbol: str,
        tf: Timeframe,
        limit: int,
        start: int | None,
        end: int | None,
    ) -> Bars:
        load = frepo.closed_candles if market == "futures" else repo.get_closed_candles
        return Bars.from_candles(tf, await load(session, symbol, tf, limit=limit, start_ms=start, end_ms=end))

    async def _daily(self, session: AsyncSession, market: str, symbol: str, limit: int) -> Bars:
        return await self._bars(session, market, symbol, Timeframe.D1, limit, None, None)

    # ----------------------------------------------------------------------------------- running trades
    async def _follow(
        self, session: AsyncSession, run: _Run, m: mo.Mode, t: ModeTrade, costs: ExecutionRules
    ) -> None:
        signal, first = _ms(t.signal_at), _ms(t.first_at)
        if m.term == "days":
            b = await self._bars(session, m.market, t.symbol, Timeframe.M15, 1000, first, run.bar)
            key = m.strategies[0]
            if t.order_until is not None:
                got = pp.follow_order(b, key, signal, first, _ms(t.order_until), t.price, t.atr, costs)
            else:
                got = pp.follow_days(b, key, signal, first, t.price, t.atr, costs, m.side)
            if m.market == "futures" and got.state == "closed":
                paid = await self._funding(run, t.symbol, got)
                if paid is None:
                    return  # Binance Futures is unreachable: closed with the next candle
                got = pp.follow_days(b, key, signal, first, t.price, t.atr, costs, m.side, paid)
        elif m.term == "trend":
            days = (run.bar - signal) // DAY_MS + tr.WARMUP_DAYS + 5
            d1 = await self._daily(session, m.market, t.symbol, max(days, DAILY_BARS))
            if not len(d1):
                return
            newest = int(d1.open_time[-1]) + DAY_MS
            b = await self._bars(session, m.market, t.symbol, Timeframe.M15, 1000, newest, run.bar)
            side = 1 if t.side == "long" else -1
            entered = self._entered(t, side, costs)
            got = pp.follow_trend(d1, b, signal, first, t.atr, side, m.trend, costs, entered)
            if got.state == "closed":
                paid = await self._funding(run, t.symbol, got)
                if paid is None:
                    return  # Binance Futures is unreachable: closed with the next candle
                got = pp.follow_trend(d1, b, signal, first, t.atr, side, m.trend, costs, entered, paid)
            if not len(b):
                b = d1
        else:
            days = (run.bar - signal) // DAY_MS + mo.HORIZONS[-1] + 5
            d1 = await self._daily(session, m.market, t.symbol, max(days, DAILY_BARS))
            btc = await self._daily(session, m.market, BTC, max(days, 0) + mo.MARKET_DAYS + 5)
            if not len(btc):
                return
            d1 = d1.until(int(btc.close_time[-1]))  # a day is judged only when BTC's candle is there too
            newest = int(d1.open_time[-1]) + DAY_MS if len(d1) else first
            b = await self._bars(session, m.market, t.symbol, Timeframe.M15, 1000, newest, run.bar)
            entered = self._entered(t, 1, costs)
            got = pp.follow_weeks(d1, b, signal, first, t.atr, mo.Market.of(btc), costs, entered)
            if not len(b):
                b = d1
        if len(b):
            last = int(b.open_time[-1]) + b.timeframe.milliseconds
            got = pp.stopped_trading(got, float(b.close[-1]), last, run.bar + BAR_MS)
        await self._store(session, run, m, t, got, float(b.close[-1]) if len(b) else None)

    @staticmethod
    def _entered(t: ModeTrade, side: int, costs: ExecutionRules) -> tuple[int, float] | None:
        """When a trade was entered, and the market price it paid for: without spread and slippage."""
        if t.entry_at is None or t.entry_price is None:
            return None
        return _ms(t.entry_at), t.entry_price / (1 + side * costs.market_cost)

    async def _funding(self, run: _Run, symbol: str, t: pp.Trade) -> Funding | None:
        assert t.entry_ms is not None and t.exit_ms is not None
        try:
            rows = await self.engine.futures.funding_history(symbol, t.entry_ms + 1, t.exit_ms)
        except FuturesError as exc:
            run.summary["futures_error"] = str(exc)
            return None
        rows = [r for r in rows if t.entry_ms < r.time <= t.exit_ms]
        return Funding(
            np.array([r.time for r in rows], dtype=np.int64),
            np.array([r.rate for r in rows], dtype=np.float64),
        )

    async def _store(
        self,
        session: AsyncSession,
        run: _Run,
        m: mo.Mode,
        t: ModeTrade,
        got: pp.Trade,
        price: float | None,
    ) -> None:
        """Write how far the trade has come and queue a message for what is new."""
        hits, only_order = list(t.hits), t.only_order
        t.state, t.result, t.exit_reason = got.state, got.result, got.reason
        t.stop = got.stop if got.stop is not None else t.stop
        t.targets, t.hits = got.targets, got.hits
        t.marks = [[ms, round(x, 6)] for ms, x in got.marks]
        if got.entry_ms is not None and t.entry_at is None:
            t.entry_at, t.entry_price = ms_to_datetime(got.entry_ms), got.entry
        if got.stop_distance is not None:
            t.stop_distance = got.stop_distance
        if got.exit_ms is not None:
            t.exit_at, t.exit_price = ms_to_datetime(got.exit_ms), got.exit
        await session.flush()
        if t.state in ("closed", "missed"):
            run.summary["closed"] += 1
        if not t.taken or t.id in self._followed:
            return  # the owner's own position gets its own messages, from their entry (decision/linked.py)

        async def tell(step: str, body: str, kind: str = "exit") -> None:
            if m.key in mo.TRIALS:
                kind = "trial"
            await drepo.queue_message(
                session, f"mode:{t.id}:{step}", kind, body, market=t.market, symbol=t.symbol
            )

        if t.only_order:
            return  # the next morning's list says which orders to cancel
        if only_order and t.state == "open" and t.entry_at is not None:
            until = t.entry_at + timedelta(minutes=15 * dr.ENTRY_BARS)
            close_by = t.entry_at + timedelta(hours=dr.TREND_PLAN.max_hold_hours)
            body = text.order_hit_text(t, m.term, price=price, until=until, close_by=close_by)
            await tell("hit", body, "signal")
        if t.state == "missed":
            await tell("ended", text.missed_text(t, m.term, got.reason))
            return
        if t.state == "closed":
            await tell("ended", text.closed_text(t, m.term))
            return
        for label in (h for h in t.hits if h not in hits):
            await tell(label, text.target_text(t, m.term, label))

    # --------------------------------------------------------------------------------------- new trades
    async def _coins(self, session: AsyncSession, m: mo.Mode, when: int) -> dict[str, Bars]:
        """Daily candles of the coins that count this month: the most traded ones by the 30 days before it."""
        if m.term == "trend":
            for x in tr.COINS:
                if (m.market, x) not in self._days_of:
                    self._days_of[m.market, x] = await self._daily(session, m.market, x, DAILY_BARS)
            return {x: self._days_of[m.market, x] for x in tr.COINS}
        s = self.settings
        spot = m.market == "spot"
        symbols = (
            await mrepo.followed_pairs(session) if spot else [c.symbol for c in await frepo.universe(session)]
        )
        if BTC not in symbols:
            symbols.append(BTC)
        for x in symbols:
            if (m.market, x) not in self._days_of:
                self._days_of[m.market, x] = await self._daily(session, m.market, x, DAILY_BARS)
        daily = {x: self._days_of[m.market, x] for x in symbols}
        excluded = {f"{b.upper()}USDT" for b in s.universe_excluded_base_assets}
        daily = {x: b for x, b in daily.items() if len(b) and x not in excluded}
        size = s.universe_size if spot else s.futures_universe_size
        found = places(
            daily,
            month_starts(when, when + 1)[0],
            when + 1,
            size=size,
            min_volume=s.universe_min_quote_volume if spot else s.futures_min_quote_volume,
            min_days=s.universe_min_history_days if spot else s.futures_min_history_days,
        )
        chosen = largest(found, m.coins or size)
        at = np.array([when], dtype=np.int64)
        return {x: daily[x] for x, spans in chosen.items() if in_spans(at, spans)[0]}

    async def _decide(
        self,
        session: AsyncSession,
        run: _Run,
        m: mo.Mode,
        state: ModeState,
        at: int,
        now: int,
        report: SetupRecord,
        costs: ExecutionRules,
    ) -> int:
        day = at // DAY_MS * DAY_MS
        coins = await self._coins(session, m, at)
        # a trial leaves out what its mode still holds as well; the modes do not look at the trials
        same = (m.key, *siblings(m.of or "")) if m.key in mo.TRIALS else siblings(m.key)
        busy = {t.symbol for k in same for t in await mrepo.running(session, k)}
        if m.orders:  # a coin that has an order for the hour that has just closed is bought by the order
            placed = ms_to_datetime((at - 1) // DAY_MS * DAY_MS)
            busy |= {t.symbol for t in await mrepo.orders(session, m.key, placed)}
        late = [x for x, b in coins.items() if int(b.open_time[-1]) != day - DAY_MS]
        ready = {x: b for x, b in coins.items() if x not in busy and x not in late}
        if m.term == "trend":
            found = self._trend(m, ready, await mrepo.last_closed(session, m.key, mo.MODES_VERSION))
        elif m.term == "weeks":
            found = self._weeks(ready)
        else:
            found = await self._days(session, m, ready, at)
        if late:
            state.note = f"{len(late)} koin dilewati karena candle hariannya telat."
        held = await self._held(session, m)
        on_spot = await self._on_spot(session, m)
        unproven = mo.runs_unproven(m.key, report.details)
        until = ms_to_datetime(at + dr.ENTRY_BARS * BAR_MS) if m.term == "days" else None
        close_by = until + timedelta(hours=dr.TREND_PLAN.max_hold_hours) if until is not None else None
        new = 0
        for c in sorted(found, key=lambda c: (-c.volume, c.symbol)):
            first = self._levels(m, c, at, now, costs)
            if first.state == "missed" or first.stop is None or first.stop_distance is None:
                continue
            value, worth = pp.position_value(held, first.stop_distance, m.risk)
            row = ModeTrade(
                mode=m.key,
                version=mo.MODES_VERSION,
                market=m.market,
                symbol=c.symbol,
                side="long" if (c.side or m.side) > 0 else "short",
                state="waiting",
                taken=value > 0,
                signal_at=ms_to_datetime(at),
                first_at=ms_to_datetime(now),
                price=c.price,
                atr=c.atr,
                value=value,
                share=value / worth if worth > 0 else 0.0,
                stop_distance=first.stop_distance,
                stop=first.stop,
                targets=first.targets,
                hits=[],
                marks=[],
                potential=pp.potential_for(report.details, first.stop_distance),
            )
            session.add(row)
            await session.flush()
            if not row.taken:
                continue
            held.append(pp.Held(value, 0.0, True))
            new += 1
            body = (
                text.same_text(row, m.term)
                if c.symbol in on_spot
                else text.signal_text(
                    row,
                    m.term,
                    until=until,
                    close_by=close_by,
                    usual=report.details.get("average_pct"),
                    won=report.details.get("win_rate") if unproven else None,
                )
            )
            kind = "trial" if m.key in mo.TRIALS else "signal"
            await drepo.queue_message(
                session, f"mode:{row.id}:new", kind, body, market=m.market, symbol=c.symbol
            )
        return new

    @staticmethod
    async def _held(session: AsyncSession, m: mo.Mode) -> list[pp.Held]:
        """What the mode's account holds or has held. A waiting order keeps its place and money."""
        mine = [t for t in await mrepo.trades(session, mo.MODES_VERSION, [m.key]) if t.state != "missed"]
        return [pp.Held(t.value, t.result or 0.0, t.state != "closed") for t in mine if t.taken]

    async def _list_orders(
        self,
        session: AsyncSession,
        run: _Run,
        m: mo.Mode,
        state: ModeState,
        day: int,
        now: int,
        report: SetupRecord,
        costs: ExecutionRules,
    ) -> None:
        """The buy orders for the day that starts at ``day``, and which of the last list to cancel. Tried
        again with the next 15m candle while BTC's candles are not there yet."""
        btc_d1 = await self._daily(session, m.market, BTC, DAILY_BARS)
        market = mo.market_now(btc_d1) if len(btc_d1) and int(btc_d1.open_time[-1]) == day - DAY_MS else None
        btc = (await self.engine._frames(session, BTC))[Timeframe.H4]
        if market is None or not len(btc) or int(btc.close_time[-1]) < day - 1:
            return
        placed: list[ModeTrade] = []
        prices: dict[str, float] = {}
        if not m.market_filter or market["strong"] == (m.regime > 0):
            coins = await self._coins(session, m, day)
            busy = {t.symbol for k in siblings(m.key) for t in await mrepo.running(session, k)}
            found: list[_Candidate] = []
            for symbol, b in coins.items():
                if symbol in busy or int(b.open_time[-1]) != day - DAY_MS:
                    continue
                mornings = mo.Mornings.of(b, btc)
                newest = await self._bars(session, m.market, symbol, Timeframe.M15, 1, None, run.bar)
                level = float(mornings.level[-1])
                if not mornings.ok[-1] or not len(newest) or float(newest.close[-1]) > level:
                    continue
                prices[symbol] = float(newest.close[-1])
                volume = float(b.close[-1] * b.volume[-1])
                found.append(_Candidate(symbol, level, float(mornings.atr[-1]), volume))
            held = await self._held(session, m)
            nothing = rec.quarter_hours(Bars.from_candles(Timeframe.H1, []))
            until = day + DAY_MS
            for c in sorted(found, key=lambda c: (-c.volume, c.symbol)):
                first = pp.follow_order(nothing, m.strategies[0], day, now, until, c.price, c.atr, costs)
                if first.state == "missed" or first.stop is None or first.stop_distance is None:
                    continue
                value, worth = pp.position_value(held, first.stop_distance)
                row = ModeTrade(
                    mode=m.key,
                    version=mo.MODES_VERSION,
                    market=m.market,
                    symbol=c.symbol,
                    side="long",
                    state="waiting",
                    taken=value > 0,
                    signal_at=ms_to_datetime(day),
                    first_at=ms_to_datetime(now),
                    order_until=ms_to_datetime(until),
                    price=c.price,
                    atr=c.atr,
                    value=value,
                    share=value / worth if worth > 0 else 0.0,
                    stop_distance=first.stop_distance,
                    stop=first.stop,
                    targets=first.targets,
                    hits=[],
                    marks=[],
                    potential=pp.potential_for(report.details, first.stop_distance),
                )
                session.add(row)
                if row.taken:
                    held.append(pp.Held(value, 0.0, True))
                    placed.append(row)
        before = await mrepo.orders(session, m.key, state.listed_at) if state.listed_at else []
        waited = {t.symbol: t.price for t in before if t.taken and t.only_order}
        state.listed_at = ms_to_datetime(day)
        await session.flush()
        gone = sorted(set(waited) - {t.symbol for t in placed})
        if placed or gone:
            same = {t.symbol for t in placed if abs(waited.get(t.symbol, 0.0) / t.price - 1) < 1e-9}
            body = text.orders_text(placed, prices, same, gone, strong=market["strong"])
            await drepo.queue_message(session, f"modes:orders:{m.key}:{day}", "signal", body, market=m.market)
        log.info("modes.orders", extra=ctx(mode=m.key, placed=len(placed), cancelled=len(gone)))

    async def _on_spot(self, session: AsyncSession, m: mo.Mode) -> set[str]:
        """Coins whose short-term Spot trade is running: a futures long on them is the same trade again."""
        if m.market != "futures" or m.side < 0 or m.term == "trend":
            return set()
        spot = (*PAPER_GROUPS[0], mo.TRIALS[0]) if m.key in mo.TRIALS else PAPER_GROUPS[0]
        return {
            t.symbol for k in spot for t in await mrepo.running(session, k) if t.taken and not t.only_order
        }

    @staticmethod
    def _levels(m: mo.Mode, c: _Candidate, at: int, now: int, costs: ExecutionRules) -> pp.Trade:
        """Stop and targets at the signal's price."""
        if m.term == "days":
            nothing = rec.quarter_hours(Bars.from_candles(Timeframe.H1, []))
            return pp.follow_days(nothing, m.strategies[0], at, now, c.price, c.atr, costs, m.side)
        stop = (
            tr.stop_of(c.price, c.atr, c.side) if m.term == "trend" else c.price - mo.WEEKS_STOP_ATR * c.atr
        )
        distance = abs(1 - stop / c.price)
        ok = mo.MIN_STOP < distance < mo.MAX_STOP
        return pp.Trade("waiting" if ok else "missed", stop=stop, stop_distance=distance)

    @staticmethod
    def _weeks(coins: dict[str, Bars]) -> list[_Candidate]:
        out = []
        for symbol, b in coins.items():
            atr = ind.atr(b.high, b.low, b.close, 14)
            if len(b) > mo.HORIZONS[-1] and mo.horizons_up(b.close)[-1] == 1.0 and np.isfinite(atr[-1]):
                close = float(b.close[-1])
                out.append(_Candidate(symbol, close, float(atr[-1]), close * float(b.volume[-1])))
        return out

    @staticmethod
    def _trend(m: mo.Mode, coins: dict[str, Bars], last: dict[str, ModeTrade]) -> list[_Candidate]:
        """BTC and ETH where all averages have come to agree, except on the side of a stop they have agreed on
        since."""
        out = []
        for symbol, b in coins.items():
            atr = ind.atr(b.high, b.low, b.close, 14)
            if not len(b) or not np.isfinite(atr[-1]):
                continue
            vote = tr.votes(b.close, m.trend.days)
            side = tr.wanted(int(vote[-1]), 0, m.trend)
            if not side or tr.agreed_days(vote, m.trend)[-1] > tr.JOIN_DAYS:
                continue
            t = last.get(symbol)
            if (
                t is not None
                and t.exit_at is not None
                and (t.exit_reason, t.side) == ("stop", mo.SIDE_WORD[side])
                and tr.held_back(b, m.trend, side, _ms(t.exit_at))
            ):
                continue
            close = float(b.close[-1])
            out.append(_Candidate(symbol, close, float(atr[-1]), close * float(b.volume[-1]), side))
        return out

    async def _days(
        self, session: AsyncSession, m: mo.Mode, coins: dict[str, Bars], at: int
    ) -> list[_Candidate]:
        load = self.engine._futures_frames if m.market == "futures" else self.engine._frames
        btc = await load(session, BTC)
        out = []
        for symbol, b in coins.items():
            frames = btc
            if symbol != BTC:
                frames = {Timeframe.D1: b}
                for tf, limit in RECENT.items():
                    frames[tf] = await self._bars(session, m.market, symbol, tf, limit, None, None)
            hit = np.flatnonzero(frames[Timeframe.M15].open_time == at - BAR_MS)
            newest = frames[Timeframe.H1].close_time
            if not len(hit) or not len(newest) or int(newest[-1]) < at - 1:
                continue
            i = int(hit[0])
            found = await asyncio.to_thread(self._setup, m.strategies, frames, btc, i)
            if found is not None:
                price, atr = found
                out.append(_Candidate(symbol, price, atr, float(b.close[-1] * b.volume[-1])))
        return out

    @staticmethod
    def _setup(
        keys: Sequence[str], frames: dict[Timeframe, Bars], btc: dict[Timeframe, Bars], i: int
    ) -> tuple[float, float] | None:
        """Price and ATR when one of the strategies fired on 15m candle ``i``."""
        for key in keys:
            s = any_strategy(key).evaluate(frames, btc)
            atr = float(s.features["atr"][i])
            if bool(s.entry[i]) and atr > 0:
                return float(frames[Timeframe.M15].close[i]), atr
        return None
