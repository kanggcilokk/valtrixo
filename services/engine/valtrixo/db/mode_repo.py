"""Database access for the modes' PAPER trades."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import Asset, ModeState, ModeTrade, SetupRecord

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


async def running_symbols(session: AsyncSession, market: str) -> list[str]:
    """Pairs with a running PAPER trade: their candles are needed until it ends."""
    q = select(ModeTrade.symbol).where(ModeTrade.market == market, ModeTrade.state.in_(RUNNING)).distinct()
    return sorted((await session.execute(q)).scalars())


async def followed_pairs(session: AsyncSession) -> list[str]:
    """Spot pairs whose candles are stored."""
    q = select(Asset.symbol).where(Asset.in_universe).order_by(Asset.symbol)
    return list((await session.execute(q)).scalars())
