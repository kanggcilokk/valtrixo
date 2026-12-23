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
from valtrixo.core.timeframes import HOUR_MS, Timeframe
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import AssetDecision, ModeTrade, SetupRecord, SignalEngineState
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import ready as rd
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision.paper_service import PAPER_MODES, active, selected, siblings
from valtrixo.forecast.history import BTC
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
    price: float  # at the signal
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
    term: Literal["days", "weeks"]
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
    term: Literal["days", "weeks"]
    every_hours: int  # how often it decides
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
    running: list[PaperTradeOut]
    finished: list[PaperTradeOut]  # the newest first


class PaperOut(BaseModel):
    enabled: bool
    version: str
    modes: list[PaperModeOut]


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
        modes=[_shown(r.details) | {"compare_with": m.of if m.of in keys else None} for m, r in stored],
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
        until = entry_ends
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


async def _open_days(session: AsyncSession, market: str, start: datetime, now: datetime) -> int:
    """Daily closes since ``start`` with BTC above its 200-day average: days on which a mode could trade."""
    load = frepo.closed_candles if market == "futures" else repo.get_closed_candles
    limit = (now - start).days + mo.MARKET_DAYS + 5
    m = mo.Market.of(Bars.from_candles(Timeframe.D1, await load(session, BTC, Timeframe.D1, limit=limit)))
    return int(m.strong[m.ends > _ms(start)].sum())


def _paper_results(rows: Sequence[ModeTrade], start: datetime | None, now: datetime) -> PaperResultsOut:
    done = [t.result for t in rows if t.state == "closed" and t.result is not None]
    counted = [
        pp.Counted(
            t.value,
            _ms(t.entry_at),
            _ms(t.exit_at) if t.state == "closed" and t.exit_at is not None else None,
            t.result or 0.0,
            [(int(ms), float(x)) for ms, x in t.marks],
        )
        for t in rows
        if t.taken and t.entry_at is not None
    ]
    path = np.array([1.0, *pp.account_days(counted, _ms(start), _ms(now))]) if start else np.array([1.0])
    path = np.append(path, 1 + sum(c.value * c.result for c in counted))
    return PaperResultsOut(
        closed=len(done),
        win_rate=float(np.mean([r > 0 for r in done])) if done else None,
        average_pct=float(np.mean(done)) * 100 if done else None,
        return_pct=float(path[-1] - 1) * 100,
        max_drawdown_pct=float((1 - path / np.maximum.accumulate(path)).max()) * 100,
    )


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


@router.get("/api/decisions/paper", response_model=PaperOut)
async def paper(session: SessionDep, settings: SettingsDep, _: ReadRole) -> PaperOut:
    """PAPER trades of the modes that passed their history test, next to what that test promised."""
    reports = await mrepo.passed_reports(session, mo.MODES_VERSION)
    states = await mrepo.states(session)
    rows = await mrepo.trades(session, mo.MODES_VERSION, PAPER_MODES)
    followed = await mrepo.followed(session)
    now = datetime.now(UTC)
    out = []
    chosen = active(reports)
    open_days: dict[tuple[str, datetime], int] = {}
    for m in selected():
        if m.market == "futures" and not settings.futures_enabled:
            continue
        group = siblings(m.key)
        idle = m.key not in chosen and (m.key != group[0] or any(k in chosen for k in group))
        if idle and not any(t.mode == m.key for t in rows):
            continue  # another version of it runs, and this one never did
        state = states.get(m.key)
        if state is not None and state.version != mo.MODES_VERSION:
            state = None
        report = reports.get(mo.row_key(m))
        mine = [t for t in rows if t.mode == m.key]
        shown = [t for t in mine if t.taken]
        said = report.details if report is not None else {}
        expected = {
            k: float(v)
            for k, v in (
                ("win_rate", said.get("win_rate")),
                ("average_pct", said.get("average_pct")),
                ("max_drawdown_pct", (said.get("account") or {}).get("max_drawdown_pct")),
                ("yearly_pct", (said.get("account") or {}).get("yearly_pct")),
            )
            if v is not None
        }
        start = state.started_at if state else None
        days = 0
        if start is not None:
            if (m.market, start) not in open_days:
                open_days[m.market, start] = await _open_days(session, m.market, start, now)
            days = open_days[m.market, start]
        got = _paper_results(mine, start, now)
        found = rd.needs(
            m.key in chosen,
            days,
            [t.result * 100 for t in mine if t.state == "closed" and t.result is not None],
            got.max_drawdown_pct,
            expected,
        )
        ended = sorted(
            (t for t in shown if t.state in ("closed", "missed")),
            key=lambda t: (t.exit_at or t.signal_at, t.id),
            reverse=True,
        )
        out.append(
            PaperModeOut.model_validate(
                {
                    "mode": m.key,
                    "market": m.market,
                    "term": m.term,
                    "every_hours": m.every // HOUR_MS,
                    "active": m.key in chosen,
                    "passed": report is not None,
                    "started_at": start,
                    "checked": state.day if state else None,
                    "strong": state.strong if state else None,
                    "distance_pct": state.distance_pct if state else None,
                    "since": state.since if state else None,
                    "note": state.note if state else None,
                    "results": got,
                    "expected": expected or None,
                    "ready": rd.ready(found),
                    "needs": [asdict(x) for x in found],
                    "running": [_paper_trade(t, m.term, followed) for t in shown if t.state in mrepo.RUNNING],
                    "finished": [_paper_trade(t, m.term) for t in ended[:FINISHED_SHOWN]],
                }
            )
        )
    enabled = settings.decision_engine_enabled and settings.modes_paper_enabled
    return PaperOut(enabled=enabled, version=mo.MODES_VERSION, modes=out)


@router.get("/api/decisions/linkable", response_model=list[LinkableOut])
async def linkable(session: SessionDep, _: ReadRole, market: Annotated[Market, Query()]) -> list[LinkableOut]:
    """Signals of the last two weeks, and older ones the owner still holds something of. Newest first."""
    since = datetime.now(UTC) - LINKABLE_FOR
    held = await mrepo.followed(session)
    found = {t.id: t for t in await mrepo.recent(session, mo.MODES_VERSION, market, since)}
    found |= {k: t for k, t in (await mrepo.by_id(session, set(held))).items() if t.market == market}
    return [
        LinkableOut(
            id=t.id,
            mode=t.mode,
            term="weeks" if mo.term_of(t.mode) == "weeks" else "days",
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
