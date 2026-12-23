"""The decision engine's output: current decisions with their reasons, their history, strategy records, the
engine's test on history, paper results and the message log. Read-only."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep
from valtrixo.api.routes_forecast import TrainingOut, reported
from valtrixo.api.schemas import DecimalStr
from valtrixo.db import decision_repo as drepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import AssetDecision, SetupRecord, SignalEngineState
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.paper.live import OPEN_STATES
from valtrixo.signals.strategies import STRATEGIES

router = APIRouter(tags=["decisions"])
Market = Literal["spot", "futures"]
MIN_RESULTS = 30  # fewer finished trades than this say nothing about the engine
PAPER_DAYS = 14


class DecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    market: Market
    symbol: str
    kind: Literal["pair", "holding", "position"]
    ref_id: int  # the journal entry of a position
    decision: str
    since: datetime
    data_as_of: datetime
    late: bool  # the newest data is older than expected: the decision may be out of date
    price: DecimalStr | None
    score: float | None
    signal_id: int | None
    reasons: list[str]
    risks: list[str]
    details: dict[str, Any]


class DecisionsOut(BaseModel):
    enabled: bool
    engine_version: str
    min_score: float
    last_run_at: datetime | None
    last_error: str | None
    records_ready: dict[str, bool]  # per market: strategy records exist for this engine version
    decisions: list[DecisionOut]


class DecisionEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    ref_id: int
    from_decision: str | None
    to_decision: str | None
    occurred_at: datetime
    price: DecimalStr | None
    reasons: list[str]
    engine_version: str


class RecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    strategy_key: str
    name: str
    side: str
    tier: str
    trades: int
    weeks: int
    mean_r: float | None
    low_r: float | None
    win_rate: float | None
    profit_factor: float | None


class MarketRecords(BaseModel):
    market: Market
    measured_at: datetime | None
    data_from: datetime | None
    data_to: datetime | None
    records: list[RecordOut]
    report: dict[str, Any] | None  # the walk-forward test of the engine


class RecordsOut(BaseModel):
    engine_version: str
    evaluation: TrainingOut | None
    markets: list[MarketRecords]


class ModesOut(BaseModel):
    """The test of the two trading modes on history. No mode gives signals yet."""

    version: str
    evaluation: TrainingOut | None
    measured_at: datetime | None
    modes: list[dict[str, Any]]  # reports in a fixed order, each comparison after its mode


class ResultsOut(BaseModel):
    """Finished paper trades of engine signals. The figures are null below ``needed`` trades."""

    signals: int
    waiting: int
    running: int
    no_entry: int  # expired or invalidated before an entry
    trades: int
    enough: bool
    total_r: float
    win_rate: float | None
    mean_r: float | None
    low_r: float | None
    profit_factor: float | None
    max_drawdown_r: float


class SignalPerformanceOut(BaseModel):
    engine_version: str
    needed: int
    paper_days: int
    started_at: datetime | None  # when the engine could first give signals
    days: float | None
    markets: dict[str, ResultsOut]
    strategies: list[dict[str, Any]]


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    sent_at: datetime | None
    kind: str
    market: str | None
    symbol: str | None
    text: str
    status: str
    attempts: int
    error: str | None


ORDER = ("holding", "position", "pair")


def _late(d: AssetDecision, now: datetime) -> bool:
    limit = timedelta(minutes=135) if d.kind == "pair" else timedelta(minutes=45)
    return now - d.data_as_of > limit


@router.get("/api/decisions", response_model=DecisionsOut)
async def decisions(
    session: SessionDep, settings: SettingsDep, _: ReadRole, market: Annotated[Market | None, Query()] = None
) -> DecisionsOut:
    """Current decisions: held coins and positions first, then pairs with an entry open, then by score."""
    now = datetime.now(UTC)
    state = await session.get(SignalEngineState, 1)
    ready = {m: bool(await drepo.newest_records(session, m, dr.ENGINE_VERSION)) for m in ("spot", "futures")}
    rows = await drepo.decisions(session, market)
    rows.sort(
        key=lambda d: (
            ORDER.index(d.kind),
            d.decision.startswith("HOLD") or d.decision == "WAIT",
            -float(d.score or 0),
            d.symbol,
        )
    )
    return DecisionsOut(
        enabled=settings.decision_engine_enabled,
        engine_version=dr.ENGINE_VERSION,
        min_score=settings.decision_min_score,
        last_run_at=state.last_run_at if state else None,
        last_error=state.last_error if state else None,
        records_ready=ready,
        decisions=[
            DecisionOut.model_validate(
                {c: getattr(d, c) for c in DecisionOut.model_fields if c != "late"} | {"late": _late(d, now)}
            )
            for d in rows
        ],
    )


@router.get("/api/decisions/records", response_model=RecordsOut)
async def records(session: SessionDep, _: ReadRole) -> RecordsOut:
    """Every strategy's record in history by the engine's rules, and the test of the engine itself."""
    worker: dict[str, Any] = (await repo.get_scanner_state(session)).details.get("decisions") or {}
    markets = []
    for m in ("spot", "futures"):
        found = await drepo.newest_records(session, m, dr.ENGINE_VERSION)
        engine = found.pop("engine", None)
        any_row: SetupRecord | None = next(iter(found.values()), None)
        best = sorted(found.values(), key=lambda r: -(r.mean_r if r.mean_r is not None else -9))
        markets.append(
            MarketRecords(
                market=m,
                measured_at=any_row.created_at if any_row else None,
                data_from=any_row.data_from if any_row else None,
                data_to=any_row.data_to if any_row else None,
                records=[
                    RecordOut.model_validate(
                        {c: getattr(r, c) for c in RecordOut.model_fields if c != "name"}
                        | {
                            "name": STRATEGIES[r.strategy_key].spec.name
                            if r.strategy_key in STRATEGIES
                            else r.strategy_key
                        }
                    )
                    for r in best
                ],
                report=engine.details if engine else None,
            )
        )
    return RecordsOut(
        engine_version=dr.ENGINE_VERSION,
        evaluation=reported(worker.get("evaluation"), datetime.now(UTC)),
        markets=markets,
    )


@router.get("/api/decisions/modes", response_model=ModesOut)
async def modes(session: SessionDep, _: ReadRole) -> ModesOut:
    """Both modes with their comparisons: results, conditions passed or not, and what trades usually did."""
    worker: dict[str, Any] = (await repo.get_scanner_state(session)).details.get("decisions") or {}
    found: dict[str, SetupRecord] = {}
    for m in ("spot", "futures"):
        found |= await drepo.newest_records(session, m, mo.MODES_VERSION)
    rows = [found[k] for k in map(mo.row_key, mo.MODES) if k in found]
    return ModesOut(
        version=mo.MODES_VERSION,
        evaluation=reported(worker.get("evaluation"), datetime.now(UTC)),
        measured_at=max((r.created_at for r in rows), default=None),
        modes=[r.details for r in rows],
    )


@router.get("/api/decisions/{symbol}/history", response_model=list[DecisionEventOut])
async def history(
    symbol: str,
    session: SessionDep,
    _: ReadRole,
    market: Annotated[Market, Query()] = "spot",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[DecisionEventOut]:
    rows = await drepo.events(session, market, symbol.upper(), limit)
    return [DecisionEventOut.model_validate(r) for r in rows]


def results(rows: Sequence[Any]) -> ResultsOut:
    done = [r for r in rows if r["state"] not in OPEN_STATES and r["result_r"] is not None]
    stats = rec.measure([(int(r["created_at"].timestamp() * 1000), float(r["result_r"])) for r in done])
    enough = len(done) >= MIN_RESULTS
    path = np.concatenate([[0.0], np.cumsum([float(r["result_r"]) for r in done])])
    return ResultsOut(
        signals=len(rows),
        waiting=sum(r["state"] == "PENDING_ENTRY" for r in rows),
        running=sum(r["state"] in OPEN_STATES and r["state"] != "PENDING_ENTRY" for r in rows),
        no_entry=sum(r["state"] not in OPEN_STATES and r["result_r"] is None for r in rows),
        trades=len(done),
        enough=enough,
        total_r=round(float(path[-1]), 3),
        win_rate=stats.win_rate if enough else None,
        mean_r=stats.mean_r if enough else None,
        low_r=stats.low_r if enough else None,
        profit_factor=stats.profit_factor if enough else None,
        max_drawdown_r=round(float((np.maximum.accumulate(path) - path).max()), 3),
    )


@router.get("/api/performance/signals", response_model=SignalPerformanceOut)
async def signal_performance(session: SessionDep, _: ReadRole) -> SignalPerformanceOut:
    """Paper results of this engine version's signals. Backtests and journal trades are not in here."""
    rows = [r for r in await drepo.signal_results(session) if r["engine_version"] == dr.ENGINE_VERSION]
    started = await drepo.paper_start(session, dr.ENGINE_VERSION)
    by_strategy: dict[tuple[str, str], list[Any]] = {}
    for r in rows:
        by_strategy.setdefault((r["market"], r["strategy"]), []).append(r)
    return SignalPerformanceOut(
        engine_version=dr.ENGINE_VERSION,
        needed=MIN_RESULTS,
        paper_days=PAPER_DAYS,
        started_at=started,
        days=round((datetime.now(UTC) - started).total_seconds() / 86_400, 1) if started else None,
        markets={m: results([r for r in rows if r["market"] == m]) for m in ("spot", "futures")},
        strategies=[
            {
                "market": m,
                "strategy_key": k,
                "name": STRATEGIES[k].spec.name if k in STRATEGIES else k,
                **results(v).model_dump(include={"signals", "trades", "total_r"}),
            }
            for (m, k), v in sorted(by_strategy.items())
        ],
    )


@router.get("/api/notifications", response_model=list[MessageOut])
async def notifications(
    session: SessionDep, _: ReadRole, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[MessageOut]:
    return [MessageOut.model_validate(m) for m in await drepo.newest_messages(session, limit)]
