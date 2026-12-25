"""Database access for signal categories. Writes only their own three tables."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import RowMapping, and_, desc, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import (
    CategoryState,
    FuturesSymbol,
    LiveStrategy,
    MarketRegime,
    ModeTrade,
    NotificationLog,
    Opportunity,
    OpportunityCategory,
    OpportunityEvent,
    OpportunityState,
    Signal,
    WatchlistItem,
)
from valtrixo.risk.engine import is_held

TABLES = ("opportunity_categories", "watchlist_items", "category_state", "strategy_permits")
RUNNING = ("waiting", "open")


async def migrated(session: AsyncSession) -> bool:
    q = text("SELECT count(*) FROM unnest(CAST(:names AS text[])) AS n WHERE to_regclass(n) IS NOT NULL")
    return int((await session.execute(q, {"names": list(TABLES)})).scalar_one()) == len(TABLES)


# ------------------------------------------------------------------------------------- how far it has come
async def tracked_until(session: AsyncSession) -> datetime | None:
    """The close up to which the tracker has written everything down."""
    q = select(OpportunityState.at).where(OpportunityState.key == "worker")
    return (await session.execute(q)).scalar_one_or_none()


async def state(session: AsyncSession, *, lock: bool = False) -> CategoryState | None:
    q = select(CategoryState).where(CategoryState.id == 1)
    return (await session.execute(q.with_for_update() if lock else q)).scalar_one_or_none()


async def begin(session: AsyncSession, started_at: datetime) -> None:
    stmt = pg_insert(CategoryState).values(id=1, started_at=started_at)
    await session.execute(stmt.on_conflict_do_nothing(index_elements=["id"]))


# -------------------------------------------------------------------------------------------- opportunities
async def unjudged(session: AsyncSession, since: datetime, until: datetime) -> list[Opportunity]:
    q = (
        select(Opportunity)
        .outerjoin(OpportunityCategory, OpportunityCategory.opportunity_id == Opportunity.id)
        .where(
            OpportunityCategory.opportunity_id.is_(None),
            Opportunity.signal_at > since,
            Opportunity.signal_at <= until,
        )
        .order_by(Opportunity.signal_at, Opportunity.id)
    )
    return list((await session.execute(q)).scalars())


async def following(session: AsyncSession) -> list[tuple[OpportunityCategory, Opportunity]]:
    """What the owner was told of and may still hear about."""
    q = (
        select(OpportunityCategory, Opportunity)
        .join(Opportunity, Opportunity.id == OpportunityCategory.opportunity_id)
        .where(OpportunityCategory.following)
        .order_by(OpportunityCategory.opportunity_id)
    )
    return [(c, o) for c, o in (await session.execute(q)).all()]


async def events(session: AsyncSession, ids: Collection[int]) -> dict[int, list[OpportunityEvent]]:
    q = select(OpportunityEvent).where(OpportunityEvent.opportunity_id.in_(ids)).order_by(OpportunityEvent.id)
    out: dict[int, list[OpportunityEvent]] = {}
    for e in (await session.execute(q)).scalars():
        out.setdefault(e.opportunity_id, []).append(e)
    return out


async def categories_of(session: AsyncSession, ids: Collection[int]) -> dict[int, OpportunityCategory]:
    if not ids:
        return {}
    q = select(OpportunityCategory).where(OpportunityCategory.opportunity_id.in_(ids))
    return {c.opportunity_id: c for c in (await session.execute(q)).scalars()}


# ---------------------------------------------------------------------------------------------- what is known
async def regimes_now(session: AsyncSession, at: datetime) -> dict[str, MarketRegime]:
    """Per market the newest day that had ended at ``at``, at most two days old."""
    q = (
        select(MarketRegime)
        .where(MarketRegime.closes_at <= at, MarketRegime.closes_at > at - timedelta(days=2))
        .order_by(MarketRegime.closes_at)
    )
    return {r.market: r for r in (await session.execute(q)).scalars()}


async def told_signals(session: AsyncSession, ids: Collection[int], engine_told: bool) -> set[int]:
    """Which of these live signals went to the owner by themselves."""
    if not ids:
        return set()
    alerts = {r.strategy_key for r in (await session.execute(select(LiveStrategy))).scalars() if r.alerts}
    rows = (await session.execute(select(Signal).where(Signal.id.in_(ids)))).scalars()
    return {
        s.id
        for s in rows
        if not is_held(s) and (engine_told if s.source == "engine" else s.setup_key.split(":")[0] in alerts)
    }


async def paper_running(session: AsyncSession, without: Collection[str]) -> list[ModeTrade]:
    """PAPER trades and orders that the owner was told of and that have not ended."""
    q = select(ModeTrade).where(
        ModeTrade.state.in_(RUNNING), ModeTrade.taken, ModeTrade.mode.not_in(list(without))
    )
    return list((await session.execute(q)).scalars())


async def message_status(session: AsyncSession, fingerprints: Collection[str]) -> dict[str, str]:
    if not fingerprints:
        return {}
    q = select(NotificationLog.fingerprint, NotificationLog.status).where(
        NotificationLog.fingerprint.in_(fingerprints)
    )
    return {f: s for f, s in (await session.execute(q)).all()}


async def contracts(session: AsyncSession, symbols: Collection[str]) -> dict[str, FuturesSymbol]:
    q = select(FuturesSymbol).where(FuturesSymbol.symbol.in_(list(symbols)))
    return {c.symbol: c for c in (await session.execute(q)).scalars()}


# --------------------------------------------------------------------------------------------- the watchlist
async def last_list(session: AsyncSession, before: datetime) -> list[WatchlistItem]:
    """The list of 12 hours before."""
    q = select(WatchlistItem).where(
        WatchlistItem.listed_at < before, WatchlistItem.listed_at >= before - timedelta(hours=12)
    )
    return list((await session.execute(q)).scalars())


async def add_items(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> None:
    if rows:
        stmt = pg_insert(WatchlistItem).values(list(rows))
        await session.execute(stmt.on_conflict_do_nothing(constraint="uq_watchlist_items_seen"))


# ---------------------------------------------------------------------------------- for the API and the recap
async def counts(session: AsyncSession, since: datetime, until: datetime) -> list[RowMapping]:
    """How many of each category, and what became of them."""
    q = text(
        """
        SELECT c.category, count(*) AS found,
               count(*) FILTER (WHERE c.told_as IS NOT NULL) AS told,
               count(*) FILTER (WHERE c.quiet = 'paper') AS on_paper,
               count(*) FILTER (WHERE o.state = 'closed') AS closed,
               count(*) FILTER (WHERE o.state = 'closed' AND o.result > 0) AS won,
               avg(o.result_r) FILTER (WHERE o.state = 'closed') AS mean_r
        FROM opportunity_categories c JOIN opportunities o ON o.id = c.opportunity_id
        WHERE c.judged_at > :since AND c.judged_at <= :until
        GROUP BY c.category
        """
    )
    return list((await session.execute(q, {"since": since, "until": until})).mappings())


async def why_rejected(session: AsyncSession, since: datetime) -> list[RowMapping]:
    q = text(
        """
        SELECT r.value->>'code' AS code, count(*) AS found, min(r.value->>'text') AS example
        FROM opportunity_categories c CROSS JOIN LATERAL jsonb_array_elements(c.reasons) AS r(value)
        WHERE c.category = 'rejected' AND c.judged_at > :since
        GROUP BY 1 ORDER BY 2 DESC, 1
        """
    )
    return list((await session.execute(q, {"since": since})).mappings())


async def told_twice(session: AsyncSession, since: datetime) -> int:
    """Coins that were told in one direction while an earlier message about the same was still running. It has
    to be zero."""
    a, b = Opportunity.__table__.alias("a"), Opportunity.__table__.alias("b")
    ca, cb = OpportunityCategory.__table__.alias("ca"), OpportunityCategory.__table__.alias("cb")
    q = (
        select(func.count())
        .select_from(
            a.join(ca, and_(ca.c.opportunity_id == a.c.id, ca.c.told_as.is_not(None)))
            .join(b, and_(b.c.symbol == a.c.symbol, b.c.side == a.c.side, b.c.id != a.c.id))
            .join(cb, and_(cb.c.opportunity_id == b.c.id, cb.c.told_as.is_not(None)))
        )
        .where(
            ca.c.judged_at > since,
            cb.c.judged_at <= ca.c.judged_at,
            b.c.id < a.c.id,
            func.coalesce(b.c.ended_at, func.now()) > ca.c.judged_at,
        )
    )
    return int((await session.execute(q)).scalar_one())


async def became(session: AsyncSession, since: datetime) -> tuple[int, int]:
    """(setups that were on the list, how many of them were complete within a day)."""
    q = text(
        """
        SELECT count(*) AS listed, count(*) FILTER (WHERE EXISTS (
                 SELECT 1 FROM opportunities o
                 WHERE (o.market, o.symbol, o.side, o.strategy) = (w.market, w.symbol, w.side, w.strategy)
                   AND o.signal_at > w.listed_at
                   AND o.signal_at <= w.listed_at + interval '1 day')) AS complete
        FROM (SELECT DISTINCT ON (market, symbol, side, strategy, listed_at::date) * FROM watchlist_items
              WHERE listed_at > :since
              ORDER BY market, symbol, side, strategy, listed_at::date, listed_at) w
        """
    )
    r = (await session.execute(q, {"since": since})).one()
    return int(r.listed), int(r.complete)


async def newest(session: AsyncSession, limit: int) -> list[tuple[OpportunityCategory, Opportunity]]:
    """The newest ones that were not rejected."""
    q = (
        select(OpportunityCategory, Opportunity)
        .join(Opportunity, Opportunity.id == OpportunityCategory.opportunity_id)
        .where(OpportunityCategory.category != "rejected")
        .order_by(desc(Opportunity.signal_at), desc(Opportunity.id))
        .limit(limit)
    )
    return [(c, o) for c, o in (await session.execute(q)).all()]
