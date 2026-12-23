"""Database access for the Spot portfolio: transactions, their audit trail and tracked assets."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import (
    Asset,
    MarketCandle,
    PortfolioAsset,
    PortfolioTransaction,
    PortfolioTransactionAudit,
)
from valtrixo.portfolio.ledger import QUOTE, Kind, Tx, replay
from valtrixo.portfolio.lots import Coin, split

WRITE_LOCK = 7_300_001  # transaction-scoped advisory lock: one portfolio write at a time
SNAPSHOT_FIELDS = (
    "kind",
    "asset",
    "quantity",
    "price",
    "fee",
    "fee_asset",
    "fee_usdt",
    "fee_usdt_source",
    "executed_at",
    "note",
    "status",
    "reversed_at",
    "reverse_reason",
    "mode_trade_id",
)


async def lock_for_write(session: AsyncSession) -> None:
    """Serialize portfolio writes, so two requests cannot both pass the oversell check."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": WRITE_LOCK})


def to_tx(row: PortfolioTransaction) -> Tx:
    return Tx(
        id=row.id,
        kind=Kind(row.kind),
        asset=row.asset,
        quantity=row.quantity,
        executed_at=row.executed_at,
        price=row.price,
        fee=row.fee,
        fee_asset=row.fee_asset,
        fee_usdt=row.fee_usdt,
    )


def _plain(v: Any) -> Any:
    """One spelling per value, so an audit row records real changes only: times in UTC, decimals without
    trailing zeros or exponents."""
    if isinstance(v, datetime):
        return v.astimezone(UTC).isoformat()
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    return v


def snapshot(row: PortfolioTransaction) -> dict[str, Any]:
    return {name: _plain(getattr(row, name)) for name in SNAPSHOT_FIELDS}


async def active_transactions(session: AsyncSession) -> list[PortfolioTransaction]:
    q = select(PortfolioTransaction).where(PortfolioTransaction.status == "active")
    return list((await session.execute(q)).scalars())


async def list_transactions(
    session: AsyncSession, *, asset: str | None, include_reversed: bool, limit: int, with_fees: bool = False
) -> list[PortfolioTransaction]:
    """Newest first. ``with_fees`` also returns transactions whose fee was paid in ``asset``."""
    q = select(PortfolioTransaction)
    if asset:
        own = PortfolioTransaction.asset == asset
        q = q.where(or_(own, PortfolioTransaction.fee_asset == asset) if with_fees else own)
    if not include_reversed:
        q = q.where(PortfolioTransaction.status == "active")
    q = q.order_by(desc(PortfolioTransaction.executed_at), desc(PortfolioTransaction.id)).limit(limit)
    return list((await session.execute(q)).scalars())


async def get_transaction(
    session: AsyncSession, tx_id: int, *, for_update: bool = False
) -> PortfolioTransaction | None:
    return await session.get(PortfolioTransaction, tx_id, with_for_update=for_update)


async def add_audit(
    session: AsyncSession,
    row: PortfolioTransaction,
    action: str,
    before: dict[str, Any] | None,
    reason: str | None = None,
) -> None:
    session.add(
        PortfolioTransactionAudit(
            transaction_id=row.id, action=action, before=before, after=snapshot(row), reason=reason
        )
    )


async def audit_for(session: AsyncSession, tx_ids: list[int]) -> dict[int, list[PortfolioTransactionAudit]]:
    if not tx_ids:
        return {}
    q = (
        select(PortfolioTransactionAudit)
        .where(PortfolioTransactionAudit.transaction_id.in_(tx_ids))
        .order_by(PortfolioTransactionAudit.at, PortfolioTransactionAudit.id)
    )
    out: dict[int, list[PortfolioTransactionAudit]] = {}
    for a in (await session.execute(q)).scalars():
        out.setdefault(a.transaction_id, []).append(a)
    return out


async def assets(session: AsyncSession) -> dict[str, PortfolioAsset]:
    return {a.asset: a for a in (await session.execute(select(PortfolioAsset))).scalars()}


async def ensure_asset(session: AsyncSession, asset: str) -> None:
    if await session.get(PortfolioAsset, asset) is None:
        session.add(PortfolioAsset(asset=asset))
        await session.flush()


async def latest_closes(session: AsyncSession, symbols: list[str]) -> dict[str, tuple[Decimal, datetime]]:
    """Newest stored close per symbol (any timeframe), for when Binance cannot be asked."""
    if not symbols:
        return {}
    newest = (
        select(MarketCandle.asset_id, func.max(MarketCandle.close_time).label("t"))
        .join(Asset, Asset.id == MarketCandle.asset_id)
        .where(Asset.symbol.in_(symbols))
        .group_by(MarketCandle.asset_id)
        .subquery()
    )
    q = (
        select(Asset.symbol, MarketCandle.close, MarketCandle.close_time)
        .join(MarketCandle, MarketCandle.asset_id == Asset.id)
        .join(newest, (newest.c.asset_id == MarketCandle.asset_id) & (newest.c.t == MarketCandle.close_time))
    )
    return {sym: (close, at) for sym, close, at in (await session.execute(q)).all()}


async def coins(session: AsyncSession) -> dict[str, Coin]:
    """Every coin's free part and what is left of each signal the owner followed."""
    rows = await active_transactions(session)
    return split(((to_tx(r), r.mode_trade_id) for r in rows), strict=False)


async def held_symbols(session: AsyncSession) -> list[str]:
    """Spot pairs of the coins held now and still tracked, e.g. ``["BTCUSDT"]``."""
    state = replay([to_tx(r) for r in await active_transactions(session)], strict=False)
    untracked = {a for a, row in (await assets(session)).items() if not row.tracked}
    return sorted(f"{a}{QUOTE}" for a, h in state.holdings.items() if h.quantity > 0 and a not in untracked)
