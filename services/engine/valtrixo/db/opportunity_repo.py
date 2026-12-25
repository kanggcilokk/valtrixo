"""Database access for opportunity tracking.

The first half reads tables that other parts own; the tracker runs it in read-only transactions. The second
half writes, and only to the tracker's own four tables.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import RowMapping, and_, cast, desc, func, not_, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import (
    Asset,
    FuturesMetric,
    FuturesSymbol,
    LiveStrategy,
    MarketRegime,
    MarketSnapshot,
    ModeTrade,
    Opportunity,
    OpportunityCategory,
    OpportunityEvent,
    OpportunityState,
    SetupRecord,
    Signal,
    SignalEngineState,
)

RUNNING = ("waiting", "open")


# ------------------------------------------------------------------------------- what the engines have done
async def worker_bar(session: AsyncSession) -> datetime | None:
    """Open time of the newest 15m candle that the main worker has finished with."""
    return (await session.execute(select(SignalEngineState.last_bar_open))).scalar_one_or_none()


async def signals_since(session: AsyncSession, market: str, since: datetime) -> list[tuple[Signal, str]]:
    """Signals decided on or after ``since``, and older ones that were still running then."""
    q = (
        select(Signal, Asset.symbol)
        .join(Asset, Asset.id == Signal.asset_id)
        .where(
            Signal.market == market,
            or_(Signal.data_as_of >= since, Signal.closed_at.is_(None), Signal.closed_at > since),
        )
        .order_by(Signal.id)
    )
    return [(s, symbol) for s, symbol in (await session.execute(q)).all()]


async def mode_trades_since(session: AsyncSession, since: datetime) -> list[ModeTrade]:
    """PAPER trades decided on or after ``since``, and older ones that were still running then."""
    q = (
        select(ModeTrade)
        .where(
            or_(
                ModeTrade.signal_at >= since,
                ModeTrade.state.in_(RUNNING),
                ModeTrade.exit_at > since,
            )
        )
        .order_by(ModeTrade.id)
    )
    return list((await session.execute(q)).scalars())


async def records_at(
    session: AsyncSession, market: str, version: str, at: datetime, max_age: timedelta
) -> dict[str, SetupRecord]:
    """The record per strategy that the decision engine used at that moment."""
    q = (
        select(SetupRecord)
        .where(
            SetupRecord.market == market,
            SetupRecord.engine_version == version,
            SetupRecord.created_at <= at,
        )
        .ext(distinct_on(SetupRecord.strategy_key))
        .order_by(SetupRecord.strategy_key, desc(SetupRecord.id))
    )
    found = (await session.execute(q)).scalars()
    return {r.strategy_key: r for r in found if at - r.created_at <= max_age}


async def switched_on(session: AsyncSession, market: str) -> set[str]:
    q = select(LiveStrategy.strategy_key).where(LiveStrategy.enabled.is_(True), LiveStrategy.market == market)
    return set((await session.execute(q)).scalars())


# ---------------------------------------------------------------------------------------- pairs and prices
async def spot_pairs(session: AsyncSession) -> dict[str, Asset]:
    q = select(Asset).where(Asset.in_universe).order_by(Asset.universe_rank.nulls_last(), Asset.symbol)
    return {a.symbol: a for a in (await session.execute(q)).scalars()}


async def contracts(session: AsyncSession) -> dict[str, FuturesSymbol]:
    return {c.symbol: c for c in (await session.execute(select(FuturesSymbol))).scalars()}


async def assets(session: AsyncSession, symbols: Collection[str]) -> dict[str, Asset]:
    q = select(Asset).where(Asset.symbol.in_(list(symbols)))
    return {a.symbol: a for a in (await session.execute(q)).scalars()}


async def spot_quotes(
    session: AsyncSession, symbols: Collection[str], at: datetime
) -> dict[str, tuple[float | None, float | None]]:
    """24h volume and spread per pair, from the newest snapshot up to ``at``."""
    q = (
        select(Asset.symbol, MarketSnapshot.quote_volume_24h, MarketSnapshot.spread_bps)
        .join(Asset, Asset.id == MarketSnapshot.asset_id)
        .where(
            Asset.symbol.in_(list(symbols)),
            MarketSnapshot.captured_at <= at,
            MarketSnapshot.captured_at > at - timedelta(hours=1),
        )
        .ext(distinct_on(MarketSnapshot.asset_id))
        .order_by(MarketSnapshot.asset_id, desc(MarketSnapshot.captured_at))
    )
    return {s: (_f(v), _f(b)) for s, v, b in (await session.execute(q)).all()}


async def metrics_at(
    session: AsyncSession, symbols: Collection[str], at: datetime
) -> dict[str, FuturesMetric]:
    """Funding rate, open interest and basis per contract, the newest up to ``at``."""
    q = (
        select(FuturesMetric)
        .where(
            FuturesMetric.symbol.in_(list(symbols)),
            FuturesMetric.captured_at <= at,
            FuturesMetric.captured_at > at - timedelta(hours=3),
        )
        .ext(distinct_on(FuturesMetric.symbol))
        .order_by(FuturesMetric.symbol, desc(FuturesMetric.captured_at))
    )
    return {m.symbol: m for m in (await session.execute(q)).scalars()}


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


# ------------------------------------------------------------------------------------- the tracker's tables
async def states(session: AsyncSession) -> dict[str, OpportunityState]:
    return {s.key: s for s in (await session.execute(select(OpportunityState))).scalars()}


async def untouched(session: AsyncSession, key: str, at: datetime | None, running: Collection[int]) -> bool:
    """Whether a pair is still as it was read: looked at up to ``at``, and these opportunities not ended. Both
    are kept from changing until this transaction ends."""
    q = select(OpportunityState.at).where(OpportunityState.key == key).with_for_update()
    if (await session.execute(q)).scalar_one_or_none() != at:
        return False
    rows = select(Opportunity.id).where(Opportunity.id.in_(running), Opportunity.state.in_(RUNNING))
    return len((await session.execute(rows.with_for_update())).scalars().all()) == len(running)


async def save_state(session: AsyncSession, key: str, at: datetime | None, details: dict[str, Any]) -> None:
    stmt = pg_insert(OpportunityState).values(key=key, at=at, details=details)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={"at": stmt.excluded.at, "details": stmt.excluded.details, "updated_at": func.now()},
        )
    )


async def unfinished(session: AsyncSession, since: datetime) -> list[Opportunity]:
    """Opportunities that still run, and those found or ended after ``since``."""
    q = (
        select(Opportunity)
        .where(
            or_(
                Opportunity.state.in_(RUNNING),
                Opportunity.signal_at > since,
                Opportunity.ended_at > since,
            )
        )
        .order_by(Opportunity.signal_at, Opportunity.id)
    )
    return list((await session.execute(q)).scalars())


async def add_events(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> None:
    """Each stage of an opportunity is written once."""
    if rows:
        stmt = pg_insert(OpportunityEvent).values(list(rows))
        await session.execute(stmt.on_conflict_do_nothing(index_elements=["opportunity_id", "stage"]))


async def last_regime(session: AsyncSession, market: str) -> datetime | None:
    q = select(func.max(MarketRegime.closes_at)).where(MarketRegime.market == market)
    return (await session.execute(q)).scalar_one_or_none()


async def add_regimes(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> None:
    """A day that is there already is left as it was written."""
    if rows:
        stmt = pg_insert(MarketRegime).values(list(rows))
        await session.execute(stmt.on_conflict_do_nothing(index_elements=["market", "closes_at"]))


async def regimes(session: AsyncSession, market: str, since: datetime) -> list[MarketRegime]:
    q = (
        select(MarketRegime)
        .where(MarketRegime.market == market, MarketRegime.closes_at >= since)
        .order_by(MarketRegime.closes_at)
    )
    return list((await session.execute(q)).scalars())


# ----------------------------------------------------------------------------------- for the API and checks
def _filters(
    market: str | None, strategy: str | None, verdict: str | None, state: str | None, symbol: str | None
) -> list[Any]:
    pairs = (
        (Opportunity.market, market),
        (Opportunity.strategy, strategy),
        (Opportunity.verdict, verdict),
        (Opportunity.state, state),
        (Opportunity.symbol, symbol),
    )
    return [column == value for column, value in pairs if value is not None]


def sent(trials: Collection[str]) -> Any:
    """Whether an opportunity became a signal, by the same rule as the evaluation's ``ways``. Needs the join
    with ``OpportunityCategory``."""
    path = """$[*] ? ((@.kind == "signal" && !exists(@.held))
        || (@.kind == "mode_trade" && !exists(@.mode ? ($trials[*] == @))))"""
    known = cast({"trials": sorted(trials)}, JSONB)
    return or_(
        OpportunityCategory.told_as.is_not(None),
        func.jsonb_path_exists(Opportunity.refs, cast(path, JSONPATH), known),
    )


async def page(
    session: AsyncSession,
    *,
    market: str | None = None,
    strategy: str | None = None,
    verdict: str | None = None,
    state: str | None = None,
    symbol: str | None = None,
    signal: tuple[bool, Collection[str]] | None = None,
    since: datetime | None = None,
    before: tuple[datetime, int] | None = None,
    limit: int = 50,
) -> list[Opportunity]:
    """Newest first. ``before`` is the time and id of the last row of the page before, ``signal`` whether it
    became one and the PAPER modes that do not count for that."""
    q = select(Opportunity).where(*_filters(market, strategy, verdict, state, symbol))
    if signal is not None:
        q = q.outerjoin(OpportunityCategory, OpportunityCategory.opportunity_id == Opportunity.id)
        q = q.where(sent(signal[1]) if signal[0] else not_(sent(signal[1])))
    if since is not None:
        q = q.where(Opportunity.signal_at >= since)
    if before is not None:
        at, last = before
        q = q.where(or_(Opportunity.signal_at < at, and_(Opportunity.signal_at == at, Opportunity.id < last)))
    q = q.order_by(desc(Opportunity.signal_at), desc(Opportunity.id)).limit(limit)
    return list((await session.execute(q)).scalars())


async def for_evaluation(session: AsyncSession, market: str | None) -> list[RowMapping]:
    """Every opportunity as far as its evaluation needs it, with what the signal categories said of it."""
    c = OpportunityCategory
    o = Opportunity
    q = (
        select(
            o.market,
            o.side,
            o.strategy,
            o.timeframe,
            o.regime_trend,
            o.regime_volatility,
            o.refs,
            o.reasons,
            o.state,
            o.signal_at,
            o.ended_at,
            o.entry_at,
            o.exit_reason,
            o.result,
            o.result_r,
            c.category,
            c.told_as,
            c.reasons.label("category_reasons"),
        )
        .outerjoin(c, c.opportunity_id == o.id)
        .where(*_filters(market, None, None, None, None))
        .order_by(o.signal_at, o.id)
    )
    return list((await session.execute(q)).mappings())


async def first_found_by(session: AsyncSession, detector: str) -> datetime | None:
    """When this version of the tracker wrote its first opportunity down."""
    q = select(func.min(Opportunity.detected_at)).where(Opportunity.detector == detector)
    return (await session.execute(q)).scalar_one_or_none()


async def events_of(session: AsyncSession, opportunity_id: int) -> list[OpportunityEvent]:
    q = select(OpportunityEvent).where(OpportunityEvent.opportunity_id == opportunity_id)
    q = q.order_by(OpportunityEvent.occurred_at, OpportunityEvent.id)
    return list((await session.execute(q)).scalars())


# results of finished opportunities. The week is the unit of ``low``: coins move together
_RESULTS = """
  count(*) AS found,
  count(*) FILTER (WHERE state IN ('waiting','open')) AS running,
  count(*) FILTER (WHERE state = 'missed') AS missed,
  count(*) FILTER (WHERE state = 'closed') AS closed,
  count(*) FILTER (WHERE state = 'closed' AND result > 0) AS won,
  avg(result) FILTER (WHERE state = 'closed') AS mean_result,
  avg(result_r) FILTER (WHERE state = 'closed') AS mean_r,
  sum(result_r) FILTER (WHERE state = 'closed') AS total_r
"""


async def by_strategy(session: AsyncSession, since: datetime, market: str | None) -> list[RowMapping]:
    q = text(
        f"""
        SELECT market, strategy, side, complete, verdict, {_RESULTS}
        FROM opportunities
        WHERE signal_at >= :since AND (CAST(:market AS text) IS NULL OR market = :market)
        GROUP BY market, strategy, side, complete, verdict
        ORDER BY market, strategy, side, complete DESC, verdict
        """  # noqa: S608 - only the constant above is put in
    )
    return list((await session.execute(q, {"since": since, "market": market})).mappings())


async def by_reason(session: AsyncSession, since: datetime, market: str | None) -> list[RowMapping]:
    """Per reason what became of the opportunities it refused. ``alone`` counts those it was the only reason
    for: only they would have become a signal without it."""
    q = text(
        f"""
        SELECT o.market, r.value->>'by' AS by, r.value->>'code' AS code, min(r.value->>'text') AS example,
               count(*) FILTER (WHERE jsonb_array_length(o.reasons) = 1) AS alone, {_RESULTS}
        FROM opportunities o CROSS JOIN LATERAL jsonb_array_elements(o.reasons) AS r(value)
        WHERE o.verdict = 'rejected' AND o.signal_at >= :since
          AND (CAST(:market AS text) IS NULL OR o.market = :market)
        GROUP BY o.market, r.value->>'by', r.value->>'code'
        ORDER BY o.market, found DESC
        """  # noqa: S608 - only the constant above is put in
    )
    return list((await session.execute(q, {"since": since, "market": market})).mappings())


async def by_regime(session: AsyncSession, since: datetime, market: str | None) -> list[RowMapping]:
    q = text(
        f"""
        SELECT market, side, regime_trend, regime_volatility, {_RESULTS}
        FROM opportunities
        WHERE signal_at >= :since AND complete AND (CAST(:market AS text) IS NULL OR market = :market)
        GROUP BY market, side, regime_trend, regime_volatility
        ORDER BY market, side, regime_trend, regime_volatility
        """  # noqa: S608 - only the constant above is put in
    )
    return list((await session.execute(q, {"since": since, "market": market})).mappings())
