"""The decision engine's output: current decisions with their reasons, their history, strategy records, the
engine's test on history, paper results and the message log; the modes' test and PAPER trades. Read-only."""

from __future__ import annotations

from collections.abc import Container, Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep
from valtrixo.api.routes_forecast import TrainingOut, reported
from valtrixo.api.schemas import DecimalStr
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import AssetDecision, ModeTrade, SetupRecord, SignalEngineState
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import DAILY_BARS
from valtrixo.decision.progress import Progress, progress, trials
from valtrixo.paper.live import OPEN_STATES
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import STRATEGIES

router = APIRouter(tags=["decisions"])
Market = Literal["spot", "futures"]
MIN_RESULTS = 30  # fewer finished trades than this say nothing about the engine
PAPER_DAYS = 14
FINISHED_SHOWN = 20
LINKABLE_FOR = timedelta(days=14)


class DecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    market: Market
    symbol: str
    kind: Literal["pair", "holding", "position"]
    ref_id: int  # the journal entry of a position; the signal a part of a held coin follows, or 0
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


class PaperTradeOut(BaseModel):
    id: int
    market: Market
    symbol: str
    side: Literal["long", "short"]
    state: Literal["waiting", "open", "closed", "missed"]
    signal_at: datetime
    until: (
        datetime | None
    )  # waiting: the entry ends then; open: a short-term trade is closed then at the latest
    price: float  # at the signal; the level of an order
    order: bool  # it starts as a buy order that waits at ``price``
    limit: float | None  # the most such an order may pay
    share_pct: float  # of the PAPER account
    entry_price: float | None
    stop: float | None
    targets: list[float]
    hits: list[str]
    potential: dict[str, Any] | None
    exit_at: datetime | None
    exit_price: float | None
    exit_reason: str | None
    result_pct: float | None  # after costs; so far for an open trade
    followed: bool = False  # the owner recorded a position of their own that follows it


class LinkableOut(BaseModel):
    """A signal that a real trade can say it follows."""

    id: int
    mode: str
    term: Literal["days", "weeks", "trend"]
    market: Market
    symbol: str
    side: Literal["long", "short"]
    state: Literal["waiting", "open", "closed", "missed"]
    signal_at: datetime
    price: float  # at the signal
    stop: float | None
    held: float  # what the owner holds because of it now


class PaperResultsOut(BaseModel):
    closed: int  # finished trades, also those the account had no room for, as in the history test
    win_rate: float | None
    average_pct: float | None
    return_pct: float  # of the PAPER account, open trades included
    max_drawdown_pct: float


class NeedOut(BaseModel):
    code: Literal["history", "days", "trades", "average", "fall"]
    met: bool | None  # null: cannot be judged yet
    have: float | None
    need: float | None


class PaperModeOut(BaseModel):
    mode: str
    market: Market
    term: Literal["days", "weeks", "trend"]
    every_hours: int  # how often it decides
    filtered: bool  # it waits for a healthy market
    active: bool  # may open trades; false for a version that another one replaced
    passed: bool  # its history test, for this version
    started_at: datetime | None
    checked: datetime | None  # the newest daily close it decided on
    strong: bool | None  # BTC above its 200-day average then
    distance_pct: float | None
    since: datetime | None
    note: str | None
    results: PaperResultsOut
    expected: dict[str, float] | None  # what the history test says about the same figures
    ready: bool  # everything in ``needs`` holds: enough to start with real money, small
    needs: list[NeedOut]
    orders: list[PaperTradeOut]  # this morning's buy orders that have not been hit
    listed_at: datetime | None  # the morning of the newest list of orders; null for a mode without orders
    running: list[PaperTradeOut]
    finished: list[PaperTradeOut]  # the newest first


class AverageOut(BaseModel):
    days: int
    value: float
    side: Literal["long", "short"]  # the side of it the close is on


class TrendCoinOut(BaseModel):
    """BTC or ETH by the rule of the mode that is long or short: where it stands and what would change that.
    The prices are for a daily close, with today's averages."""

    symbol: str
    at: datetime  # the daily close it was judged on
    close: float
    averages: list[AverageOut]
    agreed: Literal["long", "short"] | None  # all averages on one side
    agreed_days: int  # for so many daily closes in a row; 0 while they do not
    late: bool  # they have agreed for too long to join: the next trade waits for a new trend
    long_above: float | None  # a close above it is a LONG; null when all agree already
    short_below: float | None
    out_long: float | None  # a close below it ends a LONG; null when it would be over already
    out_short: float | None


class PaperOut(BaseModel):
    enabled: bool
    version: str
    modes: list[PaperModeOut]
    trend: list[TrendCoinOut]  # of the mode ``futures_trend``, whether it passed its test or not
    trials: list[PaperModeOut]  # what the market filter holds back; part of no mode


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
    session: SessionDep,
    settings: SettingsDep,
    _: ReadRole,
    market: Annotated[Market | None, Query()] = None,
    held: Annotated[bool, Query(description="Only held coins and positions, without the pairs")] = False,
) -> DecisionsOut:
    """Current decisions: held coins and positions first, then pairs with an entry open, then by score."""
    now = datetime.now(UTC)
    state = await session.get(SignalEngineState, 1)
    ready = {m: bool(await drepo.newest_records(session, m, dr.ENGINE_VERSION)) for m in ("spot", "futures")}
    rows = [d for d in await drepo.decisions(session, market) if not held or d.kind != "pair"]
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
    stored = [(m, found[mo.row_key(m)]) for m in mo.MODES if mo.row_key(m) in found]
    rows = [r for _m, r in stored]
    keys = {m.key for m, _r in stored}
    return ModesOut(
        version=mo.MODES_VERSION,
        evaluation=reported(worker.get("evaluation"), datetime.now(UTC)),
        measured_at=max((r.created_at for r in rows), default=None),
        # what a mode is compared with can change after its test ran: a daily mode became a spare
        modes=[
            _shown(r.details)
            | {"compare_with": m.of if m.of in keys else None, "unproven": mo.runs_unproven(m.key, r.details)}
            for m, r in stored
        ],
    )


def _shown(details: dict[str, Any]) -> dict[str, Any]:
    """Without the result of every random account, which only the test itself needs."""
    random = details.get("random")
    if not random:
        return details
    return details | {"random": {k: v for k, v in random.items() if k != "totals_pct"}}


def _paper_trade(t: ModeTrade, term: str, followed: Container[int] = ()) -> PaperTradeOut:
    entry_ends = t.signal_at + timedelta(milliseconds=dr.ENTRY_BARS * rec.M15)
    until = None
    if term == "days" and t.state == "waiting":
        until = t.order_until or entry_ends
    elif term == "days" and t.state == "open" and t.entry_at is not None:
        until = t.entry_at + timedelta(hours=dr.TREND_PLAN.max_hold_hours)
    return PaperTradeOut.model_validate(
        {
            "id": t.id,
            "market": t.market,
            "symbol": t.symbol,
            "side": t.side,
            "state": t.state,
            "signal_at": t.signal_at,
            "until": until,
            "price": t.price,
            "order": t.order_until is not None,
            "limit": rec.order_limit(t.price, t.atr) if t.order_until is not None else None,
            "share_pct": t.share * 100,
            "entry_price": t.entry_price,
            "stop": t.stop,
            "targets": t.targets,
            "hits": t.hits,
            "potential": t.potential,
            "exit_at": t.exit_at,
            "exit_price": t.exit_price,
            "exit_reason": t.exit_reason,
            "result_pct": t.result * 100 if t.result is not None else None,
            "followed": t.id in followed,
        }
    )


def _paper_mode(p: Progress, followed: Container[int]) -> PaperModeOut:
    m, state = p.mode, p.state
    shown = [t for t in p.trades if t.taken and not t.only_order]
    orders = [t for t in p.trades if t.taken and t.only_order and t.state == "waiting"]
    ended = sorted(
        (t for t in shown if t.state in ("closed", "missed")),
        key=lambda t: (t.exit_at or t.signal_at, t.id),
        reverse=True,
    )
    return PaperModeOut.model_validate(
        {
            "mode": m.key,
            "market": m.market,
            "term": m.term,
            "every_hours": m.every // HOUR_MS,
            "filtered": m.market_filter,
            "active": p.active,
            "passed": p.passed,
            "started_at": state.started_at if state else None,
            "checked": state.day if state else None,
            "strong": state.strong if state else None,
            "distance_pct": state.distance_pct if state else None,
            "since": state.since if state else None,
            "note": state.note if state else None,
            "results": asdict(p.results),
            "expected": p.expected or None,
            "ready": p.ready,
            "needs": [asdict(x) for x in p.needs],
            "orders": [_paper_trade(t, m.term) for t in orders],
            "listed_at": state.listed_at if state else None,
            "running": [_paper_trade(t, m.term, followed) for t in shown if t.state in mrepo.RUNNING],
            "finished": [_paper_trade(t, m.term) for t in ended[:FINISHED_SHOWN]],
        }
    )


async def _trend(session: AsyncSession) -> list[TrendCoinOut]:
    rule = mo.rule_of("futures_trend")
    out = []
    for symbol in tr.COINS:
        candles = await frepo.closed_candles(session, symbol, Timeframe.D1, limit=DAILY_BARS)
        d1 = Bars.from_candles(Timeframe.D1, candles)
        x = tr.now(d1, rule)
        if x is None:
            continue
        agreed = tr.wanted(x.vote, 0, rule)
        out.append(
            TrendCoinOut(
                symbol=symbol,
                at=datetime.fromtimestamp((int(d1.open_time[-1]) + DAY_MS) / 1000, UTC),
                close=x.close,
                averages=[
                    AverageOut(days=n, value=v, side="long" if side > 0 else "short")
                    for n, v, side in x.averages
                ],
                agreed=None if not agreed else "long" if agreed > 0 else "short",
                agreed_days=x.days,
                late=x.days > tr.JOIN_DAYS,
                long_above=x.long_above,
                short_below=x.short_below,
                out_long=x.out_long,
                out_short=x.out_short,
            )
        )
    return out


@router.get("/api/decisions/paper", response_model=PaperOut)
async def paper(session: SessionDep, settings: SettingsDep, _: ReadRole) -> PaperOut:
    """PAPER trades of the modes that passed their history test, next to what that test promised.
    ``trials`` are the buys the market filter holds back, which belong to no mode."""
    followed = await mrepo.followed(session)
    now = datetime.now(UTC)
    return PaperOut(
        enabled=settings.decision_engine_enabled and settings.modes_paper_enabled,
        version=mo.MODES_VERSION,
        modes=[_paper_mode(p, followed) for p in await progress(session, settings, now)],
        trend=await _trend(session) if settings.futures_enabled else [],
        trials=[_paper_mode(p, followed) for p in await trials(session, settings, now)],
    )


@router.get("/api/decisions/linkable", response_model=list[LinkableOut])
async def linkable(session: SessionDep, _: ReadRole, market: Annotated[Market, Query()]) -> list[LinkableOut]:
    """Signals of the last two weeks, and older ones the owner still holds something of. Newest first."""
    since = datetime.now(UTC) - LINKABLE_FOR
    held = await mrepo.followed(session)
    found = {t.id: t for t in await mrepo.recent(session, mo.MODES_VERSION, market, since, mo.TRIALS)}
    found |= {k: t for k, t in (await mrepo.by_id(session, set(held))).items() if t.market == market}
    return [
        LinkableOut(
            id=t.id,
            mode=t.mode,
            term=mo.term_of(t.mode),
            market=market,
            symbol=t.symbol,
            side="short" if t.side == "short" else "long",
            state=t.state,
            signal_at=t.signal_at,
            price=t.price,
            stop=t.stop,
            held=held.get(t.id, 0.0),
        )
        for t in sorted(found.values(), key=lambda t: t.signal_at, reverse=True)
    ]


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
