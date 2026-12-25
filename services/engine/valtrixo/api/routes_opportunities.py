"""What the opportunity tracker recorded (``valtrixo.opportunity``). Read-only, and only of its own tables."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep
from valtrixo.categories.status import overview as categories_now
from valtrixo.core.config import Settings
from valtrixo.db import category_repo as crepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db.models import Opportunity, OpportunityCategory
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision.paper_service import NAMES as MODE_NAMES
from valtrixo.decision.records import MIN_TRADES
from valtrixo.decision.regimes import NAMES as APART_NAMES
from valtrixo.decision.regimes import OLDER, RECENT
from valtrixo.forecast.store import read_status
from valtrixo.opportunity import results
from valtrixo.opportunity.detect import TREND, WEEKS
from valtrixo.signals.strategies import DETECTORS, any_strategy

router = APIRouter(tags=["opportunities"])
Market = Literal["spot", "futures"]
QUIET = timedelta(hours=3)
RUN_SILENT = timedelta(hours=2)  # a regime test that has said nothing for this long has been cut off
Days = Annotated[int, Query(ge=1, le=730)]
NAMES = {WEEKS: "Spot jangka panjang (trend 10 sampai 80 hari)", TREND: "BTC dan ETH, trend LONG atau SHORT"}


def name_of(strategy: str) -> str:
    try:
        return NAMES.get(strategy) or any_strategy(strategy).spec.name
    except KeyError:  # a strategy that no longer exists
        return strategy


class ReasonOut(BaseModel):
    by: str = Field(description="strategy, engine, user or paper")
    code: str
    text: str
    mode: str | None = None


class OpportunityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    market: str
    symbol: str
    side: str
    strategy: str
    strategy_name: str
    timeframe: str
    signal_at: datetime
    detected_at: datetime
    late: bool = Field(description="Found long after its candle: spread and forecast of that moment are gone")
    complete: bool = Field(description="False: only the strategy's own BTC condition failed")
    price: float
    verdict: str
    reasons: list[ReasonOut]
    refs: list[dict[str, Any]] = Field(description="The signals or PAPER trades it became")
    through: list[str] = Field(
        description="How it became a signal: category, engine, paper, user. Empty: not"
    )
    category: str | None = Field(description="high, opportunity or rejected; null: not sorted")
    score: float | None = Field(description="Of the decision engine 1.0. Compares setups; not a probability")
    regime_trend: str | None
    regime_volatility: str | None
    state: str
    waits_for: str | None
    entry_at: datetime | None
    entry_price: float | None
    stop: float | None
    stop_distance: float | None
    targets: list[float]
    hits: list[str]
    ended_at: datetime | None
    exit_price: float | None
    exit_reason: str | None
    result: float | None = Field(
        description="Share of the position, after fees, spread, slippage and funding"
    )
    result_r: float | None
    funding: float | None
    best: float | None
    worst: float | None
    repeats: int


class StageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: str
    occurred_at: datetime
    price: float | None
    details: dict[str, Any]
    recorded_at: datetime


class OpportunityDetailOut(OpportunityOut):
    atr: float
    facts: dict[str, Any]
    costs: dict[str, Any]
    detector: str
    followed_to: datetime | None
    stages: list[StageOut]
    category_now: str | None = Field(description="It falls when the market or the weekly test changes")
    category_reasons: list[dict[str, Any]]
    evidence: dict[str, Any] = Field(description="How the strategy did in this kind of market")


class OpportunityPageOut(BaseModel):
    items: list[OpportunityOut]
    next: str | None = Field(description="Pass as ``before`` for the next page")


class ResultsOut(BaseModel):
    """Counts, and the average of those that were entered and have ended."""

    found: int
    running: int
    missed: int
    closed: int
    won: int
    mean_result: float | None
    mean_r: float | None
    total_r: float | None
    enough: bool = Field(description=f"At least {MIN_TRADES} have ended. Fewer say nothing yet")


class StrategyResultsOut(ResultsOut):
    market: str
    strategy: str
    strategy_name: str
    side: str
    complete: bool
    verdict: str


class ReasonResultsOut(ResultsOut):
    market: str
    by: str
    code: str
    example: str
    alone: int = Field(description="Opportunities for which this was the only reason")


class RegimeResultsOut(ResultsOut):
    market: str
    side: str
    regime_trend: str | None
    regime_volatility: str | None


class TrackerOut(BaseModel):
    running: bool = Field(description="It finished a cycle in the last three hours")
    looked_until: datetime | None
    details: dict[str, Any]


class SummaryOut(BaseModel):
    since: datetime
    tracker: TrackerOut
    strategies: list[StrategyResultsOut]
    reasons: list[ReasonResultsOut]
    regimes: list[RegimeResultsOut]


class RegimeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    market: str
    closes_at: datetime
    version: str
    close: float
    ema20: float
    ema50: float
    sma200: float | None
    volatility_14d: float
    volatility_ratio: float
    trend: str
    volatility: str
    unstable: bool


class PermitOut(BaseModel):
    """One strategy in one kind of market."""

    model_config = ConfigDict(from_attributes=True)

    market: str
    strategy_key: str
    strategy_name: str
    recorded_only: bool = Field(description="A detector: no engine or mode uses it")
    side: str
    kind: str = Field(description="trend or volatility")
    regime: str
    verdict: str = Field(description="passed, candidate, failed or few")
    trades: int
    weeks: int
    mean_r: float | None
    low_r: float | None
    win_rate: float | None
    random_r: float | None
    checks: dict[str, bool | None]
    details: dict[str, Any]


class RegimeNowOut(BaseModel):
    market: str
    closes_at: datetime
    trend: str
    volatility: str
    unstable: bool


class RegimeRunOut(BaseModel):
    state: Literal["running", "failed"]
    stage: str
    error: str | None
    updated_at: datetime


class PermitsOut(BaseModel):
    enabled: bool
    run: RegimeRunOut | None = Field(description="the run that is going on, or the last one when it failed")
    version: str
    measured_at: datetime | None
    data_from: datetime | None
    data_to: datetime | None
    older_measured: list[str] = Field(description="markets whose years 2020 to 2023 have been measured")
    now: list[RegimeNowOut]
    permits: list[PermitOut]


def _fields(r: Opportunity, category: OpportunityCategory | None) -> dict[str, Any]:
    ours = ("strategy_name", "category", "through")
    known = {n: getattr(r, n) for n in OpportunityOut.model_fields if n not in ours}
    told = category is not None and category.told_as is not None
    return known | {
        "strategy_name": name_of(r.strategy),
        "category": category.category if category is not None else None,
        "through": sorted(results.ways(r.refs, told, mo.TRIALS)),
    }


def _results(row: Any) -> dict[str, Any]:
    return dict(row) | {"enough": row["closed"] >= MIN_TRADES}


def _before(value: str | None) -> tuple[datetime, int] | None:
    if value is None:
        return None
    try:
        at, last = value.split("_")
        return datetime.fromtimestamp(int(at) / 1000, UTC), int(last)
    except (ValueError, OverflowError, OSError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "before: not a page of this list") from exc


@router.get("/api/opportunities", response_model=OpportunityPageOut)
async def opportunities(
    session: SessionDep,
    _: ReadRole,
    market: Market | None = None,
    strategy: Annotated[str | None, Query(max_length=30)] = None,
    verdict: Literal["issued", "rejected"] | None = None,
    state: Literal["waiting", "open", "closed", "missed"] | None = None,
    symbol: Annotated[str | None, Query(pattern=r"^[A-Z0-9]{2,30}$")] = None,
    signal: Annotated[bool | None, Query(description="Whether it became a signal that was sent")] = None,
    days: Days = 30,
    before: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> OpportunityPageOut:
    """Every setup the strategies found, newest first, whether it became a signal or not."""
    rows = await orepo.page(
        session,
        market=market,
        strategy=strategy,
        verdict=verdict,
        state=state,
        symbol=symbol,
        signal=None if signal is None else (signal, mo.TRIALS),
        since=datetime.now(UTC) - timedelta(days=days),
        before=_before(before),
        limit=limit,
    )
    sorted_as = await crepo.categories_of(session, [r.id for r in rows])
    last = rows[-1] if len(rows) == limit else None
    return OpportunityPageOut(
        items=[OpportunityOut(**_fields(r, sorted_as.get(r.id))) for r in rows],
        next=f"{int(last.signal_at.timestamp() * 1000)}_{last.id}" if last else None,
    )


@router.get("/api/opportunities/summary", response_model=SummaryOut)
async def summary(
    session: SessionDep, _: ReadRole, market: Market | None = None, days: Days = 30
) -> SummaryOut:
    """How many were found and refused, by what, and how those ended."""
    since = datetime.now(UTC) - timedelta(days=days)
    worker = (await orepo.states(session)).get("worker")
    return SummaryOut(
        since=since,
        tracker=TrackerOut(
            running=worker is not None and datetime.now(UTC) - worker.updated_at < QUIET,
            looked_until=worker.at if worker else None,
            details=worker.details if worker else {},
        ),
        strategies=[
            StrategyResultsOut(**_results(r), strategy_name=name_of(r["strategy"]))
            for r in await orepo.by_strategy(session, since, market)
        ],
        reasons=[ReasonResultsOut(**_results(r)) for r in await orepo.by_reason(session, since, market)],
        regimes=[RegimeResultsOut(**_results(r)) for r in await orepo.by_regime(session, since, market)],
    )


@router.get("/api/opportunities/categories")
async def categories(session: SessionDep, settings: SettingsDep, _: ReadRole) -> dict[str, Any]:
    """Which strategies may give an OPPORTUNITY or HIGH CONVICTION in the market of now, and what the category
    step did in the last seven days."""
    return await categories_now(session, settings, datetime.now(UTC))


@router.get("/api/opportunities/{opportunity_id}", response_model=OpportunityDetailOut)
async def opportunity(session: SessionDep, _: ReadRole, opportunity_id: int) -> OpportunityDetailOut:
    """One opportunity with every stage it went through."""
    r = await session.get(Opportunity, opportunity_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such opportunity")
    stages = [StageOut.model_validate(e) for e in await orepo.events_of(session, opportunity_id)]
    c = (await crepo.categories_of(session, [r.id])).get(r.id)
    return OpportunityDetailOut(
        **_fields(r, c),
        **{n: getattr(r, n) for n in ("atr", "facts", "costs", "detector", "followed_to")},
        stages=stages,
        category_now=c.current if c else None,
        category_reasons=c.reasons if c else [],
        evidence=c.evidence if c else {},
    )


@router.get("/api/regime", response_model=list[RegimeOut])
async def regime(
    session: SessionDep, _: ReadRole, market: Market = "spot", days: Days = 90
) -> list[RegimeOut]:
    """What kind of market it was after each daily close of BTC, oldest first."""
    rows = await orepo.regimes(session, market, datetime.now(UTC) - timedelta(days=days))
    return [RegimeOut.model_validate(r) for r in rows]


def _strategy_name(key: str) -> str:
    if not key.startswith("mode:"):
        return name_of(key)
    mode = key.removeprefix("mode:")
    return MODE_NAMES.get(mode) or APART_NAMES.get(mode, mode)


def _regime_run(settings: Settings) -> RegimeRunOut | None:
    """What the run wrote about itself. One that was cut off keeps saying ``running``, so an old file does not
    count."""
    said = read_status(settings.data_dir, "regimes")
    if said is None or said.get("state") not in ("running", "failed"):
        return None
    try:
        run = RegimeRunOut.model_validate({k: said.get(k) for k in RegimeRunOut.model_fields})
    except ValidationError:
        return None
    return None if run.state == "running" and datetime.now(UTC) - run.updated_at > RUN_SILENT else run


@router.get("/api/regime/permits", response_model=PermitsOut)
async def permits(session: SessionDep, settings: SettingsDep, _: ReadRole) -> PermitsOut:
    """Which strategy earned in which kind of market, by the newest weekly test. The signal
    categories go by it."""
    rows = await drepo.newest_permits(session, pm.VERSION, RECENT)
    older = await drepo.newest_permits(session, pm.VERSION, OLDER)
    order = {c: i for i, c in enumerate(pm.CELLS)}
    rows.sort(key=lambda r: (r.market, r.strategy_key, order[(r.kind, r.regime)]))
    now = []
    for market in ("spot", "futures"):
        days = await orepo.regimes(session, market, datetime.now(UTC) - timedelta(days=3))
        if days:
            fields = RegimeNowOut.model_fields
            now.append(RegimeNowOut.model_validate({k: getattr(days[-1], k) for k in fields}))
    ours = ("strategy_name", "recorded_only")
    return PermitsOut(
        enabled=settings.regime_tests_enabled,
        run=_regime_run(settings),
        version=pm.VERSION,
        measured_at=max((r.created_at for r in rows), default=None),
        data_from=min((r.data_from for r in rows), default=None),
        data_to=max((r.data_to for r in rows), default=None),
        older_measured=sorted({r.market for r in older}),
        now=now,
        permits=[
            PermitOut.model_validate(
                {k: getattr(r, k) for k in PermitOut.model_fields if k not in ours}
                | {
                    "strategy_name": _strategy_name(r.strategy_key),
                    "recorded_only": r.strategy_key in DETECTORS,
                }
            )
            for r in rows
        ],
    )


# ------------------------------------------------------------------------------------------- the evaluation
def _ms(at: datetime | None) -> int | None:
    return int(at.timestamp() * 1000) if at is not None else None


def _evaluate(rows: Sequence[Any]) -> dict[str, Any]:
    found = results.evaluate(
        [
            results.Row(
                market=r["market"],
                side=r["side"],
                strategy=r["strategy"],
                timeframe=r["timeframe"],
                trend=r["regime_trend"],
                volatility=r["regime_volatility"],
                category=r["category"],
                through=results.ways(r["refs"], r["told_as"] is not None, mo.TRIALS),
                reasons=results.refusals(r["reasons"], r["refs"], r["category_reasons"] or ()),
                state=r["state"],
                signal_ms=_ms(r["signal_at"]) or 0,
                end_ms=_ms(r["ended_at"]),
                entered=r["entry_at"] is not None,
                exit_reason=r["exit_reason"],
                result=r["result"],
                result_r=r["result_r"],
            )
            for r in rows
        ]
    )
    for g in found["groups"]["strategy"]:
        g["name"] = name_of(g["value"])
    return found | {"first_at": rows[0]["signal_at"] if rows else None}


@router.get("/api/performance/opportunities")
async def evaluation(
    request: Request, session: SessionDep, settings: SettingsDep, _: ReadRole, market: Market | None = None
) -> dict[str, Any]:
    """What became of every opportunity since the tracker runs: how far they came, how they ended by strategy,
    side, timeframe, kind of market and category, and whether a filter is too strict. Averages are null until
    30 have ended, and a filter is judged after 100 in 12 different weeks that it alone kept back."""
    worker = (await orepo.states(session)).get("worker")
    step = await crepo.state(session)
    if not hasattr(request.app.state, "evaluated"):
        request.app.state.evaluated = {}
    known: dict[tuple[Any, ...], dict[str, Any]] = request.app.state.evaluated
    key = (market, worker.at if worker else None, step.at if step else None)  # it changes once an hour
    if key not in known:
        rows = await orepo.for_evaluation(session, market)
        while len(known) >= 6:
            known.pop(next(iter(known)))
        known[key] = await asyncio.to_thread(_evaluate, rows)
    since = datetime.now(UTC) - timedelta(days=7)
    listed, complete = await crepo.became(session, since)
    return known[key] | {
        "tracker": {
            "enabled": settings.opportunities_enabled,
            "running": worker is not None and datetime.now(UTC) - worker.updated_at < QUIET,
            "looked_until": worker.at if worker else None,
            "failed": len((worker.details or {}).get("failed", {})) if worker else 0,
        },
        "categories": {
            "enabled": settings.categories_enabled and settings.opportunities_enabled,
            "listed": listed,
            "complete": complete,
        },
    }
