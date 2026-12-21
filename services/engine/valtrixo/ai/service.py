"""AI analyst orchestration: settings and keys, one analysis request, and forward scoring."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.ai.checks import CheckResult, check_prediction, score
from valtrixo.ai.context import (
    ContextError,
    build_context,
    check_fresh,
    outlook_context,
    outlook_horizon_hours,
    outlook_system_prompt,
    system_prompt,
    user_prompt,
)
from valtrixo.ai.crypto import KeyBox, key_hint
from valtrixo.ai.providers import PROVIDERS, AIClient, Provider, ProviderConfig, ProviderError
from valtrixo.ai.schema import (
    OUTLOOK_SCHEMA,
    PREDICTION_SCHEMA,
    PredictionParseError,
    parse_outlook,
    parse_prediction,
)
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import MINUTE_MS, Timeframe, ms_to_datetime
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import AIOutlook, AIPrediction, AIProviderKey, AISettings, Asset, MarketCandleForming
from valtrixo.risk.sizing import CostModel, SymbolRules
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import REQUIRED_TFS

log = logging.getLogger("valtrixo.ai")
CANDLE_LIMITS = {Timeframe.M15: 500, Timeframe.H1: 300, Timeframe.H4: 300, Timeframe.D1: 300}


class AIUnavailableError(RuntimeError):
    """The request cannot be sent (no provider, no key, no encryption secret)."""


class DailyLimitError(RuntimeError):
    pass


class AIRequestFailedError(RuntimeError):
    def __init__(self, message: str, prediction_id: int) -> None:
        super().__init__(message)
        self.prediction_id = prediction_id


def provider_config(settings: Settings) -> ProviderConfig:
    return ProviderConfig(
        settings.openai_base_url,
        settings.anthropic_base_url,
        settings.anthropic_api_version,
        settings.ai_request_timeout_seconds,
    )


def keybox(settings: Settings) -> KeyBox:
    if not settings.ai_key_encryption_secret:
        raise AIUnavailableError(
            "Isi AI_KEY_ENCRYPTION_SECRET di server (32+ karakter) supaya key AI bisa disimpan."
        )
    return KeyBox(settings.ai_key_encryption_secret)


# ---------------------------------------------------------------------------------------- settings
async def ai_settings(session: AsyncSession) -> AISettings:
    row = await session.get(AISettings, 1)
    if row is None:
        raise RuntimeError("ai_settings row missing: run `alembic upgrade head`")
    return row


async def provider_keys(session: AsyncSession) -> dict[str, AIProviderKey]:
    rows = (await session.execute(select(AIProviderKey))).scalars().all()
    return {r.provider: r for r in rows}


async def save_key(
    session: AsyncSession, settings: Settings, provider: Provider, api_key: str | None, model: str
) -> AIProviderKey:
    existing = await session.get(AIProviderKey, provider)
    if api_key is None:
        if existing is None:
            raise AIUnavailableError(f"Isi API key {provider} dulu.")
        existing.model = model
        return existing
    encrypted = keybox(settings).encrypt(provider, api_key)
    if existing is None:
        existing = AIProviderKey(
            provider=provider, encrypted_key=encrypted, key_hint=key_hint(api_key), model=model
        )
        session.add(existing)
    else:
        existing.encrypted_key, existing.key_hint, existing.model = encrypted, key_hint(api_key), model
    s = await ai_settings(session)
    if s.active_provider is None:
        s.active_provider = provider
    await session.flush()
    return existing


async def delete_key(session: AsyncSession, provider: Provider) -> bool:
    row = await session.get(AIProviderKey, provider)
    if row is None:
        return False
    await session.delete(row)
    s = await ai_settings(session)
    if s.active_provider == provider:
        others = [p for p in (await provider_keys(session)) if p != provider]
        s.active_provider = others[0] if others else None
    return True


async def decrypted_key(session: AsyncSession, settings: Settings, provider: Provider) -> tuple[str, str]:
    row = await session.get(AIProviderKey, provider)
    if row is None:
        raise AIUnavailableError(f"Belum ada API key {provider} yang tersimpan.")
    return keybox(settings).decrypt(provider, row.encrypted_key), row.model


async def used_today(session: AsyncSession, now: datetime) -> int:
    """AI requests made today (UTC): trade analyses and chart outlooks share one daily limit."""
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total = 0
    for table in (AIPrediction, AIOutlook):
        q = select(func.count()).select_from(table).where(table.created_at >= start)
        total += int((await session.execute(q)).scalar_one())
    return total


# ---------------------------------------------------------------------------------------- analysis
async def _frames(session: AsyncSession, symbol: str) -> dict[Timeframe, Bars]:
    frames = {}
    for tf in REQUIRED_TFS:
        candles = await repo.get_closed_candles(session, symbol, tf, limit=CANDLE_LIMITS[tf])
        frames[tf] = Bars.from_candles(tf, candles)
    return frames


async def _current_price(
    session: AsyncSession, asset: Asset, frames: dict[Timeframe, Bars], now: datetime
) -> float:
    forming = await session.get(MarketCandleForming, (asset.id, Timeframe.M1.value))
    if forming is not None and now - forming.updated_at <= timedelta(minutes=2):
        return float(forming.close)
    return float(frames[Timeframe.M15].close[-1])


async def _provider_and_key(
    session: AsyncSession, settings: Settings, provider: Provider | None, now: datetime
) -> tuple[AISettings, Provider, str, str]:
    cfg = await ai_settings(session)
    chosen: Provider | None = provider or cfg.active_provider  # type: ignore[assignment]
    if chosen not in PROVIDERS:
        raise AIUnavailableError("Pilih AI dan simpan API key-nya dulu di Pengaturan > AI.")
    assert chosen is not None
    key, model = await decrypted_key(session, settings, chosen)
    if await used_today(session, now) >= cfg.daily_request_limit:
        raise DailyLimitError(
            f"Jatah AI hari ini ({cfg.daily_request_limit} request) sudah habis. Reset jam 07.00 WIB."
        )
    return cfg, chosen, key, model


async def analyze(
    session: AsyncSession,
    settings: Settings,
    client: AIClient,
    symbol: str,
    provider: Provider | None = None,
    now: datetime | None = None,
) -> AIPrediction:
    now = now or datetime.now(UTC)
    cfg, chosen, key, model = await _provider_and_key(session, settings, provider, now)
    asset = await trepo.asset_by_symbol(session, symbol)
    if asset is None:
        raise ContextError(f"{symbol} tidak dipantau scanner.")
    frames = await _frames(session, symbol)
    now_ms = int(now.timestamp() * 1000)
    problems = check_fresh(frames, now_ms)
    if problems:
        raise ContextError(
            "Data pasar belum cukup baru, jadi tidak ada yang dikirim ke AI: " + "; ".join(problems)
        )
    price = await _current_price(session, asset, frames, now)
    risk = await trepo.active_risk_settings(session)
    spread = await trepo.latest_spread_bps(session, asset.id)
    context = build_context(
        symbol,
        frames,
        price=price,
        now_ms=now_ms,
        spread_bps=float(spread) if spread is not None else None,
        fee_rate_pct=float(risk.fee_rate_pct),
        slippage_bps=float(risk.slippage_bps),
        risk_per_trade_pct=float(risk.risk_per_trade_pct),
        min_risk_reward=float(risk.min_risk_reward),
    )
    user = user_prompt(context)
    m15 = frames[Timeframe.M15]
    row = AIPrediction(
        provider=chosen,
        model=model,
        symbol=symbol,
        asset_id=asset.id,
        data_as_of=ms_to_datetime(int(m15.close_time[-1]) + 1),
        price_at_request=Decimal(str(price)),
        context_digest=hashlib.sha256(user.encode()).hexdigest(),
        status="error",
    )
    try:
        reply = await client.complete_json(
            chosen, key, model, system_prompt(cfg.language), user, PREDICTION_SCHEMA, cfg.max_output_tokens
        )
        row.input_tokens, row.output_tokens, row.latency_ms = (
            reply.input_tokens,
            reply.output_tokens,
            reply.latency_ms,
        )
        prediction = parse_prediction(reply.text)
    except (ProviderError, PredictionParseError) as exc:
        row.error = str(exc)
        session.add(row)
        await session.flush()
        log.warning("ai.request_failed", extra=ctx(provider=chosen, symbol=symbol, error=str(exc)))
        raise AIRequestFailedError(str(exc), row.id) from exc

    state, _ = await trepo.portfolio_state(session, now)
    costs = CostModel.from_settings(risk.fee_rate_pct, risk.slippage_bps, spread)
    rules = SymbolRules(asset.step_size, asset.min_qty, asset.min_notional, asset.tick_size)
    checked: CheckResult = check_prediction(
        prediction,
        price=price,
        capital=risk.trading_capital,
        limits=trepo.limits_from(risk),
        costs=costs,
        rules=rules,
        portfolio=state,
    )
    buy = prediction.action == "BUY"
    row.status = checked.status
    row.action = prediction.action
    row.confidence = prediction.confidence
    row.entry = Decimal(str(prediction.entry)) if buy else None
    row.stop_loss = Decimal(str(prediction.stop_loss)) if buy else None
    row.take_profits = [t.__dict__ for t in prediction.take_profits] if buy else []
    row.max_hold_hours = Decimal(str(round(prediction.max_hold_hours, 2))) if buy else None
    row.summary, row.reasons, row.risks = prediction.summary, prediction.reasons, prediction.risks
    row.invalidation = prediction.invalidation
    row.check_reasons, row.check_warnings, row.sizing = checked.reasons, checked.warnings, checked.sizing
    row.outcome = "open" if checked.status in ("accepted", "wait") else None
    session.add(row)
    await session.flush()
    log.info(
        "ai.prediction",
        extra=ctx(provider=chosen, symbol=symbol, action=prediction.action, status=row.status),
    )
    return row


# ----------------------------------------------------------------------------------------- outlook
OUTLOOK_TIMEFRAMES = REQUIRED_TFS  # 15m, 1h, 4h, 1d


async def _forming(
    session: AsyncSession, asset: Asset, tf: Timeframe, now: datetime
) -> dict[str, Any] | None:
    row = await session.get(MarketCandleForming, (asset.id, tf.value))
    if row is None or now - row.updated_at > timedelta(minutes=2):
        return None
    return {
        "open_utc": row.open_time.astimezone(UTC).strftime("%m-%d %H:%M"),
        "open": float(row.open),
        "high": float(row.high),
        "low": float(row.low),
        "close": float(row.close),
        "volume": float(row.volume),
        "earlier_minutes_missing": row.is_partial,
    }


async def outlook(
    session: AsyncSession,
    settings: Settings,
    client: AIClient,
    symbol: str,
    timeframe: Timeframe,
    provider: Provider | None = None,
    now: datetime | None = None,
) -> AIOutlook:
    """Ask the AI where one chart is heading over its next 24 candles, and store the answer for scoring."""
    if timeframe not in OUTLOOK_TIMEFRAMES:
        raise ContextError("Prediksi AI tersedia untuk chart 15m, 1h, 4h dan 1d.")
    now = now or datetime.now(UTC)
    cfg, chosen, key, model = await _provider_and_key(session, settings, provider, now)
    asset = await trepo.asset_by_symbol(session, symbol)
    if asset is None:
        raise ContextError(f"{symbol} tidak dipantau scanner.")
    frames = await _frames(session, symbol)
    now_ms = int(now.timestamp() * 1000)
    problems = check_fresh(frames, now_ms)
    if problems:
        raise ContextError(
            "Data pasar belum cukup baru, jadi tidak ada yang dikirim ke AI: " + "; ".join(problems)
        )
    price = await _current_price(session, asset, frames, now)
    chart = frames[timeframe]
    atr = float(ind.atr(chart.high, chart.low, chart.close, 14)[-1])
    context = outlook_context(
        symbol,
        frames,
        timeframe,
        price=price,
        now_ms=now_ms,
        forming=await _forming(session, asset, timeframe, now),
    )
    user = user_prompt(context)
    row = AIOutlook(
        provider=chosen,
        model=model,
        symbol=symbol,
        asset_id=asset.id,
        timeframe=timeframe.value,
        horizon_hours=Decimal(str(outlook_horizon_hours(timeframe))),
        data_as_of=ms_to_datetime(int(chart.close_time[-1]) + 1),
        price_at_request=Decimal(str(price)),
        band_pct=Decimal(str(round(atr / price * 100, 4))) if atr > 0 and price > 0 else None,
        context_digest=hashlib.sha256(user.encode()).hexdigest(),
        status="error",
    )
    try:
        reply = await client.complete_json(
            chosen,
            key,
            model,
            outlook_system_prompt(cfg.language, timeframe),
            user,
            OUTLOOK_SCHEMA,
            cfg.max_output_tokens,
            schema_name="chart_outlook",
        )
        row.input_tokens, row.output_tokens, row.latency_ms = (
            reply.input_tokens,
            reply.output_tokens,
            reply.latency_ms,
        )
        view = parse_outlook(reply.text, price)
    except (ProviderError, PredictionParseError) as exc:
        row.error = str(exc)
        session.add(row)
        await session.flush()
        log.warning("ai.outlook_failed", extra=ctx(provider=chosen, symbol=symbol, error=str(exc)))
        raise AIRequestFailedError(str(exc), row.id) from exc
    row.status, row.direction, row.confidence = "ok", view.direction, view.confidence
    row.summary, row.reasons, row.risks = view.summary, view.reasons, view.risks
    row.support_levels, row.resistance_levels = view.support_levels, view.resistance_levels
    row.invalidation_price = (
        Decimal(str(view.invalidation_price)) if view.invalidation_price is not None else None
    )
    row.invalidation = view.invalidation
    row.outcome = "open"
    session.add(row)
    await session.flush()
    log.info(
        "ai.outlook",
        extra=ctx(provider=chosen, symbol=symbol, timeframe=timeframe.value, direction=view.direction),
    )
    return row


def outlook_result(
    direction: str, price: float, band_pct: float, bars: Bars, horizon_end_ms: int
) -> tuple[str, bool, float, float, float] | None:
    """(outcome, correct, return %, max up %, max down %) from the 15m candles that closed by the horizon's
    end; None when there are none. Up or down needs a move of at least one ATR of the chart (band_pct)."""
    done = bars.close_time < horizon_end_ms
    if not done.any():
        return None
    last = int(done.nonzero()[0][-1])
    ret = (float(bars.close[last]) / price - 1) * 100
    max_up = (float(bars.high[: last + 1].max()) / price - 1) * 100
    max_down = (float(bars.low[: last + 1].min()) / price - 1) * 100
    outcome = "up" if ret >= band_pct else "down" if ret <= -band_pct else "flat"
    correct = {"bullish": "up", "bearish": "down", "sideways": "flat"}[direction] == outcome
    return outcome, correct, ret, max_up, max_down


async def score_outlooks(session: AsyncSession, now: datetime) -> int:
    """Settle outlooks whose horizon has passed. Returns how many were settled."""
    now_ms = int(now.timestamp() * 1000)
    q = select(AIOutlook).where(AIOutlook.outcome == "open").order_by(AIOutlook.created_at).limit(200)
    settled = 0
    for o in (await session.execute(q)).scalars().all():
        start_ms = int(o.created_at.timestamp() * 1000)
        end_ms = start_ms + int(float(o.horizon_hours) * 3_600_000)
        if now_ms < end_ms + 15 * MINUTE_MS:
            continue  # the 15m candle that covers the horizon's end has not closed yet
        candles = await repo.get_closed_candles(
            session, o.symbol, Timeframe.M15, start_ms=start_ms, end_ms=end_ms, limit=5000
        )
        bars = Bars.from_candles(Timeframe.M15, candles)
        res = (
            outlook_result(
                o.direction or "sideways",
                float(o.price_at_request or 0),
                float(o.band_pct or 0),
                bars,
                end_ms,
            )
            if o.price_at_request and len(bars)
            else None
        )
        values: dict[str, Any]
        if res is None:
            if now_ms < end_ms + 24 * 3_600_000:
                continue  # data may still arrive
            values = {"outcome": "no_data", "outcome_at": now}
        else:
            outcome, correct, ret, up, down = res
            values = {
                "outcome": outcome,
                "correct": correct,
                "outcome_at": ms_to_datetime(end_ms),
                "outcome_return_pct": Decimal(str(round(ret, 3))),
                "max_up_pct": Decimal(str(round(up, 3))),
                "max_down_pct": Decimal(str(round(down, 3))),
            }
        await session.execute(update(AIOutlook).where(AIOutlook.id == o.id).values(**values))
        settled += 1
    return settled


async def outlook_stats(session: AsyncSession, symbol: str | None = None) -> dict[str, Any]:
    """Per model: how many outlooks were right, against always naming the most common outcome."""
    q = select(AIOutlook.provider, AIOutlook.model, AIOutlook.outcome, AIOutlook.correct)
    q = q.where(AIOutlook.status == "ok")
    if symbol:
        q = q.where(AIOutlook.symbol == symbol)
    by_model: dict[str, dict[str, Any]] = {}
    for provider, model, outcome, correct in (await session.execute(q)).all():
        m = by_model.setdefault(
            f"{provider}/{model}",
            {
                "outlooks": 0,
                "open": 0,
                "settled": 0,
                "correct": 0,
                "outcomes": {"up": 0, "down": 0, "flat": 0},
            },
        )
        m["outlooks"] += 1
        if outcome == "open":
            m["open"] += 1
        elif outcome in ("up", "down", "flat"):
            m["settled"] += 1
            m["correct"] += bool(correct)
            m["outcomes"][outcome] += 1
    for m in by_model.values():
        n = m["settled"]
        m["hit_rate_pct"] = round(m["correct"] / n * 100, 1) if n else None
        m["naive_hit_rate_pct"] = round(max(m["outcomes"].values()) / n * 100, 1) if n else None
    return by_model


# ----------------------------------------------------------------------------------------- scoring
async def score_pending(session: AsyncSession, now: datetime, cost_per_side: float) -> int:
    """Update forward outcomes of accepted BUYs and WAITs that are still open. Returns how many resolved."""
    now_ms = int(now.timestamp() * 1000)
    q = (
        select(AIPrediction)
        .where(AIPrediction.outcome == "open")
        .order_by(AIPrediction.created_at)
        .limit(200)
    )
    resolved = 0
    for p in (await session.execute(q)).scalars().all():
        created_ms = int(p.created_at.timestamp() * 1000)
        if now_ms - created_ms < 15 * MINUTE_MS:
            continue
        candles = await repo.get_closed_candles(
            session, p.symbol, Timeframe.M15, start_ms=created_ms, limit=1000
        )
        bars = Bars.from_candles(Timeframe.M15, candles)
        tps = p.take_profits or []
        out = score(
            p.action or "WAIT",
            created_ms,
            stop=float(p.stop_loss or 0),
            tp1=float(tps[0]["price"]) if tps else float("inf"),
            max_hold_hours=float(p.max_hold_hours or 0),
            bars=bars,
            now_ms=now_ms,
            cost_per_side=cost_per_side,
        )
        values: dict[str, Any] = {
            "mfe_pct": Decimal(str(out.mfe_pct)) if out.mfe_pct is not None else None,
            "mae_pct": Decimal(str(out.mae_pct)) if out.mae_pct is not None else None,
        }
        if out.outcome != "open":
            resolved += 1
            values |= {
                "outcome": out.outcome,
                "outcome_at": ms_to_datetime(out.resolved_at_ms) if out.resolved_at_ms else now,
                "outcome_return_pct": Decimal(str(out.return_pct)) if out.return_pct is not None else None,
            }
        await session.execute(update(AIPrediction).where(AIPrediction.id == p.id).values(**values))
    return resolved


async def prediction_stats(session: AsyncSession) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(
                AIPrediction.provider,
                AIPrediction.model,
                AIPrediction.status,
                AIPrediction.outcome,
                AIPrediction.outcome_return_pct,
                AIPrediction.confidence,
            )
        )
    ).all()
    by_model: dict[str, dict[str, Any]] = {}
    for provider, model, status, outcome, ret, conf in rows:
        m = by_model.setdefault(
            f"{provider}/{model}",
            {
                "requests": 0,
                "buy_accepted": 0,
                "buy_rejected": 0,
                "wait": 0,
                "errors": 0,
                "tp1": 0,
                "stop": 0,
                "expired": 0,
                "open": 0,
                "returns": [],
                "confidence_wins": [],
                "confidence_losses": [],
            },
        )
        m["requests"] += 1
        key = {"accepted": "buy_accepted", "rejected": "buy_rejected", "wait": "wait", "error": "errors"}[
            status
        ]
        m[key] += 1
        if status == "accepted":
            if outcome in ("tp1", "stop", "expired", "open"):
                m[outcome] += 1
            if ret is not None:
                m["returns"].append(float(ret))
                (m["confidence_wins"] if float(ret) > 0 else m["confidence_losses"]).append(conf or 0)
    out = {}
    for k, m in by_model.items():
        rets = m.pop("returns")
        wins, losses = m.pop("confidence_wins"), m.pop("confidence_losses")
        resolved = m["tp1"] + m["stop"] + m["expired"]
        out[k] = m | {
            "resolved": resolved,
            "tp1_rate_pct": round(m["tp1"] / resolved * 100, 1) if resolved else None,
            "avg_return_pct": round(sum(rets) / len(rets), 3) if rets else None,
            "total_return_pct": round(sum(rets), 3) if rets else None,
            "avg_confidence_winners": round(sum(wins) / len(wins), 1) if wins else None,
            "avg_confidence_losers": round(sum(losses) / len(losses), 1) if losses else None,
        }
    return out
