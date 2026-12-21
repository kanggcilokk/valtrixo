"""AI analyst: provider keys (write-only), settings, analysis requests and the prediction log."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, select

from valtrixo.ai import service as ai
from valtrixo.ai.context import ContextError
from valtrixo.ai.crypto import KeyBoxError
from valtrixo.ai.providers import SUGGESTED_MODELS, AIClient, Provider, ProviderError
from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep, WriteRole
from valtrixo.core.timeframes import Timeframe
from valtrixo.db.models import AIOutlook, AIPrediction

router = APIRouter(prefix="/api/ai", tags=["ai"])


class AISettingsIn(BaseModel):
    active_provider: Literal["openai", "anthropic"] | None = None
    language: Literal["id", "en"] = "id"
    daily_request_limit: int = Field(default=30, ge=1, le=1000)
    max_output_tokens: int = Field(default=4000, ge=256, le=32000)


class KeyIn(BaseModel):
    api_key: str | None = Field(default=None, min_length=20, max_length=400)
    model: str = Field(min_length=2, max_length=100, pattern=r"^[A-Za-z0-9._:\-/]+$")

    @field_validator("api_key")
    @classmethod
    def _no_spaces(cls, v: str | None) -> str | None:
        if v is not None and (v != v.strip() or any(c.isspace() for c in v)):
            raise ValueError("the API key must not contain spaces")
        return v


class AnalyzeIn(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z0-9]{2,20}USDT$")
    provider: Literal["openai", "anthropic"] | None = None


class OutlookIn(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z0-9]{2,20}USDT$")
    timeframe: Literal["15m", "1h", "4h", "1d"] = "1h"
    provider: Literal["openai", "anthropic"] | None = None


def _client(request: Request, settings: Any) -> AIClient:
    factory = getattr(request.app.state, "ai_client_factory", None)
    return factory() if factory else AIClient(ai.provider_config(settings))


def _prediction_out(p: AIPrediction) -> dict[str, Any]:
    def s(x: Any) -> str | None:
        return format(x, "f") if x is not None else None

    return {
        "id": p.id,
        "created_at": p.created_at,
        "provider": p.provider,
        "model": p.model,
        "symbol": p.symbol,
        "data_as_of": p.data_as_of,
        "price_at_request": s(p.price_at_request),
        "status": p.status,
        "action": p.action,
        "confidence": p.confidence,
        "entry": s(p.entry),
        "stop_loss": s(p.stop_loss),
        "take_profits": p.take_profits,
        "max_hold_hours": s(p.max_hold_hours),
        "summary": p.summary,
        "reasons": p.reasons,
        "risks": p.risks,
        "invalidation": p.invalidation,
        "check_reasons": p.check_reasons,
        "check_warnings": p.check_warnings,
        "sizing": p.sizing,
        "input_tokens": p.input_tokens,
        "output_tokens": p.output_tokens,
        "latency_ms": p.latency_ms,
        "error": p.error,
        "outcome": p.outcome,
        "outcome_at": p.outcome_at,
        "outcome_return_pct": s(p.outcome_return_pct),
        "mfe_pct": s(p.mfe_pct),
        "mae_pct": s(p.mae_pct),
    }


def _outlook_out(o: AIOutlook) -> dict[str, Any]:
    def s(x: Any) -> str | None:
        return format(x, "f") if x is not None else None

    return {
        "id": o.id,
        "created_at": o.created_at,
        "provider": o.provider,
        "model": o.model,
        "symbol": o.symbol,
        "timeframe": o.timeframe,
        "horizon_hours": float(o.horizon_hours),
        "data_as_of": o.data_as_of,
        "price_at_request": s(o.price_at_request),
        "band_pct": float(o.band_pct) if o.band_pct is not None else None,
        "status": o.status,
        "direction": o.direction,
        "confidence": o.confidence,
        "summary": o.summary,
        "reasons": o.reasons,
        "risks": o.risks,
        "support_levels": o.support_levels,
        "resistance_levels": o.resistance_levels,
        "invalidation_price": s(o.invalidation_price),
        "invalidation": o.invalidation,
        "input_tokens": o.input_tokens,
        "output_tokens": o.output_tokens,
        "latency_ms": o.latency_ms,
        "error": o.error,
        "outcome": o.outcome,
        "correct": o.correct,
        "outcome_at": o.outcome_at,
        "outcome_return_pct": s(o.outcome_return_pct),
        "max_up_pct": s(o.max_up_pct),
        "max_down_pct": s(o.max_down_pct),
    }


@router.get("/settings")
async def get_ai_settings(session: SessionDep, settings: SettingsDep, _: ReadRole) -> dict[str, Any]:
    cfg = await ai.ai_settings(session)
    keys = await ai.provider_keys(session)
    return {
        "active_provider": cfg.active_provider,
        "language": cfg.language,
        "daily_request_limit": cfg.daily_request_limit,
        "max_output_tokens": cfg.max_output_tokens,
        "used_today": await ai.used_today(session, datetime.now(UTC)),
        "encryption_ready": len(settings.ai_key_encryption_secret) >= 32,
        "providers": [
            {
                "provider": p,
                "configured": p in keys,
                "key_hint": keys[p].key_hint if p in keys else None,
                "model": keys[p].model if p in keys else None,
                "updated_at": keys[p].updated_at if p in keys else None,
                "suggested_models": SUGGESTED_MODELS[p],
            }
            for p in ("openai", "anthropic")
        ],
    }


@router.put("/settings")
async def put_ai_settings(
    body: AISettingsIn, session: SessionDep, settings: SettingsDep, w: WriteRole
) -> dict[str, Any]:
    keys = await ai.provider_keys(session)
    if body.active_provider and body.active_provider not in keys:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"save a {body.active_provider} key first")
    cfg = await ai.ai_settings(session)
    cfg.active_provider, cfg.language = body.active_provider, body.language
    cfg.daily_request_limit, cfg.max_output_tokens = body.daily_request_limit, body.max_output_tokens
    await session.commit()
    return await get_ai_settings(session, settings, w)


@router.put("/keys/{provider}")
async def put_key(
    provider: Provider, body: KeyIn, session: SessionDep, settings: SettingsDep, w: WriteRole
) -> dict[str, Any]:
    if provider not in ("openai", "anthropic"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown provider")
    try:
        await ai.save_key(session, settings, provider, body.api_key, body.model)
    except (ai.AIUnavailableError, KeyBoxError) as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE if "SECRET" in str(exc) else 422, str(exc)
        ) from exc
    await session.commit()
    return await get_ai_settings(session, settings, w)


@router.delete("/keys/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_key(provider: Provider, session: SessionDep, _: WriteRole) -> Response:
    if not await ai.delete_key(session, provider):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no key saved for this provider")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/keys/{provider}/models")
async def provider_models(
    provider: Provider, request: Request, session: SessionDep, settings: SettingsDep, _: WriteRole
) -> dict[str, Any]:
    """Checks the saved key by listing the models it can use."""
    try:
        key, _model = await ai.decrypted_key(session, settings, provider)
    except (ai.AIUnavailableError, KeyBoxError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    client = _client(request, settings)
    try:
        models = await client.list_models(provider, key)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    finally:
        await client.aclose()
    return {"provider": provider, "ok": True, "models": models}


@router.post("/analyze")
async def analyze(
    body: AnalyzeIn, request: Request, session: SessionDep, settings: SettingsDep, _: WriteRole
) -> dict[str, Any]:
    client = _client(request, settings)
    try:
        row = await ai.analyze(session, settings, client, body.symbol, body.provider)
        await session.commit()
    except ai.AIRequestFailedError as exc:
        await session.commit()  # keep the failed request in the log
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except (ai.AIUnavailableError, KeyBoxError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except ai.DailyLimitError as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except ContextError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    finally:
        await client.aclose()
    return _prediction_out(row)


@router.get("/predictions")
async def list_predictions(
    session: SessionDep,
    _: ReadRole,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    symbol: Annotated[str | None, Query(pattern=r"^[A-Z0-9]{2,20}USDT$")] = None,
) -> dict[str, Any]:
    q = select(AIPrediction).order_by(desc(AIPrediction.created_at), desc(AIPrediction.id)).limit(limit)
    if symbol:
        q = q.where(AIPrediction.symbol == symbol)
    rows = (await session.execute(q)).scalars().all()
    return {"predictions": [_prediction_out(p) for p in rows], "stats": await ai.prediction_stats(session)}


@router.get("/predictions/{prediction_id}")
async def get_prediction(prediction_id: int, session: SessionDep, _: ReadRole) -> dict[str, Any]:
    row = await session.get(AIPrediction, prediction_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "prediction not found")
    return _prediction_out(row)


@router.post("/outlook")
async def create_outlook(
    body: OutlookIn, request: Request, session: SessionDep, settings: SettingsDep, _: WriteRole
) -> dict[str, Any]:
    """Bullish, bearish or sideways over the next 24 candles of one chart, with key levels."""
    client = _client(request, settings)
    try:
        row = await ai.outlook(
            session, settings, client, body.symbol, Timeframe(body.timeframe), body.provider
        )
        await session.commit()
    except ai.AIRequestFailedError as exc:
        await session.commit()  # keep the failed request in the log
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except (ai.AIUnavailableError, KeyBoxError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except ai.DailyLimitError as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except ContextError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    finally:
        await client.aclose()
    return _outlook_out(row)


@router.get("/outlooks")
async def list_outlooks(
    session: SessionDep,
    _: ReadRole,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    symbol: Annotated[str | None, Query(pattern=r"^[A-Z0-9]{2,20}USDT$")] = None,
) -> dict[str, Any]:
    q = select(AIOutlook).order_by(desc(AIOutlook.created_at), desc(AIOutlook.id)).limit(limit)
    if symbol:
        q = q.where(AIOutlook.symbol == symbol)
    rows = (await session.execute(q)).scalars().all()
    return {
        "outlooks": [_outlook_out(o) for o in rows],
        "stats": await ai.outlook_stats(session),
        "stats_symbol": await ai.outlook_stats(session, symbol) if symbol else None,
    }
