"""Strategies and backtests. Runs are queued here and executed by the worker."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from valtrixo.api.deps import ReadRole, SessionDep, WriteRole
from valtrixo.backtest.optimize import GridSpec
from valtrixo.backtest.runner import WARMUP_DAYS, BacktestRequest
from valtrixo.db import backtest_repo as brepo
from valtrixo.db.models import BacktestRun, Strategy
from valtrixo.signals.exits import PRESETS
from valtrixo.signals.strategies import STRATEGIES, get_strategy

router = APIRouter(prefix="/api")
MAX_ACTIVE_JOBS = 3


class TakeProfitIn(BaseModel):
    pct: float = Field(gt=0, le=20)  # fraction above entry, or R multiple when targets_in_r
    fraction: float = Field(gt=0, le=1)


class ExitPlanIn(BaseModel):
    stop_pct: float = Field(default=0.05, gt=0, lt=1)
    take_profits: list[TakeProfitIn] = Field(max_length=5)
    trail_pct: float | None = Field(default=None, gt=0, lt=1)
    breakeven_after_tp1: bool = True
    max_hold_hours: float = Field(default=48, gt=0, le=24 * 365)
    stop_mode: Literal["pct", "atr", "structure"] = "pct"
    atr_mult: float = Field(default=2.0, ge=0.2, le=10)
    targets_in_r: bool = False
    trail_atr_mult: float | None = Field(default=None, ge=0.5, le=20)


class BacktestRunIn(BaseModel):
    strategy: str
    symbols: list[str] = Field(min_length=1, max_length=60)
    start: date
    end: date
    mode: Literal["historical", "grid", "out_of_sample", "walk_forward", "pattern_report"] = "historical"
    preset: str | None = "standard"
    exit_plan: ExitPlanIn | None = None
    risk: dict[str, float] = Field(default_factory=dict)
    grid: dict[str, list[float | None] | str] = Field(default_factory=dict)
    options: dict[str, float] = Field(default_factory=dict)
    market: Literal["spot", "futures"] = "spot"


def _run_summary(run: BacktestRun, strategy: Strategy) -> dict[str, Any]:
    m = run.metrics or {}
    params = run.parameters or {}
    return {
        "id": run.id,
        "status": run.status,
        "mode": run.mode,
        "strategy": strategy.name,
        "strategy_version": strategy.version,
        "symbols": run.symbols,
        "period_start": run.period_start,
        "period_end": run.period_end,
        "preset": params.get("preset") if not params.get("exit_plan") else "custom",
        "market": params.get("market", "spot"),
        "progress": run.progress,
        "error": run.error,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "headline": {
            k: m.get(k)
            for k in (
                "trades",
                "win_rate_pct",
                "total_return_pct",
                "max_drawdown_pct",
                "profit_factor",
                "expectancy_r",
            )
        }
        if m
        else None,
    }


@router.get("/strategies", tags=["backtest"])
async def list_strategies(_: ReadRole) -> dict[str, Any]:
    return {
        "strategies": [
            {
                "key": s.spec.key,
                "name": s.spec.name,
                "version": s.spec.version,
                "description": s.spec.description,
                "rules": list(s.spec.rules),
                "params": dict(s.spec.params),
                "entry_timeframe": s.spec.entry_timeframe.value,
                "default_preset": s.spec.default_preset,
                "side": s.spec.side,
                "markets": list(s.spec.markets),
                "category": s.spec.category,
                "grid": dict(s.spec.default_grid) if s.spec.default_grid else None,
            }
            for s in STRATEGIES.values()
        ],
        "presets": {k: v.to_dict() for k, v in PRESETS.items()},
        "preset_labels": {k: v.label() for k, v in PRESETS.items()},
        "default_grid": {
            "stop_pcts": list(GridSpec().stop_pcts),
            "tp1_pcts": list(GridSpec().tp1_pcts),
            "tp2_multiples": list(GridSpec().tp2_multiples),
            "trail_pcts": list(GridSpec().trail_pcts),
            "max_hold_hours": list(GridSpec().max_hold_hours),
            "atr_mults": list(GridSpec().atr_mults),
            "tp1_rs": list(GridSpec().tp1_rs),
            "trail_atr_mults": list(GridSpec().trail_atr_mults),
        },
        "modes": ["historical", "grid", "out_of_sample", "walk_forward", "pattern_report"],
        "warmup_days": WARMUP_DAYS,
    }


@router.post("/backtest/run", status_code=status.HTTP_202_ACCEPTED, tags=["backtest"])
async def queue_backtest(body: BacktestRunIn, session: SessionDep, _: WriteRole) -> dict[str, Any]:
    req = BacktestRequest.from_dict(
        body.model_dump(mode="json") | {"exit_plan": body.exit_plan.model_dump() if body.exit_plan else None}
    )
    try:
        req.validate()
        if req.mode not in ("historical", "pattern_report"):
            req.grid_spec().plans()
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if await brepo.active_job_count(session) >= MAX_ACTIVE_JOBS:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "sudah ada tiga backtest yang antre atau berjalan; tunggu salah satu selesai",
        )
    strategy_id = await brepo.ensure_strategy(session, get_strategy(req.strategy).spec)
    run = await brepo.create_run(session, req, strategy_id)
    await session.commit()
    found = await brepo.get_run(session, run.id)
    assert found is not None
    return _run_summary(*found)


@router.get("/backtest/runs", tags=["backtest"])
async def list_backtests(
    session: SessionDep, _: ReadRole, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> dict[str, Any]:
    return {"runs": [_run_summary(r, s) for r, s in await brepo.list_runs(session, limit)]}


@router.get("/backtest/results/{run_id}", tags=["backtest"])
async def backtest_result(
    run_id: int, session: SessionDep, _: ReadRole, trades_limit: Annotated[int, Query(ge=0, le=5000)] = 1000
) -> dict[str, Any]:
    found = await brepo.get_run(session, run_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "backtest tidak ditemukan")
    run, strategy = found
    trades, total = await brepo.run_trades(session, run_id, trades_limit)
    return _run_summary(run, strategy) | {
        "parameters": run.parameters,
        "cost_model": run.cost_model,
        "data_fingerprint": run.data_fingerprint,
        "metrics": run.metrics,
        "report": run.report,
        "equity_curve": run.equity_curve or [],
        "trades_total": total,
        "trades": [
            {
                "symbol": t.symbol,
                "entry_time": t.entry_time,
                "entry_price": format(t.entry_price, "f"),
                "exit_time": t.exit_time,
                "exit_price": format(t.exit_price, "f") if t.exit_price is not None else None,
                "quantity": format(t.quantity, "f"),
                "pnl": format(t.pnl, "f") if t.pnl is not None else None,
                "r_multiple": format(t.r_multiple, "f") if t.r_multiple is not None else None,
                "fees": format(t.fees, "f"),
                "side": t.side,
                "exit_reason": t.exit_reason,
                "details": t.details,
            }
            for t in trades
        ],
    }


@router.delete("/backtest/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["backtest"])
async def delete_backtest(run_id: int, session: SessionDep, _: WriteRole) -> Response:
    if not await brepo.delete_run(session, run_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "backtest tidak ditemukan atau masih berjalan")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
