"""Data access for the trading journal and risk settings."""

from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import Asset, MarketSnapshot, RiskSettings, TradingJournal
from valtrixo.risk.journal import ClosedTrade, initial_risk, r_multiple
from valtrixo.risk.sizing import PortfolioState, RiskLimits

ZERO = Decimal(0)


# ----------------------------------------------------------------------------------------- risk settings
async def active_risk_settings(session: AsyncSession) -> RiskSettings:
    row = (
        await session.execute(select(RiskSettings).where(RiskSettings.is_active.is_(True)))
    ).scalar_one_or_none()
    if row is None:
        raise RuntimeError("no active risk profile: run `alembic upgrade head`")
    return row


async def update_risk_settings(session: AsyncSession, values: dict[str, Any]) -> RiskSettings:
    current = await active_risk_settings(session)
    await session.execute(update(RiskSettings).where(RiskSettings.id == current.id).values(**values))
    await session.refresh(current)
    return current


def limits_from(row: RiskSettings) -> RiskLimits:
    return RiskLimits(
        risk_per_trade_pct=row.risk_per_trade_pct,
        max_open_positions=row.max_open_positions,
        daily_loss_limit_pct=row.daily_loss_limit_pct,
        min_risk_reward=row.min_risk_reward,
        max_portfolio_exposure_pct=row.max_portfolio_exposure_pct,
        consecutive_loss_warning=row.consecutive_loss_warning,
    )


# ----------------------------------------------------------------------------------------------- assets
async def asset_by_symbol(session: AsyncSession, symbol: str) -> Asset | None:
    return (await session.execute(select(Asset).where(Asset.symbol == symbol))).scalar_one_or_none()


async def latest_spread_bps(session: AsyncSession, asset_id: int) -> Decimal | None:
    q = (
        select(MarketSnapshot.spread_bps)
        .where(MarketSnapshot.asset_id == asset_id, MarketSnapshot.spread_bps.is_not(None))
        .order_by(desc(MarketSnapshot.captured_at))
        .limit(1)
    )
    return (await session.execute(q)).scalar_one_or_none()


# ---------------------------------------------------------------------------------------------- journal
async def create_entry(session: AsyncSession, values: dict[str, Any]) -> TradingJournal:
    entry = TradingJournal(**values)
    session.add(entry)
    await session.flush()
    await session.refresh(entry)
    return entry


async def get_entry(session: AsyncSession, entry_id: int) -> tuple[TradingJournal, str] | None:
    q = select(TradingJournal, Asset.symbol).join(Asset).where(TradingJournal.id == entry_id)
    row = (await session.execute(q)).first()
    return (row[0], row[1]) if row else None


async def update_entry(session: AsyncSession, entry_id: int, values: dict[str, Any]) -> None:
    await session.execute(update(TradingJournal).where(TradingJournal.id == entry_id).values(**values))


async def delete_entry(session: AsyncSession, entry_id: int) -> bool:
    res = await session.execute(delete(TradingJournal).where(TradingJournal.id == entry_id))
    return bool(res.rowcount)  # type: ignore[attr-defined]


async def list_entries(
    session: AsyncSession, *, status: str, is_paper: bool, limit: int
) -> list[tuple[TradingJournal, str]]:
    q = select(TradingJournal, Asset.symbol).join(Asset).where(TradingJournal.is_paper.is_(is_paper))
    if status == "open":
        q = q.where(TradingJournal.exit_time.is_(None))
    elif status == "closed":
        q = q.where(TradingJournal.exit_time.is_not(None))
    q = q.order_by(TradingJournal.exit_time.is_not(None), desc(TradingJournal.entry_time)).limit(limit)
    return [(e, s) for e, s in (await session.execute(q)).all()]


async def closed_trades(session: AsyncSession, *, is_paper: bool) -> list[ClosedTrade]:
    q = select(TradingJournal).where(
        TradingJournal.is_paper.is_(is_paper),
        TradingJournal.exit_time.is_not(None),
        TradingJournal.realized_pnl.is_not(None),
    )
    out: list[ClosedTrade] = []
    for e in (await session.execute(q)).scalars():
        assert e.exit_time is not None and e.realized_pnl is not None
        risk = initial_risk(e.entry_price, e.stop_loss, e.quantity, e.side)
        out.append(ClosedTrade(e.entry_time, e.exit_time, e.realized_pnl, r_multiple(e.realized_pnl, risk)))
    return out


async def portfolio_state(session: AsyncSession, now: datetime) -> tuple[PortfolioState, int]:
    """Live (non-paper) state for risk checks, plus the number of open trades without a stop."""
    open_q = select(
        func.count(),
        # capital tied up: the notional of Spot trades, the margin (notional / leverage) of futures trades
        func.coalesce(
            func.sum(
                TradingJournal.entry_price
                * TradingJournal.quantity
                / func.coalesce(TradingJournal.leverage, 1)
            ),
            0,
        ),
        func.count().filter(TradingJournal.stop_loss.is_(None)),
    ).where(TradingJournal.is_paper.is_(False), TradingJournal.exit_time.is_(None))
    count, exposure, no_stop = (await session.execute(open_q)).one()

    day_start = datetime.combine(now.date(), time.min, tzinfo=now.tzinfo)
    pnl_q = select(func.coalesce(func.sum(TradingJournal.realized_pnl), 0)).where(
        TradingJournal.is_paper.is_(False), TradingJournal.exit_time >= day_start
    )
    pnl_today = (await session.execute(pnl_q)).scalar_one()

    recent_q = (
        select(TradingJournal.realized_pnl)
        .where(TradingJournal.is_paper.is_(False), TradingJournal.exit_time.is_not(None))
        .order_by(desc(TradingJournal.exit_time))
        .limit(50)
    )
    streak = 0
    for (pnl,) in (await session.execute(recent_q)).all():
        if pnl is None or pnl >= 0:
            break
        streak += 1
    state = PortfolioState(
        open_positions=int(count),
        open_exposure=Decimal(exposure).quantize(Decimal("0.01")),
        realized_pnl_today=Decimal(pnl_today),
        consecutive_losses=streak,
    )
    return state, int(no_stop)
