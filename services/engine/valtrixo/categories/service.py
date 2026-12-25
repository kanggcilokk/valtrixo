"""The category step: after every cycle of the opportunity tracker, in the same process.

1. Gives every opportunity that the tracker has just written a category (``categories.rules``), with reasons.
2. Tells the owner of a new OPPORTUNITY or HIGH CONVICTION, when it is fresh, liquid, sized and within the
   Risk Engine's limits. A setup that already went out as a PAPER or live signal gets no second message,
   except the one that says that it has become HIGH CONVICTION.
3. Tells what became of those: entry, targets, the end, and when the market no longer suits the strategy.
4. At 07:00 and 19:00 WIB, the watchlist.

Everything is one transaction, messages included, and each message has a fingerprint that can exist only
once. A step that fails leaves nothing behind and is tried again. The tracker's own cycle is over by then and
is not undone.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.backtest.positions import ExecutionRules, entry_price
from valtrixo.categories import messages as say
from valtrixo.categories import rules as cr
from valtrixo.categories.watch import Near, near
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import MINUTE_MS, ms_to_datetime
from valtrixo.db import category_repo as crepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    Asset,
    FuturesSymbol,
    MarketRegime,
    Opportunity,
    OpportunityCategory,
    RiskSettings,
    StrategyPermit,
)
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision.paper_service import DAILY_BARS, PAPER_GROUPS, selected, usable_reports
from valtrixo.decision.progress import progress
from valtrixo.forecast.history import BTC
from valtrixo.market.binance_futures import Premium
from valtrixo.opportunity import detect, gates
from valtrixo.paper.live import SignalEngine, _Run
from valtrixo.risk import limits as rl
from valtrixo.risk.engine import FAILED, load_book
from valtrixo.risk.sizing import PortfolioState
from valtrixo.signals.strategies import any_strategy

if TYPE_CHECKING:
    from valtrixo.opportunity.service import OpportunityTracker

log = logging.getLogger("valtrixo.categories")
LATE_MS = 90 * MINUTE_MS  # an opportunity older than this is not told any more
GROUP = 3  # more than this in one direction at once become one message
LIST_HOURS = (0, 12)  # UTC: 07:00 and 19:00 WIB
ENTRY = timedelta(milliseconds=dr.ENTRY_BARS * rec.M15)
RECENT = "recent"
Reason = dict[str, Any]
Permits = dict[tuple[str, str], dict[tuple[str, str], StrategyPermit]]


class _Sizing:
    """The position calculator of live signals."""

    size = SignalEngine._sizing


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _why(code: str, text: str) -> Reason:
    return {"code": code, "text": text}


@dataclass(slots=True)
class _Known:
    """What the step knows, read once."""

    now: datetime
    until: datetime
    permits: Permits  # not older than ``rules.MAX_AGE``
    regimes: dict[str, MarketRegime]
    risk: RiskSettings
    state: PortfolioState
    costs: dict[str, ExecutionRules]
    ready: set[str] | None = None  # PAPER modes that meet every condition for real money; None: not asked yet
    book: rl.Book | None = None
    book_failed: bool = False
    counts: Counter[str] = field(default_factory=Counter)

    def tested(self, market: str) -> bool:
        """Whether the regime test of this market is recent. The two are measured one after the other, and one
        of them may have failed."""
        return any(m == market for m, _key in self.permits)


@dataclass(slots=True)
class _Judged:
    row: OpportunityCategory
    o: Opportunity
    proof: cr.Proof | None = None
    card: say.Card | None = None

    @property
    def from_paper(self) -> bool:
        """Whether the PAPER mode that its evidence is about took it, and so has told it already."""
        return any(
            r.get("kind") == "mode_trade" and f"mode:{r.get('mode')}" == self.row.key for r in self.o.refs
        )

    @property
    def rank(self) -> tuple[int, float, int]:
        rank = self.proof.rank if self.proof is not None else (0, 0.0)
        return *rank, -self.o.id


def reject_text(p: cr.Proof) -> str:
    """Why the evidence does not allow a category."""
    if p.why == "not_tested":
        return "Strategi ini belum diuji di kondisi pasar sekarang."
    a, b = p.cells
    if p.why == "volatile":
        return "Pasar sedang bergejolak, dan strategi ini belum terbukti untung di kondisi itu."
    if p.why == "not_proven":
        words = f"{say.REGIME[a.regime]} atau {say.REGIME[b.regime]}"
        return f"Strategi ini belum untung dengan meyakinkan saat pasar {words}."
    worst = min(a, b, key=lambda c: c.mean_r if c.mean_r is not None else -9.0)
    average = f"rata-rata {worst.mean_r:+.2f}R" if worst.mean_r is not None else "belum ada tradenya"
    return f"Strategi ini tidak untung saat pasar {say.REGIME[worst.regime]} ({average})."


def name_of(o: Opportunity) -> str:
    if o.kind == "plan":
        return any_strategy(o.strategy).spec.name
    return "jangka panjang" if o.kind == "weeks" else "ikut trend"


def permits_by_key(rows: Iterable[StrategyPermit]) -> Permits:
    out: Permits = {}
    for r in rows:
        out.setdefault((r.market, r.strategy_key), {})[r.kind, r.regime] = r
    return out


def proofs(permits: Permits, o: Opportunity, trend: str | None, volatility: str | None) -> list[cr.Proof]:
    """What the regime test says of a recorded setup, under every name it knows it by."""
    keys = cr.keys_of(o.market, o.strategy, cr.modes_met(o.refs, o.reasons))
    return [cr.prove(k, permits.get((o.market, k), {}), trend, volatility) for k in keys]


class CategoryStep:
    def __init__(
        self, settings: Settings, tracker: OpportunityTracker, *, clock: Callable[[], int] | None = None
    ) -> None:
        self.settings = settings
        self.tracker = tracker
        self.clock = clock or tracker.clock
        self._warned = False

    async def tick(self) -> dict[str, Any] | None:
        """Handles the tracker's newest cycle once. None when there was nothing to do."""
        async with self.tracker.reading() as session:
            if not await crepo.migrated(session):
                if not self._warned:
                    log.error("categories.not_migrated")
                self._warned = True
                return None
            until = await crepo.tracked_until(session)
            state = await crepo.state(session)
        if until is None or (state is not None and state.at is not None and state.at >= until):
            return None
        return await self.step(until)

    async def step(self, until: datetime) -> dict[str, Any] | None:
        """All of it for the closes up to ``until``."""
        watch: dict[tuple[str, str, str, str], tuple[Near, cr.Proof]] | None = None
        summary: dict[str, Any] = {}
        fresh = self.clock() - _ms(until) <= LATE_MS
        if until.hour in LIST_HOURS and until.minute == 0 and fresh:
            try:
                watch = await self._near(until)
            except Exception as exc:  # the rest does not depend on it
                log.exception("categories.watch_failed")
                summary["watch_error"] = f"{type(exc).__name__}: {exc}"[:200]
        async with self.tracker.writing() as session:
            await crepo.begin(session, until - timedelta(hours=1))
            state = await crepo.state(session, lock=True)
            assert state is not None
            if state.at is not None and state.at >= until:
                return None  # another process was faster
            k = await self._known(session, until)
            since = max(state.started_at, until - timedelta(days=4))
            await self._judge(session, k, await crepo.unjudged(session, since, until))
            await self._follow(session, k)
            if watch is not None:
                await self._list(session, k, watch)
            summary = {"until": until.isoformat(), **k.counts, **summary}
            state.at, state.details = until, summary
        log.info("categories.step", extra=ctx(**summary))
        return summary

    # ----------------------------------------------------------------------------------------- what is known
    async def _known(self, session: AsyncSession, until: datetime) -> _Known:
        now = ms_to_datetime(self.clock())
        rows = [
            r
            for r in await drepo.newest_permits(session, pm.VERSION, RECENT)
            if now - r.created_at <= cr.MAX_AGE
        ]
        risk = await trepo.active_risk_settings(session)
        return _Known(
            now=now,
            until=until,
            permits=permits_by_key(rows),
            regimes=await crepo.regimes_now(session, until),
            risk=risk,
            state=(await trepo.portfolio_state(session, now))[0],
            costs={
                m: rec.costs_for(
                    m,
                    float(risk.futures_fee_rate_pct if m == "futures" else risk.fee_rate_pct),
                    float(risk.futures_maker_fee_pct),
                    float(risk.slippage_bps),
                )
                for m in ("spot", "futures")
            },
        )

    async def _ready(self, session: AsyncSession, k: _Known) -> set[str]:
        if k.ready is None:
            found = await progress(session, self.settings, k.now)
            k.ready = {mo.row_key(p.mode) for p in found if p.active and p.ready}
        return k.ready

    # --------------------------------------------------------------------------------------------- new setups
    async def _judge(self, session: AsyncSession, k: _Known, found: Sequence[Opportunity]) -> None:
        judged = [await self._evidence(session, k, o) for o in found]
        session.add_all([j.row for j in judged])
        await session.flush()
        hopeful = [j for j in judged if j.row.category != cr.REJECTED]
        if hopeful:
            hopeful.sort(key=lambda j: j.rank, reverse=True)
            await self._quiet(session, hopeful)
            await self._send(
                session,
                k,
                [j for j in hopeful if j.row.quiet is None or (j.row.category == cr.HIGH and j.from_paper)],
            )
        for j in judged:
            k.counts[j.row.category] += 1

    async def _evidence(self, session: AsyncSession, k: _Known, o: Opportunity) -> _Judged:
        """The category that the evidence allows, before size and risk are looked at."""
        row = OpportunityCategory(
            opportunity_id=o.id,
            version=cr.VERSION,
            category=cr.REJECTED,
            current=cr.REJECTED,
            evidence={},
            reasons=[],
            following=False,
            judged_at=k.now,
        )
        if not o.complete:
            row.reasons = [_why("btc_against", gates.STRATEGY_BTC["text"])]
            return _Judged(row, o)
        if o.late or _ms(k.now) - _ms(o.signal_at) > LATE_MS:
            row.reasons = [_why("late", "Baru ketahuan setelah lewat, jadi harganya sudah basi.")]
            return _Judged(row, o)
        if not k.tested(o.market):
            text = "Uji strategi per kondisi pasar belum ada, atau sudah lebih dari 15 hari."
            row.reasons = [_why("test_old", text)]
            return _Judged(row, o)
        if o.regime_trend is None or o.regime_volatility is None:
            row.reasons = [_why("regime_unknown", "Kondisi pasarnya belum bisa ditentukan.")]
            return _Judged(row, o)
        all_ = proofs(k.permits, o, o.regime_trend, o.regime_volatility)
        best = cr.best(all_)
        if best is None:
            if any(r.get("by") == "paper" and r.get("mode") for r in o.reasons):
                text = "Syarat mode PAPER yang memakai strategi ini tidak terpenuhi."
                row.reasons = [_why("other_rule", text)]
            else:
                text = "Strategi ini tidak ikut diuji per kondisi pasar, jadi tidak ada buktinya."
                row.reasons = [_why("not_measured", text)]
            return _Judged(row, o)
        row.key, row.evidence = best.key, best.to_dict() | {"missing": list(best.missed)}
        if best.category == cr.REJECTED:
            row.reasons = [_why(best.why, reject_text(best))]
            return _Judged(row, o, best)
        category = best.category
        if category == cr.HIGH and best.key not in await self._ready(session, k):
            category = "opportunity"  # proven on history, not yet on PAPER
            row.evidence = row.evidence | {"missing": ["paper"]}
        row.category = row.current = category
        return _Judged(row, o, best)

    async def _quiet(self, session: AsyncSession, hopeful: Sequence[_Judged]) -> None:
        """Marks what the owner hears about already: as a PAPER or live signal, or through an earlier message
        about the same coin in the same direction."""
        ids = {r["id"] for j in hopeful for r in j.o.refs if r.get("kind") == "signal"}
        told = await crepo.told_signals(session, ids, self.settings.old_engine_messages_enabled)
        busy = {(o.symbol, o.side) for _c, o in await crepo.following(session)}
        busy |= {(t.symbol, t.side) for t in await crepo.paper_running(session, mo.TRIALS)}
        for j in hopeful:
            o = j.o
            if any(r.get("kind") == "mode_trade" for r in o.refs):
                j.row.quiet = "paper"
            elif any(r.get("kind") == "signal" and r["id"] in told for r in o.refs):
                j.row.quiet = "signal"
            elif o.kind != "plan":
                j.row.quiet = "paper"  # the daily rules are told by their PAPER mode only
            elif (o.symbol, o.side) in busy:
                j.row.quiet = "coin"
            else:
                busy.add((o.symbol, o.side))

    async def _send(self, session: AsyncSession, k: _Known, new: Sequence[_Judged]) -> None:
        """Sizes them, asks the Risk Engine, and queues the messages. The best evidence goes first, so that it
        gets what is left of a limit."""
        contracts = await crepo.contracts(session, {j.o.symbol for j in new if j.o.market == "futures"})
        assets = await orepo.assets(session, {j.o.symbol for j in new})
        ready: list[_Judged] = []
        for j in new:
            reasons = self._size(k, j, contracts, assets) or await self._risk(session, k, j)
            if not reasons:
                ready.append(j)
            elif j.row.quiet is None:
                j.row.category = j.row.current = cr.REJECTED
                j.row.reasons = reasons
            else:  # the PAPER signal stands; it only does not become more than that
                j.row.category = j.row.current = cr.OPPORTUNITY
                j.row.reasons = reasons
        for side in ("long", "short"):
            mine = [j for j in ready if j.o.side == side]
            many = [j for j in mine if j.row.category == cr.OPPORTUNITY]
            if len(many) > GROUP:
                body = say.group_text([j.card for j in many if j.card is not None])
                name = f"category:group:{side}:{_ms(k.until)}:new"
                await self._tell(session, k, name, "chance", body, many)
                mine = [j for j in mine if j not in many]
            for j in mine:
                assert j.card is not None
                kind = "high" if j.row.category == cr.HIGH else "chance"
                await self._tell(session, k, f"category:{j.o.id}:new", kind, say.new_text(j.card), [j])

    def _size(
        self, k: _Known, j: _Judged, contracts: dict[str, FuturesSymbol], assets: dict[str, Asset]
    ) -> list[Reason]:
        """Levels, liquidity and the size for the owner's settings. Returns what speaks against it."""
        o, facts = j.o, j.o.facts
        spread, funding = facts.get("spread_bps"), facts.get("funding_rate")
        side = 1 if o.side == "long" else -1
        if spread is None:
            return [_why("spread_unknown", "Spread-nya tidak diketahui, jadi biayanya tidak bisa dihitung.")]
        if spread > dr.MAX_SPREAD_BPS:
            return [_why("spread", f"Spread {spread:.0f} bps, terlalu lebar.")]
        if funding is not None and side * funding >= dr.EXTREME_FUNDING:
            return [_why("funding", f"Funding {funding * 100:+.3f}% per settlement melawan posisi ini.")]
        plan = dr.plan_for(o.strategy) if o.kind == "plan" else None
        entry = entry_price(o.price, k.costs[o.market], side)
        levels: tuple[float, list[float]] | None
        if plan is not None:
            levels = plan.levels(entry, atr=o.atr, structure_stop=o.structure_stop, side=side)
        else:
            levels = (o.stop, []) if o.stop is not None else None  # the daily rules have a stop only
        asset = assets.get(o.symbol)
        if levels is None or asset is None:
            return [_why("stop_distance", gates.TOO_FAR)]
        stop, targets = levels
        run = _Run(
            bar=_ms(o.signal_at) - rec.M15,
            risk=k.risk,
            spot=k.costs["spot"],
            fut=k.costs["futures"],
            contracts=contracts,
            premium={o.symbol: Premium(o.price, funding or 0.0, 0)} if o.market == "futures" else {},
            summary={},
        )
        sized = _Sizing.size(
            _Sizing(),  # type: ignore[arg-type]
            run,
            asset,
            o.market,
            side,
            entry,
            stop,
            targets,
            k.state,
            live_limits=True,
            min_reward_risk=Decimal(0),
        )
        if sized is None or sized.get("nominal_capital"):
            text = "Modal trading belum diisi di Pengaturan, jadi ukurannya tidak bisa dihitung."
            return [_why("capital_missing", text)]
        j.row.sizing = sized
        if sized["reasons"]:
            return [_why(gates.engine_code(t), t) for t in sized["reasons"]]
        distance = sized.get("liquidation_distance_pct")
        if distance is not None and float(distance) / 100 <= abs(entry - stop) / entry:
            return [_why("liquidation", "Likuidasi lebih dekat dari stop loss.")]
        zone, spec = dr.entry_zone(o.price, o.atr, side), any_strategy(o.strategy).spec if plan else None
        assert o.regime_trend is not None and o.regime_volatility is not None
        j.card = say.Card(
            category=j.row.category,
            symbol=o.symbol,
            market=o.market,
            side=o.side,
            strategy_name=name_of(o),
            rules=spec.rules if spec is not None else (),
            trend=o.regime_trend,
            volatility=o.regime_volatility,
            price=o.price,
            zone=(zone.low, zone.high),
            stop=stop,
            targets=targets,
            plan=plan,
            until=o.signal_at + ENTRY if plan else None,
            close_by=o.signal_at + timedelta(hours=plan.max_hold_hours) if plan else None,
            evidence=j.row.evidence,
            sizing=sized,
            capital=k.risk.trading_capital,
            from_paper=j.from_paper,
        )
        if o.state in ("closed", "missed"):
            return [_why("over", "Sudah selesai sebelum sempat dikabari.")]
        return []

    async def _risk(self, session: AsyncSession, k: _Known, j: _Judged) -> list[Reason]:
        """The Risk Engine's rules, whatever its own switch says: a category needs them. What was told and has
        not ended counts as if it was taken."""
        o, sized = j.o, j.row.sizing or {}
        side: rl.Side = "long" if o.side == "long" else "short"
        value = Decimal(sized["margin"] if o.market == "futures" else sized["notional"])
        risk = Decimal(sized["risk_amount"])
        try:
            if k.book is None and not k.book_failed:
                async with session.begin_nested():
                    k.book = await self._book(session, k)
        except Exception:
            log.exception("categories.risk_failed")
            k.book_failed = True
        if k.book is None:
            return [_why("error", FAILED)]
        v = rl.judge(k.book, side, risk, value)
        j.row.risk = {
            "version": rl.VERSION,
            "before_pct": rl.plain(v.before_pct),
            "after_pct": rl.plain(v.after_pct) if v.after_pct is not None else None,
            "limit_pct": rl.plain(k.book.limits.direction_pct),
            "warnings": [*v.warnings, *k.book.warnings],
        }
        if v.held:
            return [{"code": r.code, "text": r.text} for r in v.reasons]
        k.book.positions.append(rl.Position("signal", o.symbol, o.market, side, value, risk, ref=o.id))
        assert j.card is not None
        after = f"Total risiko {side.upper()} jadi {j.row.risk['after_pct']}% modal"
        lines = [f"{after}, batasnya {j.row.risk['limit_pct']}%.", *j.row.risk["warnings"][:3]]
        j.card = replace(j.card, risk=lines)
        return []

    async def _book(self, session: AsyncSession, k: _Known) -> rl.Book:
        book = await load_book(session, self.settings, k.now)
        recorded = {(p.symbol, p.side) for p in book.positions}
        for c, o in await crepo.following(session):
            s = c.sizing or {}
            if o.state not in crepo.RUNNING or not s.get("risk_amount") or (o.symbol, o.side) in recorded:
                continue
            value = Decimal(s["margin"] if o.market == "futures" else s["notional"])
            side: rl.Side = "long" if o.side == "long" else "short"
            risk = Decimal(s["risk_amount"])
            if o.entry_price is not None and o.stop is not None:  # less once its stop has moved
                per_fill = Decimal(str(k.costs[o.market].fee + k.costs[o.market].market_cost))
                entry, stop = Decimal(str(o.entry_price)), Decimal(str(o.stop))
                risk = min(risk, rl.loss_at(side, entry, stop, Decimal(s["quantity"]), per_fill))
            book.positions.append(rl.Position("signal", o.symbol, o.market, side, value, risk, ref=o.id))
        return book

    async def _tell(
        self, session: AsyncSession, k: _Known, name: str, kind: str, body: str, about: Sequence[_Judged]
    ) -> None:
        one = about[0].o if len(about) == 1 else None
        await drepo.queue_message(
            session, name, kind, body, market=one.market if one else None, symbol=one.symbol if one else None
        )
        events = await crepo.events(session, {j.o.id for j in about})
        for j in about:
            j.row.told_as, j.row.following = name, True
            j.row.last_event_id = max((e.id for e in events.get(j.o.id, [])), default=0)
        k.counts["told"] += len(about)

    # ---------------------------------------------------------------------------------- what happened since
    async def _follow(self, session: AsyncSession, k: _Known) -> None:
        rows = await crepo.following(session)
        if not rows:
            return
        sent = await crepo.message_status(session, {c.told_as for c, _o in rows if c.told_as is not None})
        events = await crepo.events(session, {o.id for _c, o in rows})
        for c, o in rows:
            if sent.get(c.told_as or "") in ("muted", "failed"):
                c.following = False  # the owner never heard of it, so there is nothing to follow up on
                continue
            over = await self._stages(session, k, c, o, events.get(o.id, []))
            if over:
                c.following = False
            else:
                await self._still(session, k, c, o)

    async def _news(
        self, session: AsyncSession, k: _Known, c: OpportunityCategory, o: Opportunity, step: str, body: str
    ) -> None:
        kind = "high" if c.category == cr.HIGH else "chance"
        name = f"category:{o.id}:{step}"
        if await drepo.queue_message(session, name, kind, body, market=o.market, symbol=o.symbol):
            k.counts["news"] += 1

    async def _stages(
        self, session: AsyncSession, k: _Known, c: OpportunityCategory, o: Opportunity, events: Sequence[Any]
    ) -> bool:
        """Tells the newest stage that was not told yet. Returns whether it was the last one."""
        new = [e for e in events if e.id > (c.last_event_id or 0) and e.stage != "linked"]
        if new:
            c.last_event_id = max(e.id for e in new)
        ended = o.state in ("closed", "missed")
        if c.quiet == "paper":
            return ended  # its PAPER trade has messages of its own
        name = name_of(o)
        stages = {e.stage: e for e in new}
        if "closed" in stages:
            body = say.closed_text(
                c.category,
                o.symbol,
                o.market,
                name,
                price=o.exit_price,
                reason=o.exit_reason,
                result=o.result or 0.0,
                result_r=o.result_r,
                hits=o.hits,
            )
            await self._news(session, k, c, o, "closed", body)
        elif "missed" in stages:
            body = say.missed_text(c.category, o.symbol, o.market, o.side, name, o.exit_reason)
            await self._news(session, k, c, o, "missed", body)
        elif reached := sorted(s for s in stages if s.startswith("tp")):
            label = reached[-1]
            body = say.target_text(
                c.category, o.symbol, o.market, name, dr.plan_for(o.strategy), label, stages[label].price
            )
            await self._news(session, k, c, o, label, body)
        elif (
            "entry" in stages and stages["entry"].occurred_at > c.judged_at
        ):  # else the price was there already
            body = say.entry_text(
                c.category, o.symbol, o.market, o.side, name, o.entry_ref or o.price, o.stop or o.price
            )
            await self._news(session, k, c, o, "entry", body)
        return ended

    async def _still(self, session: AsyncSession, k: _Known, c: OpportunityCategory, o: Opportunity) -> None:
        """Whether the market of now, by the newest test, still allows the category that was told. Only a fall
        is told, once; what cannot be told changes nothing."""
        r = k.regimes.get(o.market)
        cells = k.permits.get((o.market, c.key or ""))
        if c.current == cr.REJECTED or r is None or not cells:
            return
        p = cr.prove(c.key or "", cells, r.trend, r.volatility)
        if p.why == "not_tested" or cr.RANK[p.category] >= cr.RANK[c.current]:
            return
        why = reject_text(p) if p.category == cr.REJECTED else "Uji terbarunya tidak lolos semua syarat lagi."
        body = say.changed_text(
            c.category,
            o.symbol,
            o.market,
            o.side,
            name_of(o),
            why=why,
            entered=o.state == "open",
            to=p.category,
        )
        c.current, c.changed_at = p.category, k.now
        await self._news(session, k, c, o, f"to_{p.category}", body)

    # ------------------------------------------------------------------------------------------ the watchlist
    async def _near(self, until: datetime) -> dict[tuple[str, str, str, str], tuple[Near, cr.Proof]]:
        """Setups that lack only the price, of strategies that would get a category now."""
        t, at = self.tracker, _ms(until)
        markets = t._markets()
        async with t.reading() as session:
            k = await self._known(session, until)
            allowed: dict[tuple[str, str], list[tuple[cr.Proof, set[str] | None]]] = {}
            for market in markets:
                for strategy, found in (await self._allowed(session, k, market, at)).items():
                    allowed[market, strategy] = found
            if not allowed:
                return {}
            symbols = {"spot": {s for s, a in (await orepo.spot_pairs(session)).items() if a.universe_rank}}
            contracts = await orepo.contracts(session)
            symbols["futures"] = {s for s, c in contracts.items() if c.in_universe and c.universe_rank}
            btc = {m: await t._frames(session, m, BTC, at, at) for m in {m for m, _s in allowed}}
            taken = {(o.symbol, o.side) for _c, o in await crepo.following(session)}
            taken |= {(x.symbol, x.side) for x in await crepo.paper_running(session, mo.TRIALS)}
        out: dict[tuple[str, str, str, str], tuple[Near, cr.Proof]] = {}
        for market in {m for m, _s in allowed}:
            btc_now = detect.frames_at(btc[market], at)
            for symbol in sorted(symbols[market]):
                able = {
                    s: next((p for p, coins in found if coins is None or symbol in coins), None)
                    for (m, s), found in allowed.items()
                    if m == market and (symbol, any_strategy(s).spec.side) not in taken
                }
                if not any(able.values()):
                    continue
                async with t.reading() as session:
                    frames = detect.frames_at(await t._frames(session, market, symbol, at, at), at)
                if detect.missing_at(frames, at) or detect.missing_at(btc_now, at):
                    continue
                for strategy, proof in able.items():
                    got = near(strategy, frames, btc_now) if proof is not None else None
                    if got is not None and proof is not None:
                        out[market, symbol, any_strategy(strategy).spec.side, strategy] = got, proof
        return out

    async def _allowed(
        self, session: AsyncSession, k: _Known, market: str, at: int
    ) -> dict[str, list[tuple[cr.Proof, set[str] | None]]]:
        """Per strategy the evidence that would give it a category in this market now, and the coins it speaks
        for (None: all)."""
        r = k.regimes.get(market)
        if r is None:
            return {}
        out: dict[str, list[tuple[cr.Proof, set[str] | None]]] = {}
        for s in detect.tracked(market):
            for key in cr.keys_of(market, s, ()):
                p = cr.prove(key, k.permits.get((market, key), {}), r.trend, r.volatility)
                if p.category != cr.REJECTED:
                    out.setdefault(s, []).append((p, None))
        modes = self.tracker.modes
        reports, _unproven = await usable_reports(session)
        listed: Sequence[str] = ()  # the morning's list of orders names these coins already
        if "spot_orders" in modes._chosen(reports):
            listed = next(g for g in PAPER_GROUPS if "spot_orders" in g)
        healthy = mo.market_now(await modes._daily(session, market, BTC, DAILY_BARS))
        for m in selected():
            if m.market != market or m.term != "days" or m.key in listed:
                continue
            if m.market_filter and (healthy is None or healthy["strong"] != (m.regime > 0)):
                continue
            key = mo.row_key(m)
            p = cr.prove(key, k.permits.get((market, key), {}), r.trend, r.volatility)
            if p.category != cr.REJECTED:
                coins = set(await modes._coins(session, m, at))
                for s in m.strategies:
                    out.setdefault(s, []).append((p, coins))
        return out

    async def _list(
        self,
        session: AsyncSession,
        k: _Known,
        found: dict[tuple[str, str, str, str], tuple[Near, cr.Proof]],
    ) -> None:
        """Writes the watchlist down, and sends it when something on it was not on the last one."""
        before = {(x.market, x.symbol, x.side, x.strategy) for x in await crepo.last_list(session, k.until)}
        told = bool(found.keys() - before)
        await crepo.add_items(
            session,
            [
                {
                    "listed_at": k.until,
                    "market": market,
                    "symbol": symbol,
                    "side": side,
                    "strategy": strategy,
                    "timeframe": any_strategy(strategy).spec.entry_timeframe.value,
                    "condition": n.condition,
                    "level": n.level,
                    "price": n.price,
                    "distance_atr": n.distance_atr,
                    "key": p.key,
                    "told": told,
                }
                for (market, symbol, side, strategy), (n, p) in found.items()
            ],
        )
        k.counts["watched"] = len(found)
        if not told:
            return
        nearest: dict[tuple[str, str, str], say.Line] = {}
        for (market, symbol, side, strategy), (n, _p) in found.items():
            line = say.Line(
                symbol,
                market,
                side,
                any_strategy(strategy).spec.entry_timeframe.value,
                n.level,
                n.level > n.price,
                n.away_pct,
            )
            old = nearest.get((market, symbol, side))
            if old is None or line.away_pct < old.away_pct:
                nearest[market, symbol, side] = line
        body = say.watch_text(list(nearest.values()), k.until)
        await drepo.queue_message(session, f"category:watch:{_ms(k.until)}:new", "watch", body)
