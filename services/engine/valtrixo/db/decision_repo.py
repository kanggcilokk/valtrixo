"""Database access for the decision engine: strategy records, decisions with their history, and messages."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, desc, func, select, text, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.timeframes import ms_to_datetime
from valtrixo.db.models import (
    AssetDecision,
    DecisionEvent,
    NotificationLog,
    SetupRecord,
    Signal,
    StrategyPermit,
)

QUEUE_LIMIT = 20  # messages sent per tick
MAX_ATTEMPTS = 6


# --------------------------------------------------------------------------------------------- records
async def add_records(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    for r in rows:
        session.add(SetupRecord(**r))
    await session.flush()


async def newest_records(
    session: AsyncSession, market: str, version: str | None = None
) -> dict[str, SetupRecord]:
    """The newest record per strategy, by key. With ``version``, only records of that engine version count:
    a changed engine has to be measured again."""
    q = select(SetupRecord).where(SetupRecord.market == market)
    if version is not None:
        q = q.where(SetupRecord.engine_version == version)
    q = q.ext(distinct_on(SetupRecord.strategy_key))
    q = q.order_by(SetupRecord.strategy_key, desc(SetupRecord.id))
    return {r.strategy_key: r for r in (await session.execute(q)).scalars()}


async def add_permits(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    for r in rows:
        values = {k: v for k, v in r.items() if k not in ("from_ms", "to_ms")}
        span = {"data_from": ms_to_datetime(r["from_ms"]), "data_to": ms_to_datetime(r["to_ms"])}
        session.add(StrategyPermit(**values, **span))
    await session.flush()


async def newest_permits(
    session: AsyncSession, version: str, period: str, market: str | None = None
) -> list[StrategyPermit]:
    """The newest verdict of every strategy in every kind of market."""
    p = StrategyPermit
    q = select(p).where(p.version == version, p.period == period)
    if market is not None:
        q = q.where(p.market == market)
    what = (p.market, p.strategy_key, p.kind, p.regime)
    q = q.ext(distinct_on(*what)).order_by(*what, desc(p.id))
    return list((await session.execute(q)).scalars())


# ------------------------------------------------------------------------------------------- decisions
async def current(session: AsyncSession, market: str, kind: str) -> dict[tuple[str, int], AssetDecision]:
    q = select(AssetDecision).where(AssetDecision.market == market, AssetDecision.kind == kind)
    return {(d.symbol, d.ref_id): d for d in (await session.execute(q)).scalars()}


async def acted_on(session: AsyncSession, market: str) -> list[tuple[AssetDecision, Signal]]:
    """Pairs still shown as BUY, LONG or SHORT whose signal no longer waits for its entry."""
    q = (
        select(AssetDecision, Signal)
        .join(Signal, Signal.id == AssetDecision.signal_id)
        .where(
            AssetDecision.market == market,
            AssetDecision.kind == "pair",
            AssetDecision.decision != "WAIT",
            Signal.state != "PENDING_ENTRY",
        )
    )
    return [(d, s) for d, s in (await session.execute(q)).all()]


async def decide(
    session: AsyncSession, row: AssetDecision | None, values: dict[str, Any], at: datetime
) -> tuple[AssetDecision, str | None, bool]:
    """Store the decision of one subject. Returns (row, the decision before, whether it changed). A change
    gets a line in ``decision_events``; otherwise only the figures and the data time move on."""
    before = row.decision if row is not None else None
    changed = before != values["decision"]
    if row is None:
        row = AssetDecision(since=at, **values)
        session.add(row)
    else:
        for k, v in values.items():
            setattr(row, k, v)
        if changed:
            row.since = at
    if changed:
        session.add(
            DecisionEvent(
                market=values["market"],
                symbol=values["symbol"],
                kind=values["kind"],
                ref_id=values.get("ref_id", 0),
                from_decision=before,
                to_decision=values["decision"],
                occurred_at=at,
                price=values.get("price"),
                signal_id=values.get("signal_id"),
                reasons=values.get("reasons", []),
                details=values.get("details", {}),
                engine_version=values["engine_version"],
            )
        )
    await session.flush()
    return row, before, changed


async def retire(session: AsyncSession, row: AssetDecision, at: datetime, reason: str) -> None:
    """The subject is gone (coin sold, position closed): the advice for it stops."""
    session.add(
        DecisionEvent(
            market=row.market,
            symbol=row.symbol,
            kind=row.kind,
            ref_id=row.ref_id,
            from_decision=row.decision,
            to_decision=None,
            occurred_at=at,
            price=row.price,
            reasons=[reason],
            engine_version=row.engine_version,
        )
    )
    await session.execute(delete(AssetDecision).where(AssetDecision.id == row.id))


async def decisions(session: AsyncSession, market: str | None = None) -> list[AssetDecision]:
    q = select(AssetDecision)
    if market is not None:
        q = q.where(AssetDecision.market == market)
    return list((await session.execute(q.order_by(AssetDecision.symbol, AssetDecision.ref_id))).scalars())


async def events(session: AsyncSession, market: str, symbol: str, limit: int) -> list[DecisionEvent]:
    q = (
        select(DecisionEvent)
        .where(DecisionEvent.market == market, DecisionEvent.symbol == symbol)
        .order_by(desc(DecisionEvent.id))
        .limit(limit)
    )
    return list((await session.execute(q)).scalars())


# -------------------------------------------------------------------------------------------- messages
async def queue_message(
    session: AsyncSession,
    fingerprint: str,
    kind: str,
    body: str,
    *,
    market: str | None = None,
    symbol: str | None = None,
) -> bool:
    """Queue a message once. False when one with this fingerprint exists already."""
    stmt = pg_insert(NotificationLog).values(
        fingerprint=fingerprint[:160], kind=kind, text=body, market=market, symbol=symbol
    )
    once = stmt.on_conflict_do_nothing(index_elements=["fingerprint"]).returning(NotificationLog.id)
    return (await session.execute(once)).scalar_one_or_none() is not None


async def last_time(session: AsyncSession, prefix: str) -> int:
    """The time at the end of the newest fingerprint that starts with ``prefix``, or 0."""
    q = (
        select(NotificationLog.fingerprint)
        .where(NotificationLog.fingerprint.startswith(prefix, autoescape=True))
        .order_by(desc(NotificationLog.id))
        .limit(1)
    )
    found = (await session.execute(q)).scalar_one_or_none()
    tail = found.removeprefix(prefix) if found else ""
    return int(tail) if tail.isdigit() else 0


async def queued_messages(session: AsyncSession) -> list[NotificationLog]:
    q = select(NotificationLog).where(NotificationLog.status == "queued").order_by(NotificationLog.id)
    return list((await session.execute(q.limit(QUEUE_LIMIT))).scalars())


async def mark_message(
    session: AsyncSession,
    message_id: int,
    status: str,
    *,
    at: datetime | None = None,
    error: str | None = None,
) -> None:
    await session.execute(
        update(NotificationLog)
        .where(NotificationLog.id == message_id)
        .values(status=status, sent_at=at, error=error, attempts=NotificationLog.attempts + 1)
    )


async def newest_messages(session: AsyncSession, limit: int) -> list[NotificationLog]:
    q = select(NotificationLog).order_by(desc(NotificationLog.id)).limit(limit)
    return list((await session.execute(q)).scalars())


# ----------------------------------------------------------------------------------------- performance
async def signal_results(session: AsyncSession) -> list[Any]:
    """Every engine signal in the order it ended, those still open last."""
    q = text(
        """
        SELECT s.market, s.side, st.name AS strategy, s.state, s.engine_version, s.created_at, s.closed_at,
               s.result_r
        FROM signals s JOIN strategies st ON st.id = s.strategy_id
        WHERE s.source = 'engine'
        ORDER BY s.closed_at NULLS LAST, s.id
        """
    )
    return list((await session.execute(q)).mappings())


async def paper_start(session: AsyncSession, version: str) -> datetime | None:
    """When this engine version could first give signals: it was running and strategy records existed."""
    first_record = select(func.min(SetupRecord.created_at)).where(SetupRecord.engine_version == version)
    first_run = select(func.min(DecisionEvent.occurred_at)).where(
        DecisionEvent.engine_version == version, DecisionEvent.kind == "pair"
    )
    measured = (await session.execute(first_record)).scalar_one()
    ran = (await session.execute(first_run)).scalar_one()
    return max(measured, ran) if measured is not None and ran is not None else None
