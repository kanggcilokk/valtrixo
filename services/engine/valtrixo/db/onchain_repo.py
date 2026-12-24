"""Database access for ``coin_days``, the daily fundamentals of coins, and for what a coin is held for."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import Asset, CoinDay, CoinSource, PortfolioAsset

if TYPE_CHECKING:
    from valtrixo.market.onchain import CoinDay as Day

QUOTE = "USDT"
VALUES = ("price", "market_cap", "mvrv", "active_addresses")


async def wanted(session: AsyncSession) -> set[str]:
    """BTC, the coins of the Spot universe, and every coin that was ever in the portfolio."""
    universe = select(Asset.symbol).where(Asset.in_universe.is_(True), Asset.symbol.endswith(QUOTE))
    listed = {s.removesuffix(QUOTE) for s in (await session.execute(universe)).scalars()}
    owned = set((await session.execute(select(PortfolioAsset.asset))).scalars())
    return {"BTC"} | listed | owned


async def newest(session: AsyncSession, assets: Collection[str] | None = None) -> dict[str, datetime]:
    """The newest stored day per coin. For BTC the newest with an MVRV: the long-term rule needs that one."""
    q = select(CoinDay.asset, func.max(CoinDay.day)).where(
        (CoinDay.asset != "BTC") | CoinDay.mvrv.is_not(None)
    )
    if assets is not None:
        q = q.where(CoinDay.asset.in_(assets))
    return {a: d for a, d in (await session.execute(q.group_by(CoinDay.asset))).all()}


async def asked(session: AsyncSession) -> set[str]:
    """Coins whose history was asked for already, also those Coin Metrics does not have."""
    return set((await session.execute(select(CoinSource.asset))).scalars())


async def mark_asked(session: AsyncSession, assets: Iterable[str], at: datetime) -> None:
    stmt = pg_insert(CoinSource).values([{"asset": a, "asked_at": at} for a in assets])
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["asset"], set_={"asked_at": stmt.excluded.asked_at})
    )


async def store(session: AsyncSession, days: Sequence[Day]) -> int:
    for i in range(0, len(days), 2000):  # stay under PostgreSQL's bind-parameter limit
        part = days[i : i + 2000]
        stmt = pg_insert(CoinDay).values(
            [{"asset": d.asset, "day": d.day} | {k: getattr(d, k) for k in VALUES} for d in part]
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["asset", "day"],
                # a value that is missing this time does not remove the one there is
                set_={k: func.coalesce(stmt.excluded[k], getattr(CoinDay, k)) for k in VALUES},
            )
        )
    return len(days)


async def days(session: AsyncSession, asset: str, since: datetime) -> list[CoinDay]:
    q = select(CoinDay).where(CoinDay.asset == asset, CoinDay.day >= since).order_by(CoinDay.day)
    return list((await session.execute(q)).scalars())


async def mvrv(session: AsyncSession, asset: str, since: datetime) -> dict[int, float]:
    """By the start of the day in ms."""
    q = select(CoinDay.day, CoinDay.mvrv).where(
        CoinDay.asset == asset, CoinDay.day >= since, CoinDay.mvrv.is_not(None)
    )
    return {int(d.timestamp() * 1000): v for d, v in (await session.execute(q)).all() if v is not None}
