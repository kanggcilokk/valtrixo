"""The modes that passed their history test, live on PAPER (docs/TRADING_MODES.md).

Runs in the signal engine's transaction for every closed 15m candle, after the decision engine and apart from
it: other tables, other messages, no influence on its signals. Per mode:

1. follow the running trades on the newest candles (``decision.paper``);
2. once a day, when the daily candles have closed (00:00 UTC, 07:00 WIB), decide on new ones by the rules of
   the history test: the same coins, the same market filter, the same limits of the account.

It never places an order and never touches the portfolio or the journal. Spot modes read Spot candles, the
futures mode the contracts' own. An error in one mode undoes that mode's step only and is tried again with
the next candle.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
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
# in this order: a futures signal refers to the Spot signal of the same coin
PAPER_MODES = ("spot_days", "futures_days_long", "spot_weeks", "futures_days_fade")
NAMES = {
    "spot_days": "Spot jangka pendek",
    "futures_days_long": "Futures LONG jangka pendek",
    "spot_weeks": "Spot jangka panjang",
    "futures_days_fade": "Futures SHORT jangka pendek",
}
# how long after the daily close a decision still makes sense; later, the next day decides
LATE_MS = {"days": 3 * HOUR_MS, "weeks": HOUR_MS}
DAILY_BARS = 300


def selected() -> list[mo.Mode]:
    by_key = {m.key: m for m in mo.MODES}
    return [by_key[k] for k in PAPER_MODES]


def _ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


@dataclass(slots=True)
class _Candidate:
    symbol: str
    price: float
    atr: float
    volume: float


class ModesPaper:
    def __init__(self, settings: Settings, engine: SignalEngine) -> None:
        self.settings = settings
        self.engine = engine

    async def run(self, session: AsyncSession, run: _Run) -> None:
        summary: dict[str, Any] = {}
        run.summary["modes"] = summary
        reports = await mrepo.passed_reports(session, mo.MODES_VERSION)
        states = await mrepo.states(session)
        for m in selected():
            if m.market == "futures" and not self.settings.futures_enabled:
                continue
            try:
                async with session.begin_nested():
                    summary[m.key] = await self._mode(session, run, m, reports, states)
            except Exception as exc:  # the decision engine's work in this transaction is kept
                summary[m.key] = {"error": f"{type(exc).__name__}: {exc}"}
                log.exception("modes.failed", extra=ctx(mode=m.key))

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
        if report is None:
            return {"waiting": "belum lolos uji histori"}
        now = run.bar + BAR_MS
        day = now // DAY_MS * DAY_MS
        state = states.get(m.key)
        if state is not None and state.version == mo.MODES_VERSION and _ms(state.day) >= day:
            return {"day": day, "strong": state.strong}
        late = now - day
        btc = await self._daily(session, m.market, BTC, DAILY_BARS)
        known = len(btc) and int(btc.open_time[-1]) == day - DAY_MS
        market = mo.market_now(btc) if known else None
        if market is None and (late <= LATE_MS[m.term] or state is None):
            return {"waiting": "candle harian BTC belum lengkap"}
        fresh = state is None or state.version != mo.MODES_VERSION
        before = None if fresh or state is None else state.strong
        if state is None:
            state = ModeState(mode=m.key, version=mo.MODES_VERSION, day=ms_to_datetime(day))
            session.add(state)
        if fresh:
            state.version, state.started_at = mo.MODES_VERSION, ms_to_datetime(now)
        state.day, state.note = ms_to_datetime(day), None
        if market is None:
            state.note = "Data harian telat, hari ini dilewati."
            return {"day": day, "skipped": state.note}
        state.strong, state.distance_pct = market["strong"], market["distance_pct"]
        state.since = ms_to_datetime(market["since"])
        await session.flush()
        if m.key == self._passed(reports)[0].key:  # once, not per mode
            await self._market_message(session, day, before, fresh, market, reports)
        elif fresh and any(s.version == mo.MODES_VERSION for k, s in states.items() if k != m.key):
            await drepo.queue_message(  # it passed its test after the others had started
                session, f"modes:start:{mo.MODES_VERSION}:{m.key}", "decision", text.joined_text(NAMES[m.key])
            )
        new = 0
        if late > LATE_MS[m.term]:
            state.note = (
                "Mulai dihitung dari candle harian berikutnya."
                if fresh
                else "Worker telat jalan, hari ini dilewati."
            )
        elif not m.market_filter or market["strong"] == (m.regime > 0):
            new = await self._decide(session, run, m, state, btc, day, now, report, costs)
        run.summary["new_signals"] += new
        log.info("modes.decided", extra=ctx(mode=m.key, day=day, strong=state.strong, new=new))
        return {"day": day, "strong": state.strong, "new": new}

    def _passed(self, reports: dict[str, SetupRecord]) -> list[mo.Mode]:
        return [
            m
            for m in selected()
            if mo.row_key(m) in reports and (m.market == "spot" or self.settings.futures_enabled)
        ]

    async def _market_message(
        self,
        session: AsyncSession,
        day: int,
        before: bool | None,
        fresh: bool,
        market: dict[str, Any],
        reports: dict[str, SetupRecord],
    ) -> None:
        strong, distance = market["strong"], market["distance_pct"]
        if fresh:
            names = [NAMES[m.key] for m in self._passed(reports)]
            body = text.start_text(names, strong, distance)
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
            got = pp.follow_days(b, key, signal, first, t.price, t.atr, costs, m.side)
            if m.market == "futures" and got.state == "closed":
                paid = await self._funding(run, t.symbol, got)
                if paid is None:
                    return  # Binance Futures is unreachable: closed with the next candle
                got = pp.follow_days(b, key, signal, first, t.price, t.atr, costs, m.side, paid)
        else:
            days = (run.bar - signal) // DAY_MS + mo.HORIZONS[-1] + 5
            d1 = await self._daily(session, m.market, t.symbol, max(days, DAILY_BARS))
            btc = await self._daily(session, m.market, BTC, max(days, 0) + mo.MARKET_DAYS + 5)
            if not len(btc):
                return
            d1 = d1.until(int(btc.close_time[-1]))  # a day is judged only when BTC's candle is there too
            newest = int(d1.open_time[-1]) + DAY_MS if len(d1) else first
            b = await self._bars(session, m.market, t.symbol, Timeframe.M15, 1000, newest, run.bar)
            entered = None
            if t.entry_at is not None and t.entry_price is not None:
                entered = (_ms(t.entry_at), t.entry_price / (1 + costs.market_cost))
            got = pp.follow_weeks(d1, b, signal, first, t.atr, mo.Market.of(btc), costs, entered)
            if not len(b):
                b = d1
        if len(b):
            last = int(b.open_time[-1]) + b.timeframe.milliseconds
            got = pp.stopped_trading(got, float(b.close[-1]), last, run.bar + BAR_MS)
        await self._store(session, run, m, t, got)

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

    async def _store(self, session: AsyncSession, run: _Run, m: mo.Mode, t: ModeTrade, got: pp.Trade) -> None:
        """Write how far the trade has come and queue a message for what is new."""
        hits = list(t.hits)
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
        if not t.taken:
            return

        async def tell(step: str, body: str) -> None:
            await drepo.queue_message(
                session, f"mode:{t.id}:{step}", "exit", body, market=t.market, symbol=t.symbol
            )

        if t.state == "missed":
            await tell("ended", text.missed_text(t, m.term, got.reason))
            return
        if t.state == "closed":
            await tell("ended", text.closed_text(t, m.term))
            return
        for label in (h for h in t.hits if h not in hits):
            await tell(label, text.target_text(t, m.term, label))

    # --------------------------------------------------------------------------------------- new trades
    async def _coins(self, session: AsyncSession, m: mo.Mode, day: int) -> dict[str, Bars]:
        """Daily candles of the coins that count this month: the most traded ones by the 30 days before it."""
        s = self.settings
        spot = m.market == "spot"
        symbols = (
            await mrepo.followed_pairs(session) if spot else [c.symbol for c in await frepo.universe(session)]
        )
        if BTC not in symbols:
            symbols.append(BTC)
        daily = {x: await self._daily(session, m.market, x, DAILY_BARS) for x in symbols}
        excluded = {f"{b.upper()}USDT" for b in s.universe_excluded_base_assets}
        daily = {x: b for x, b in daily.items() if len(b) and x not in excluded}
        size = s.universe_size if spot else s.futures_universe_size
        found = places(
            daily,
            month_starts(day, day + 1)[0],
            day + 1,
            size=size,
            min_volume=s.universe_min_quote_volume if spot else s.futures_min_quote_volume,
            min_days=s.universe_min_history_days if spot else s.futures_min_history_days,
        )
        chosen = largest(found, m.coins or size)
        at = np.array([day], dtype=np.int64)
        return {x: daily[x] for x, spans in chosen.items() if in_spans(at, spans)[0]}

    async def _decide(
        self,
        session: AsyncSession,
        run: _Run,
        m: mo.Mode,
        state: ModeState,
        btc_d1: Bars,
        day: int,
        now: int,
        report: SetupRecord,
        costs: ExecutionRules,
    ) -> int:
        coins = await self._coins(session, m, day)
        busy = {t.symbol for t in await mrepo.running(session, m.key)}
        late = [x for x, b in coins.items() if int(b.open_time[-1]) != day - DAY_MS]
        ready = {x: b for x, b in coins.items() if x not in busy and x not in late}
        found = self._weeks(ready) if m.term == "weeks" else await self._days(session, m, ready, day)
        if late:
            state.note = f"{len(late)} koin dilewati karena candle hariannya telat."
        mine = [t for t in await mrepo.trades(session, mo.MODES_VERSION, [m.key]) if t.state != "missed"]
        held = [pp.Held(t.value, t.result or 0.0, t.state != "closed") for t in mine if t.taken]
        spot_today = await self._spot_today(session, m, day)
        until = ms_to_datetime(day + dr.ENTRY_BARS * BAR_MS) if m.term == "days" else None
        close_by = until + timedelta(hours=dr.TREND_PLAN.max_hold_hours) if until is not None else None
        new = 0
        for c in sorted(found, key=lambda c: (-c.volume, c.symbol)):
            first = self._levels(m, c, day, now, costs)
            if first.state == "missed" or first.stop is None or first.stop_distance is None:
                continue
            value, worth = pp.position_value(held, first.stop_distance)
            row = ModeTrade(
                mode=m.key,
                version=mo.MODES_VERSION,
                market=m.market,
                symbol=c.symbol,
                side="long" if m.side > 0 else "short",
                state="waiting",
                taken=value > 0,
                signal_at=ms_to_datetime(day),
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
                if c.symbol in spot_today
                else text.signal_text(row, m.term, until=until, close_by=close_by)
            )
            await drepo.queue_message(
                session, f"mode:{row.id}:new", "signal", body, market=m.market, symbol=c.symbol
            )
        return new

    async def _spot_today(self, session: AsyncSession, m: mo.Mode, day: int) -> set[str]:
        if m.market != "futures" or m.side < 0:
            return set()
        rows = await mrepo.trades(session, mo.MODES_VERSION, ["spot_days"])
        return {t.symbol for t in rows if t.taken and _ms(t.signal_at) == day}

    @staticmethod
    def _levels(m: mo.Mode, c: _Candidate, day: int, now: int, costs: ExecutionRules) -> pp.Trade:
        """Stop and targets at the signal's price."""
        if m.term == "days":
            nothing = rec.quarter_hours(Bars.from_candles(Timeframe.H1, []))
            return pp.follow_days(nothing, m.strategies[0], day, now, c.price, c.atr, costs, m.side)
        stop = c.price - mo.WEEKS_STOP_ATR * c.atr
        distance = 1 - stop / c.price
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

    async def _days(
        self, session: AsyncSession, m: mo.Mode, coins: dict[str, Bars], day: int
    ) -> list[_Candidate]:
        load = self.engine._futures_frames if m.market == "futures" else self.engine._frames
        btc = await load(session, BTC)
        out = []
        for symbol, b in coins.items():
            frames = btc if symbol == BTC else await load(session, symbol)
            at = np.flatnonzero(frames[Timeframe.M15].open_time == day - BAR_MS)
            if not len(at):
                continue
            i = int(at[0])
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
