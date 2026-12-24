"""Database access for the modes' PAPER trades."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import desc, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db import portfolio_repo as prepo
from valtrixo.db.models import Asset, ModeState, ModeTrade, SetupRecord, TradingJournal

RUNNING = ("waiting", "open")


async def passed_reports(session: AsyncSession, version: str) -> dict[str, SetupRecord]:
    """The newest history test per mode that the mode passed, by record key. A mode that passed once keeps its
    PAPER trades while they are compared with that test, also when a later weekly test just misses. Not when
    it turned out to have lost money in the years before that test: those days never change."""
    q = (
        select(SetupRecord)
        .where(
            SetupRecord.engine_version == version,
            SetupRecord.strategy_key.like("mode:%"),
            SetupRecord.strategy_key.not_like("%@%"),  # the test on older years
            SetupRecord.details["verdict"].astext.in_(("paper", "proven")),
        )
        .ext(distinct_on(SetupRecord.strategy_key))
        .order_by(SetupRecord.strategy_key, desc(SetupRecord.id))
    )
    lost = (
        select(SetupRecord.strategy_key, SetupRecord.details["checks"].label("checks"))
        .where(
            SetupRecord.engine_version == version,
            SetupRecord.strategy_key.like("mode:%"),
            SetupRecord.strategy_key.not_like("%@%"),
        )
        .ext(distinct_on(SetupRecord.strategy_key))
        .order_by(SetupRecord.strategy_key, desc(SetupRecord.id))
    )
    out = {
        key
        for key, checks in (await session.execute(lost)).all()
        if any(c["code"] == "older_years" and not c["passed"] for c in checks or ())
    }
    return {r.strategy_key: r for r in (await session.execute(q)).scalars() if r.strategy_key not in out}


async def tests(session: AsyncSession, version: str, keys: Collection[str]) -> dict[str, SetupRecord]:
    """The newest history test per record key, whatever came out of it."""
    q = (
        select(SetupRecord)
        .where(SetupRecord.engine_version == version, SetupRecord.strategy_key.in_(keys))
        .ext(distinct_on(SetupRecord.strategy_key))
        .order_by(SetupRecord.strategy_key, desc(SetupRecord.id))
    )
    return {r.strategy_key: r for r in (await session.execute(q)).scalars()}


async def states(session: AsyncSession) -> dict[str, ModeState]:
    return {s.mode: s for s in (await session.execute(select(ModeState))).scalars()}


async def running(session: AsyncSession, mode: str) -> list[ModeTrade]:
    q = select(ModeTrade).where(ModeTrade.mode == mode, ModeTrade.state.in_(RUNNING)).order_by(ModeTrade.id)
    return list((await session.execute(q)).scalars())


async def trades(session: AsyncSession, version: str, modes: Sequence[str]) -> list[ModeTrade]:
    q = (
        select(ModeTrade)
        .where(ModeTrade.version == version, ModeTrade.mode.in_(modes))
        .order_by(ModeTrade.signal_at, ModeTrade.id)
    )
    return list((await session.execute(q)).scalars())


async def orders(session: AsyncSession, mode: str, placed: datetime) -> list[ModeTrade]:
    """The orders of one morning, whatever became of them."""
    q = (
        select(ModeTrade)
        .where(ModeTrade.mode == mode, ModeTrade.signal_at == placed, ModeTrade.order_until.is_not(None))
        .order_by(ModeTrade.id)
    )
    return list((await session.execute(q)).scalars())


async def by_id(session: AsyncSession, ids: Collection[int]) -> dict[int, ModeTrade]:
    if not ids:
        return {}
    q = select(ModeTrade).where(ModeTrade.id.in_(ids))
    return {t.id: t for t in (await session.execute(q)).scalars()}


async def last_closed(session: AsyncSession, mode: str, version: str) -> dict[str, ModeTrade]:
    """Per coin the mode's trade that ended last."""
    q = (
        select(ModeTrade)
        .where(ModeTrade.mode == mode, ModeTrade.version == version, ModeTrade.state == "closed")
        .order_by(ModeTrade.exit_at, ModeTrade.id)
    )
    return {t.symbol: t for t in (await session.execute(q)).scalars()}


async def recent(
    session: AsyncSession, version: str, market: str, since: datetime, without: Collection[str] = ()
) -> list[ModeTrade]:
    """Signals that were sent, newest first, not those of the modes ``without``."""
    q = (
        select(ModeTrade)
        .where(ModeTrade.version == version, ModeTrade.market == market, ModeTrade.taken)
        .where(ModeTrade.signal_at >= since, ModeTrade.mode.not_in(without))
        .where(or_(ModeTrade.order_until.is_(None), ModeTrade.entry_at.is_not(None)))  # no unfilled orders
        .order_by(desc(ModeTrade.signal_at), ModeTrade.symbol)
    )
    return list((await session.execute(q)).scalars())


async def followed(session: AsyncSession) -> dict[int, float]:
    """PAPER trades the owner holds something of right now, with the quantity: Spot from the portfolio,
    futures from the journal. A coin the owner no longer tracks is left out, because it gets no advice."""
    out: dict[int, float] = {}
    tracked = await prepo.assets(session)
    for asset, coin in (await prepo.coins(session)).items():
        if asset in tracked and not tracked[asset].tracked:
            continue
        out |= {lot.trade_id: float(lot.left) for lot in coin.open_lots}
    q = select(TradingJournal.mode_trade_id, TradingJournal.quantity).where(
        TradingJournal.mode_trade_id.is_not(None), TradingJournal.exit_time.is_(None)
    )
    for trade_id, quantity in (await session.execute(q)).all():
        assert trade_id is not None
        out[trade_id] = out.get(trade_id, 0.0) + float(quantity)
    return out


async def running_symbols(session: AsyncSession, market: str) -> list[str]:
    """Pairs with a running PAPER trade: their candles are needed until it ends."""
    q = select(ModeTrade.symbol).where(ModeTrade.market == market, ModeTrade.state.in_(RUNNING)).distinct()
    return sorted((await session.execute(q)).scalars())


async def followed_pairs(session: AsyncSession) -> list[str]:
    """Spot pairs whose candles are stored."""
    q = select(Asset.symbol).where(Asset.in_universe).order_by(Asset.symbol)
    return list((await session.execute(q)).scalars())
