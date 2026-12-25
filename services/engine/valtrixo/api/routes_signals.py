"""Live signals, live strategy settings and Telegram alerts (phase 4)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, select

from valtrixo.ai.crypto import KeyBox, KeyBoxError, key_hint
from valtrixo.alerts import layout
from valtrixo.alerts.telegram import TelegramClient, TelegramError
from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep, WriteRole
from valtrixo.api.routes_backtest import ExitPlanIn
from valtrixo.core.timeframes import DAY_MS
from valtrixo.db.models import (
    AIPrediction,
    AlertSettings,
    Asset,
    Signal,
    SignalEngineState,
    SignalEvent,
    Strategy,
)
from valtrixo.decision import weekly
from valtrixo.paper.live import OPEN_STATES, ensure_live_rows
from valtrixo.risk import engine as risk_engine
from valtrixo.signals.exits import PRESETS, ExitPlan
from valtrixo.signals.strategies import STRATEGIES

router = APIRouter(prefix="/api", tags=["signals"])


def _s(x: Any) -> str | None:
    return format(x, "f") if x is not None else None


def _telegram(request: Request) -> TelegramClient:
    factory = getattr(request.app.state, "telegram_factory", None)
    return factory() if factory else TelegramClient()


def _signal_out(sig: Signal, symbol: str, strategy: Strategy, pred: AIPrediction | None) -> dict[str, Any]:
    spec = STRATEGIES.get(strategy.name)
    pos = sig.position or {}
    return {
        "id": sig.id,
        "symbol": symbol,
        "strategy": strategy.name,
        "strategy_name": spec.spec.name if spec else strategy.name,
        "strategy_version": strategy.version,
        "state": sig.state,
        "market": sig.market,
        "side": sig.side,
        "created_at": sig.created_at,
        "data_as_of": sig.data_as_of,
        "expires_at": sig.expires_at,
        "source": sig.source,
        "engine_version": sig.engine_version,
        "entry_low": _s(sig.entry_low),
        "entry_high": _s(sig.entry_high),
        "entry_until": sig.entry_until,
        "score": float(sig.score),
        "score_breakdown": sig.score_breakdown if sig.source == "engine" else None,
        "forecast": sig.forecast,
        "risks": sig.risks,
        "closed_at": sig.closed_at,
        "price_at_signal": _s(sig.current_price),
        "entry_price": pos.get("entry_price"),
        "stop_loss": _s(sig.stop_loss),
        "current_stop": pos.get("next_stop") or pos.get("stop"),
        "take_profits": [_s(x) for x in (sig.tp1, sig.tp2, sig.tp3) if x is not None],
        "risk_reward": _s(sig.risk_reward),
        "exit_plan": sig.exit_plan,
        "exit_plan_label": ExitPlan.from_dict(sig.exit_plan).label()
        if sig.exit_plan.get("take_profits")
        else None,
        "sizing": sig.sizing if (sig.sizing or {}).get("quantity") else None,
        "risk_engine": risk_engine.verdict_of(sig),
        "explanation": sig.explanation,
        "timeframe_confirmation": sig.timeframe_confirmation,
        "targets_hit": pos.get("targets_hit", []),
        "result_r": _s(sig.result_r),
        "result_pct": _s(sig.result_pct),
        "paper_journal_id": sig.paper_journal_id,
        "ai": (
            {
                "id": pred.id,
                "action": pred.action,
                "status": pred.status,
                "confidence": pred.confidence,
                "summary": pred.summary,
                "model": pred.model,
            }
            if pred
            else None
        ),
    }


@router.get("/signals")
async def list_signals(
    session: SessionDep,
    _: ReadRole,
    status_filter: Annotated[Literal["open", "closed", "all"], Query(alias="status")] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    q = (
        select(Signal, Asset.symbol, Strategy, AIPrediction)
        .join(Asset, Asset.id == Signal.asset_id)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .outerjoin(AIPrediction, AIPrediction.id == Signal.ai_prediction_id)
        .order_by(desc(Signal.created_at), desc(Signal.id))
        .limit(limit)
    )
    if status_filter == "open":
        q = q.where(Signal.state.in_(OPEN_STATES))
    elif status_filter == "closed":
        q = q.where(Signal.state.not_in(OPEN_STATES))
    rows = (await session.execute(q)).all()
    all_rows = (
        await session.execute(
            select(Strategy.name, Signal.state, Signal.result_r)
            .join(Strategy, Strategy.id == Signal.strategy_id)
            .where(Signal.source == "strategy")  # the engine's results are in /api/performance/signals
        )
    ).all()
    stats: dict[str, dict[str, Any]] = {}
    for name, state, r in all_rows:
        st = stats.setdefault(name, {"signals": 0, "open": 0, "closed": 0, "wins": 0, "total_r": 0.0})
        st["signals"] += 1
        if state in OPEN_STATES:
            st["open"] += 1
        elif r is not None:
            st["closed"] += 1
            st["wins"] += float(r) > 0
            st["total_r"] += float(r)
    for st in stats.values():
        st["win_rate_pct"] = round(st["wins"] / st["closed"] * 100, 1) if st["closed"] else None
        st["avg_r"] = round(st["total_r"] / st["closed"], 3) if st["closed"] else None
        st["total_r"] = round(st["total_r"], 3)
    return {"signals": [_signal_out(s, sym, strat, pred) for s, sym, strat, pred in rows], "stats": stats}


@router.get("/signals/{signal_id}")
async def get_signal(signal_id: int, session: SessionDep, _: ReadRole) -> dict[str, Any]:
    q = (
        select(Signal, Asset.symbol, Strategy, AIPrediction)
        .join(Asset, Asset.id == Signal.asset_id)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .outerjoin(AIPrediction, AIPrediction.id == Signal.ai_prediction_id)
        .where(Signal.id == signal_id)
    )
    row = (await session.execute(q)).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sinyal tidak ditemukan")
    events = (
        (
            await session.execute(
                select(SignalEvent).where(SignalEvent.signal_id == signal_id).order_by(SignalEvent.id)
            )
        )
        .scalars()
        .all()
    )
    return _signal_out(*row) | {
        "events": [
            {
                "from_state": e.from_state,
                "to_state": e.to_state,
                "occurred_at": e.occurred_at,
                "price": _s(e.price),
                "reason": e.reason,
            }
            for e in events
        ],
        "indicator_snapshot": row[0].indicator_snapshot,
    }


# ------------------------------------------------------------------------------------- live strategies
class LiveStrategyIn(BaseModel):
    enabled: bool
    market: Literal["spot", "futures"] | None = None  # omitted = keep
    preset: str | None = None
    exit_plan: ExitPlanIn | None = None
    paper_trading: bool = True
    ai_second_opinion: bool = False
    alerts: bool = True


@router.get("/live/strategies")
async def live_strategies(session: SessionDep, _: ReadRole) -> dict[str, Any]:
    rows = await ensure_live_rows(session)
    await session.commit()
    state = await session.get(SignalEngineState, 1)
    return {
        "strategies": [
            {
                "key": key,
                "name": s.spec.name,
                "version": s.spec.version,
                "entry_timeframe": s.spec.entry_timeframe.value,
                "side": s.spec.side,
                "market": rows[key].market,
                "markets": list(s.spec.markets),
                "category": s.spec.category,
                "enabled": rows[key].enabled,
                "exit_plan": rows[key].exit_plan,
                "exit_plan_label": ExitPlan.from_dict(rows[key].exit_plan).label(),
                "paper_trading": rows[key].paper_trading,
                "ai_second_opinion": rows[key].ai_second_opinion,
                "alerts": rows[key].alerts,
            }
            for key, s in STRATEGIES.items()
        ],
        "presets": {k: v.label() for k, v in PRESETS.items()},
        "engine": {
            "last_bar_open": state.last_bar_open if state else None,
            "last_run_at": state.last_run_at if state else None,
            "last_error": state.last_error if state else None,
            "details": state.details if state else {},
        },
    }


@router.put("/live/strategies/{key}")
async def put_live_strategy(
    key: str, body: LiveStrategyIn, session: SessionDep, r: ReadRole, _: WriteRole
) -> dict[str, Any]:
    if key not in STRATEGIES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "strategi tidak dikenal")
    rows = await ensure_live_rows(session)
    row = rows[key]
    market = body.market or row.market
    if STRATEGIES[key].spec.side == "short" and market != "futures":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "strategi short hanya jalan di market futures"
        )
    if market not in STRATEGIES[key].spec.markets:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{STRATEGIES[key].spec.name} hanya jalan di market {STRATEGIES[key].spec.markets[0]}",
        )
    row.market = market
    if body.exit_plan is not None:
        try:
            row.exit_plan = ExitPlan.from_dict(body.exit_plan.model_dump()).to_dict()
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    elif body.preset is not None:
        name = STRATEGIES[key].spec.default_preset if body.preset == "default" else body.preset
        if name not in PRESETS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"preset {body.preset} tidak dikenal")
        row.exit_plan = PRESETS[name].to_dict()
    row.enabled, row.paper_trading = body.enabled, body.paper_trading
    row.ai_second_opinion, row.alerts = body.ai_second_opinion, body.alerts
    await session.commit()
    return await live_strategies(session, r)


# ----------------------------------------------------------------------------------------------- alerts
class TelegramIn(BaseModel):
    token: str | None = Field(default=None, min_length=20, max_length=120)
    chat_id: str | None = Field(default=None, max_length=40, pattern=r"^-?\d{1,20}$")
    enabled: bool = True
    notify_signals: bool = True
    notify_exits: bool = True
    notify_decisions: bool | None = None  # omitted = keep
    notify_weekly: bool | None = None
    notify_trial: bool | None = None
    notify_high: bool | None = None
    notify_chance: bool | None = None
    notify_watch: bool | None = None

    @field_validator("token")
    @classmethod
    def _token_shape(cls, v: str | None) -> str | None:
        if v is not None and (":" not in v or any(c.isspace() for c in v)):
            raise ValueError("a bot token looks like 123456789:ABC... (copy it from @BotFather)")
        return v


async def _alert_row(session: SessionDep) -> AlertSettings:
    row = await session.get(AlertSettings, 1)
    if row is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "alert settings missing: run the migrations")
    return row


def _box(settings: Any) -> KeyBox:
    try:
        return KeyBox(settings.ai_key_encryption_secret)
    except KeyBoxError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc


@router.get("/alerts/settings")
async def alert_settings(session: SessionDep, settings: SettingsDep, _: ReadRole) -> dict[str, Any]:
    row = await _alert_row(session)
    return {
        "telegram_configured": row.telegram_token_encrypted is not None,
        "token_hint": row.telegram_token_hint,
        "chat_id": row.telegram_chat_id,
        "enabled": row.enabled,
        "notify_signals": row.notify_signals,
        "notify_exits": row.notify_exits,
        "notify_decisions": row.notify_decisions,
        "notify_weekly": row.notify_weekly,
        "notify_trial": row.notify_trial,
        "notify_high": row.notify_high,
        "notify_chance": row.notify_chance,
        "notify_watch": row.notify_watch,
        "categories_enabled": settings.categories_enabled and settings.opportunities_enabled,
        "encryption_ready": len(settings.ai_key_encryption_secret) >= 32,
    }


@router.put("/alerts/telegram")
async def put_telegram(
    body: TelegramIn, request: Request, session: SessionDep, settings: SettingsDep, r: ReadRole, _: WriteRole
) -> dict[str, Any]:
    row = await _alert_row(session)
    if body.token is not None:
        try:
            await _telegram(request).bot_name(body.token)
        except TelegramError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        row.telegram_token_encrypted = _box(settings).encrypt("telegram", body.token)
        row.telegram_token_hint = key_hint(body.token)
    if body.chat_id is not None:
        row.telegram_chat_id = body.chat_id
    if body.enabled and not row.telegram_token_encrypted:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "simpan token bot dulu")
    row.enabled, row.notify_signals, row.notify_exits = body.enabled, body.notify_signals, body.notify_exits
    if body.notify_decisions is not None:
        row.notify_decisions = body.notify_decisions
    if body.notify_weekly is not None:
        row.notify_weekly = body.notify_weekly
    if body.notify_trial is not None:
        row.notify_trial = body.notify_trial
    if body.notify_high is not None:
        row.notify_high = body.notify_high
    if body.notify_chance is not None:
        row.notify_chance = body.notify_chance
    if body.notify_watch is not None:
        row.notify_watch = body.notify_watch
    await session.commit()
    return await alert_settings(session, settings, r)


async def _token(session: SessionDep, settings: Any) -> tuple[AlertSettings, str]:
    row = await _alert_row(session)
    if not row.telegram_token_encrypted:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "simpan token bot dulu")
    try:
        return row, _box(settings).decrypt("telegram", row.telegram_token_encrypted)
    except KeyBoxError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post("/alerts/telegram/detect-chat")
async def detect_chat(
    request: Request, session: SessionDep, settings: SettingsDep, r: ReadRole, _: WriteRole
) -> dict[str, Any]:
    row, token = await _token(session, settings)
    try:
        found = await _telegram(request).latest_chat(token)
    except TelegramError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    if found is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "belum ada pesan: buka bot kamu di Telegram, kirim pesan apa saja "
            "(misalnya /start), lalu coba lagi",
        )
    row.telegram_chat_id = found[0]
    await session.commit()
    return await alert_settings(session, settings, r) | {"chat_name": found[1]}


async def _send_now(request: Request, session: SessionDep, settings: Any, text: str) -> None:
    row, token = await _token(session, settings)
    if not row.telegram_chat_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cari chat dulu (langkah 2)")
    try:
        await _telegram(request).send(token, row.telegram_chat_id, text)
    except TelegramError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.post("/alerts/telegram/test")
async def test_telegram(
    request: Request, session: SessionDep, settings: SettingsDep, _: WriteRole
) -> dict[str, Any]:
    text = layout.message(
        layout.title(layout.GOOD, "Telegram sudah terhubung"), "Kabar dari Valtrixo akan muncul di chat ini."
    )
    await _send_now(request, session, settings, text)
    return {"ok": True}


@router.post("/alerts/telegram/recap")
async def send_recap(
    request: Request, session: SessionDep, settings: SettingsDep, _: WriteRole
) -> dict[str, Any]:
    """The recap of the seven days up to the last daily close, now. Monday's still comes on Monday."""
    end = (int(datetime.now(UTC).timestamp() * 1000) - weekly.SETTLE_MS) // DAY_MS * DAY_MS
    await _send_now(request, session, settings, weekly.text(await weekly.collect(session, settings, end)))
    return {"ok": True}


@router.delete("/alerts/telegram", status_code=status.HTTP_204_NO_CONTENT)
async def delete_telegram(session: SessionDep, _: WriteRole) -> Response:
    row = await _alert_row(session)
    row.telegram_token_encrypted = row.telegram_token_hint = row.telegram_chat_id = None
    row.enabled = False
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
