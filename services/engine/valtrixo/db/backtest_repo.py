"""Data access for strategies and backtest jobs (queued by the API, executed by the worker)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.backtest.positions import Trade
from valtrixo.backtest.runner import BacktestRequest
from valtrixo.core.timeframes import ms_to_datetime
from valtrixo.db.models import Asset, BacktestRun, BacktestTrade, Strategy
from valtrixo.signals.strategies import StrategySpec

ACTIVE = ("queued", "running")


def _d(x: float, nd: int = 10) -> Decimal:
    return Decimal(str(round(float(x), nd)))


async def ensure_strategy(session: AsyncSession, spec: StrategySpec) -> int:
    params = {"display_name": spec.name, "rules": list(spec.rules), "params": dict(spec.params)}
    await session.execute(
        pg_insert(Strategy)
        .values(name=spec.key, version=spec.version, description=spec.description, parameters=params)
        .on_conflict_do_nothing(constraint="uq_strategies_name_version")
    )
    q = select(Strategy.id).where(Strategy.name == spec.key, Strategy.version == spec.version)
    return int((await session.execute(q)).scalar_one())


async def active_job_count(session: AsyncSession) -> int:
    q = select(func.count()).select_from(BacktestRun).where(BacktestRun.status.in_(ACTIVE))
    return int((await session.execute(q)).scalar_one())


async def create_run(session: AsyncSession, req: BacktestRequest, strategy_id: int) -> BacktestRun:
    cfg = req.config()
    row = BacktestRun(
        strategy_id=strategy_id,
        status="queued",
        mode=req.mode,
        symbols=req.symbols,
        timeframe="15m",
        period_start=ms_to_datetime(cfg.start_ms),
        period_end=ms_to_datetime(cfg.end_ms),
        parameters=req.to_dict(),
        cost_model={
            "fee_rate_pct": cfg.fee_rate_pct,
            "slippage_bps": cfg.slippage_bps,
            "spread_bps": cfg.spread_bps,
            "trade_through_bps": cfg.trade_through_bps,
        },
        progress="Waiting for the worker",
    )
    session.add(row)
    await session.flush()
    return row


async def claim_next(session: AsyncSession, now: datetime) -> BacktestRun | None:
    q = (
        select(BacktestRun)
        .where(BacktestRun.status == "queued")
        .order_by(BacktestRun.created_at, BacktestRun.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await session.execute(q)).scalar_one_or_none()
    if row is not None:
        row.status, row.started_at, row.progress = "running", now, "Starting"
    return row


async def fail_interrupted(session: AsyncSession, now: datetime) -> int:
    """Runs left 'running' by a worker that stopped are marked failed (they are not resumable)."""
    res = await session.execute(
        update(BacktestRun)
        .where(BacktestRun.status == "running")
        .values(
            status="failed",
            error="The worker stopped while this backtest was running. Run it again.",
            finished_at=now,
            progress=None,
        )
    )
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


async def set_progress(session: AsyncSession, run_id: int, text: str) -> None:
    await session.execute(update(BacktestRun).where(BacktestRun.id == run_id).values(progress=text[:200]))


async def fail_run(session: AsyncSession, run_id: int, error: str, now: datetime) -> None:
    await session.execute(
        update(BacktestRun)
        .where(BacktestRun.id == run_id)
        .values(status="failed", error=error[:2000], finished_at=now, progress=None)
    )


async def complete_run(
    session: AsyncSession,
    run_id: int,
    *,
    metrics: dict[str, Any],
    report: dict[str, Any],
    equity_curve: list[list[float]],
    trades: Sequence[Trade],
    fingerprint: str,
    now: datetime,
) -> None:
    symbols = {t.symbol for t in trades}
    ids = (
        dict((await session.execute(select(Asset.symbol, Asset.id).where(Asset.symbol.in_(symbols)))).all())
        if symbols
        else {}
    )
    rows = [
        {
            "backtest_run_id": run_id,
            "symbol": t.symbol,
            "asset_id": ids.get(t.symbol),
            "side": "LONG" if t.side > 0 else "SHORT",
            "entry_time": ms_to_datetime(t.entry_time),
            "entry_price": _d(t.entry_price),
            "exit_time": ms_to_datetime(t.exit_time),
            "exit_price": _d(t.exit_price),
            "quantity": _d(t.quantity),
            "fees": _d(t.fees, 8),
            "slippage_cost": _d(t.slippage_cost, 8),
            "pnl": _d(t.pnl, 8),
            "r_multiple": _d(t.r_multiple, 4),
            "exit_reason": t.exit_reason,
            "details": {
                "signal_time": t.signal_time,
                "pnl_pct": round(t.pnl_pct, 4),
                "gross_r": round(t.gross_r, 4),
                "funding": round(t.funding, 8),
                "hold_hours": round(t.hold_hours, 3),
                "targets_hit": t.targets_hit,
                "mfe_pct": round(t.mfe_pct, 3),
                "mae_pct": round(t.mae_pct, 3),
                "fills": t.fills,
                "reasons": t.reasons,
            },
        }
        for t in trades
    ]
    for i in range(0, len(rows), 500):
        await session.execute(pg_insert(BacktestTrade).values(rows[i : i + 500]))
    await session.execute(
        update(BacktestRun)
        .where(BacktestRun.id == run_id)
        .values(
            status="completed",
            metrics=metrics,
            report=report,
            equity_curve=equity_curve,
            data_fingerprint=fingerprint,
            finished_at=now,
            progress=None,
            error=None,
        )
    )


async def list_runs(session: AsyncSession, limit: int = 50) -> list[tuple[BacktestRun, Strategy]]:
    q = (
        select(BacktestRun, Strategy)
        .join(Strategy, Strategy.id == BacktestRun.strategy_id)
        .order_by(desc(BacktestRun.created_at), desc(BacktestRun.id))
        .limit(limit)
    )
    return [(r, s) for r, s in (await session.execute(q)).all()]


async def get_run(session: AsyncSession, run_id: int) -> tuple[BacktestRun, Strategy] | None:
    q = (
        select(BacktestRun, Strategy)
        .join(Strategy, Strategy.id == BacktestRun.strategy_id)
        .where(BacktestRun.id == run_id)
    )
    row = (await session.execute(q)).one_or_none()
    return (row[0], row[1]) if row else None


async def run_trades(
    session: AsyncSession, run_id: int, limit: int = 1000
) -> tuple[list[BacktestTrade], int]:
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(BacktestTrade).where(BacktestTrade.backtest_run_id == run_id)
            )
        ).scalar_one()
    )
    q = (
        select(BacktestTrade)
        .where(BacktestTrade.backtest_run_id == run_id)
        .order_by(BacktestTrade.entry_time, BacktestTrade.id)
        .limit(limit)
    )
    return list((await session.execute(q)).scalars().all()), total


async def delete_run(session: AsyncSession, run_id: int) -> bool:
    res = await session.execute(
        delete(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.status.not_in(("running",)))
    )
    return bool(res.rowcount)  # type: ignore[attr-defined]
