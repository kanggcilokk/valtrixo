"""Risk settings, position calculator, risk status and the trading journal."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep, WriteRole
from valtrixo.api.links import check_link
from valtrixo.api.schemas import (
    JournalEntryIn,
    JournalEntryOut,
    JournalEntryPatch,
    JournalListOut,
    JournalStatsOut,
    RiskAlert,
    RiskCalculationIn,
    RiskCalculationOut,
    RiskInputsOut,
    RiskSettingsIn,
    RiskSettingsOut,
    RiskStatusOut,
    TargetOut,
)
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import Asset, FuturesSymbol, ModeTrade, RiskSettings, Signal, TradingJournal
from valtrixo.risk import status as risk_overview
from valtrixo.risk.futures import plan_futures_position
from valtrixo.risk.journal import compute_stats, initial_risk, r_multiple, realized_pnl
from valtrixo.risk.sizing import CostModel, PortfolioState, SymbolRules, plan_long_position

router = APIRouter(prefix="/api")
HUNDRED = Decimal(100)
FUTURE_TOLERANCE = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _pct(part: Decimal, whole: Decimal) -> Decimal | None:
    return (part / whole * HUNDRED).quantize(Decimal("0.01")) if whole > 0 else None


# ------------------------------------------------------------------------------------------ settings
@router.get("/settings/risk", response_model=RiskSettingsOut, tags=["risk"])
async def get_risk_settings(session: SessionDep, _: ReadRole) -> RiskSettingsOut:
    return RiskSettingsOut.model_validate(await trepo.active_risk_settings(session))


@router.put("/settings/risk", response_model=RiskSettingsOut, tags=["risk"])
async def put_risk_settings(body: RiskSettingsIn, session: SessionDep, _: WriteRole) -> RiskSettingsOut:
    values = body.model_dump()
    for optional in (
        "futures_fee_rate_pct",
        "futures_maker_fee_pct",
        "max_leverage",
        "maintenance_margin_pct",
    ):
        if values[optional] is None:
            del values[optional]  # not sent: keep the stored value
    row = await trepo.update_risk_settings(session, values)
    await session.commit()
    return RiskSettingsOut.model_validate(row)


# ------------------------------------------------------------------------------------------ status
@router.get("/risk/status", response_model=RiskStatusOut, tags=["risk"])
async def risk_status(session: SessionDep, _: ReadRole) -> RiskStatusOut:
    settings = await trepo.active_risk_settings(session)
    state, no_stop = await trepo.portfolio_state(session, _now())
    capital = settings.trading_capital
    exposure_pct = _pct(state.open_exposure, capital)
    loss_today = max(Decimal(0), -state.realized_pnl_today)
    daily_limit = capital * settings.daily_loss_limit_pct / HUNDRED
    daily_used = _pct(loss_today, daily_limit)

    alerts: list[RiskAlert] = []
    if capital <= 0:
        alerts.append(
            RiskAlert(level="warning", message="Isi modal trading supaya ukuran posisi bisa dihitung.")
        )
    if daily_used is not None and daily_used >= 100:
        alerts.append(
            RiskAlert(
                level="danger",
                message="Batas rugi harian tercapai. Jangan buka posisi baru sampai 07.00 WIB.",
            )
        )
    elif daily_used is not None and daily_used >= 50:
        alerts.append(
            RiskAlert(level="warning", message=f"{daily_used}% batas rugi hari ini sudah terpakai.")
        )
    if state.open_positions >= settings.max_open_positions:
        alerts.append(
            RiskAlert(
                level="warning", message=f"Jumlah posisi terbuka sudah maksimal ({state.open_positions})."
            )
        )
    if exposure_pct is not None and exposure_pct >= settings.max_portfolio_exposure_pct:
        alerts.append(
            RiskAlert(level="warning", message=f"Eksposur portofolio sudah {exposure_pct}% dari modal.")
        )
    if state.consecutive_losses >= settings.consecutive_loss_warning:
        alerts.append(RiskAlert(level="warning", message=f"Kalah {state.consecutive_losses} kali beruntun."))
    if no_stop:
        alerts.append(
            RiskAlert(level="warning", message=f"{no_stop} trade terbuka belum punya stop loss di jurnal.")
        )
    return RiskStatusOut(
        settings=RiskSettingsOut.model_validate(settings),
        open_positions=state.open_positions,
        open_exposure=state.open_exposure,
        exposure_pct=exposure_pct,
        realized_pnl_today=state.realized_pnl_today,
        daily_loss_used_pct=daily_used,
        consecutive_losses=state.consecutive_losses,
        open_without_stop=no_stop,
        alerts=alerts,
    )


async def _asset(session: AsyncSession, symbol: str, market: str) -> Asset:
    """The asset row of a pair. A futures contract without a Spot pair of the same name (1000PEPEUSDT) gets
    one when it is first used, and is refused as a Spot pair."""
    asset = await trepo.asset_by_symbol(session, symbol)
    if asset is None and market == "futures":
        contract = await session.get(FuturesSymbol, symbol)
        if contract is not None:
            asset = (await frepo.ensure_assets(session, [contract])).get(symbol)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"simbol {symbol} tidak dikenal")
    if market == "spot" and asset.exchange_status == frepo.FUTURES_ONLY:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{symbol} hanya ada di market Futures")
    return asset


# ---------------------------------------------------------------------------------------- calculator
@router.get("/risk/engine", tags=["risk"])
async def risk_engine(session: SessionDep, settings: SettingsDep, _: ReadRole) -> dict[str, Any]:
    """What the Risk Engine sees now (also while it is off), and the live signals it looked at."""
    return await risk_overview.overview(session, settings, _now())


@router.post("/risk/calculate", response_model=RiskCalculationOut, tags=["risk"])
async def risk_calculate(body: RiskCalculationIn, session: SessionDep, _: ReadRole) -> RiskCalculationOut:
    """Size a Spot long, or a futures long or short with a leverage recommendation, from the active risk
    profile, the symbol's exchange rules and open journal trades."""
    asset = await _asset(session, body.symbol, body.market)
    settings = await trepo.active_risk_settings(session)
    state, _no_stop = await trepo.portfolio_state(session, _now())
    spread = (
        body.spread_bps if body.spread_bps is not None else await trepo.latest_spread_bps(session, asset.id)
    )
    rules = SymbolRules(asset.step_size, asset.min_qty, asset.min_notional, asset.tick_size)
    if body.market == "futures":
        return await _futures_calculation(body, session, settings, state, spread, rules)
    if body.side == "short":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "short hanya bisa di market futures")
    try:
        plan = plan_long_position(
            capital=settings.trading_capital,
            entry=body.entry_price,
            stop=body.stop_loss,
            targets=list(body.take_profits),
            limits=trepo.limits_from(settings),
            costs=CostModel.from_settings(settings.fee_rate_pct, settings.slippage_bps, spread),
            rules=rules,
            portfolio=state,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return RiskCalculationOut(
        symbol=body.symbol,
        status=plan.status,
        quantity=plan.quantity,
        notional=plan.notional,
        risk_budget=plan.risk_budget,
        risk_amount=plan.risk_amount,
        risk_pct_of_capital=plan.risk_pct_of_capital,
        price_risk_per_unit=plan.price_risk_per_unit,
        loss_per_unit=plan.loss_per_unit,
        estimated_costs_if_stopped=plan.estimated_costs_if_stopped,
        exposure_after_pct=plan.exposure_after_pct,
        primary_risk_reward=plan.primary_risk_reward,
        targets=[
            TargetOut(
                price=t.price, reward_per_unit=t.reward_per_unit, risk_reward=t.risk_reward, profit=t.profit
            )
            for t in plan.targets
        ],
        caps_applied=plan.caps_applied,
        reasons=plan.reasons,
        warnings=plan.warnings,
        inputs=RiskInputsOut(
            capital=settings.trading_capital,
            risk_per_trade_pct=settings.risk_per_trade_pct,
            fee_rate_pct=settings.fee_rate_pct,
            slippage_bps=settings.slippage_bps,
            spread_bps=spread,
            step_size=asset.step_size,
            min_qty=asset.min_qty,
            min_notional=asset.min_notional,
            tick_size=asset.tick_size,
            open_positions=state.open_positions,
            open_exposure=state.open_exposure,
            realized_pnl_today=state.realized_pnl_today,
            consecutive_losses=state.consecutive_losses,
        ),
    )


async def _futures_calculation(
    body: RiskCalculationIn,
    session: SessionDep,
    settings: RiskSettings,
    state: PortfolioState,
    spread: Decimal | None,
    spot_rules: SymbolRules,
) -> RiskCalculationOut:
    contract = await session.get(FuturesSymbol, body.symbol)
    rules = (
        SymbolRules(contract.step_size, contract.min_qty, contract.min_notional, contract.tick_size)
        if contract
        else spot_rules
    )
    try:
        plan = plan_futures_position(
            capital=settings.trading_capital,
            entry=body.entry_price,
            stop=body.stop_loss,
            targets=list(body.take_profits),
            side=body.side,
            limits=trepo.limits_from(settings),
            costs=CostModel.from_settings(settings.futures_fee_rate_pct, settings.slippage_bps, spread),
            maker_fee_rate=settings.futures_maker_fee_pct / HUNDRED,
            rules=rules,
            portfolio=state,
            max_leverage=settings.max_leverage,
            maintenance_margin=settings.maintenance_margin_pct / HUNDRED,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    warnings = list(plan.warnings)
    if contract is None:
        warnings.append(
            "No USDT-M contract rules stored for this pair yet (the worker loads them); Spot rules were used."
        )
    return RiskCalculationOut(
        symbol=body.symbol,
        status=plan.status,
        quantity=plan.quantity,
        notional=plan.notional,
        risk_budget=plan.risk_budget,
        risk_amount=plan.risk_amount,
        risk_pct_of_capital=plan.risk_pct_of_capital,
        price_risk_per_unit=abs(body.entry_price - body.stop_loss),
        loss_per_unit=plan.loss_per_unit,
        estimated_costs_if_stopped=(plan.loss_per_unit - abs(body.entry_price - body.stop_loss))
        * plan.quantity,
        exposure_after_pct=(
            (state.open_exposure + plan.margin) / settings.trading_capital * HUNDRED
        ).quantize(Decimal("0.01"))
        if settings.trading_capital > 0
        else Decimal(0),
        primary_risk_reward=plan.primary_risk_reward,
        targets=[
            TargetOut(
                price=t.price, reward_per_unit=t.reward_per_unit, risk_reward=t.risk_reward, profit=t.profit
            )
            for t in plan.targets
        ],
        caps_applied=plan.caps_applied,
        reasons=plan.reasons,
        warnings=warnings,
        inputs=RiskInputsOut(
            capital=settings.trading_capital,
            risk_per_trade_pct=settings.risk_per_trade_pct,
            fee_rate_pct=settings.futures_fee_rate_pct,
            slippage_bps=settings.slippage_bps,
            spread_bps=spread,
            step_size=rules.step_size,
            min_qty=rules.min_qty,
            min_notional=rules.min_notional,
            tick_size=rules.tick_size,
            open_positions=state.open_positions,
            open_exposure=state.open_exposure,
            realized_pnl_today=state.realized_pnl_today,
            consecutive_losses=state.consecutive_losses,
        ),
        market="futures",
        side=body.side,
        futures={
            "leverage": plan.leverage,
            "max_leverage": settings.max_leverage,
            "max_safe_leverage": plan.max_safe_leverage,
            "margin": format(plan.margin, "f"),
            "margin_budget": format(plan.margin_budget, "f"),
            "liquidation_price": format(plan.liquidation_price, "f"),
            "liquidation_distance_pct": format(plan.liquidation_distance_pct, "f"),
            "stop_distance_pct": format(plan.stop_distance_pct, "f"),
            "maker_fee_pct": format(settings.futures_maker_fee_pct, "f"),
            "maintenance_margin_pct": format(settings.maintenance_margin_pct, "f"),
        },
    )


# ------------------------------------------------------------------------------------------- journal
def _entry_out(e: TradingJournal, symbol: str, modes: dict[int, ModeTrade] | None = None) -> JournalEntryOut:
    risk = initial_risk(e.entry_price, e.stop_loss, e.quantity, e.side)
    holding = None
    followed = (modes or {}).get(e.mode_trade_id or 0)
    if e.exit_time is not None:
        holding = (Decimal((e.exit_time - e.entry_time).total_seconds()) / 3600).quantize(Decimal("0.1"))
    return JournalEntryOut(
        id=e.id,
        symbol=symbol,
        status="closed" if e.exit_time is not None else "open",
        is_paper=e.is_paper,
        signal_id=e.signal_id,
        mode_trade_id=e.mode_trade_id,
        follows=followed.mode if followed is not None else None,
        market=e.market,
        side=e.side,
        leverage=e.leverage,
        margin=(e.entry_price * e.quantity / e.leverage).quantize(Decimal("0.01")) if e.leverage else None,
        funding=e.funding,
        entry_time=e.entry_time,
        entry_price=e.entry_price,
        quantity=e.quantity,
        notional=(e.entry_price * e.quantity).quantize(Decimal("0.01")),
        stop_loss=e.stop_loss,
        take_profit=e.take_profit,
        exit_time=e.exit_time,
        exit_price=e.exit_price,
        fees=e.fees,
        realized_pnl=e.realized_pnl,
        initial_risk=risk.quantize(Decimal("0.01")) if risk is not None else None,
        r_multiple=r_multiple(e.realized_pnl, risk) if e.realized_pnl is not None else None,
        holding_hours=holding,
        setup=e.setup,
        notes=e.notes,
        tags=list(e.tags or []),
        created_at=e.created_at,
        updated_at=e.updated_at,
    )


def _check_trade(values: dict[str, Any]) -> dict[str, Any]:
    """Cross-field rules for a trade; returns values with realized P/L recomputed."""
    now = _now()
    side, market = values.get("side") or "long", values.get("market") or "spot"
    if side == "short" and market != "futures":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "trade short harus di market futures")
    if values.get("leverage") is not None and market != "futures":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "leverage hanya untuk trade futures")
    entry_time, exit_time = values.get("entry_time"), values.get("exit_time")
    entry, exit_price, stop = values.get("entry_price"), values.get("exit_price"), values.get("stop_loss")
    if (exit_time is None) != (exit_price is None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "waktu exit dan harga exit harus diisi bersama"
        )
    if entry_time is not None and entry_time > now + FUTURE_TOLERANCE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "waktu entry ada di masa depan")
    if exit_time is not None:
        if exit_time > now + FUTURE_TOLERANCE:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "waktu exit ada di masa depan")
        if entry_time is not None and exit_time < entry_time:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "waktu exit sebelum waktu entry")
    if stop is not None and entry is not None:
        if side == "long" and stop >= entry:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "stop loss harus di bawah harga entry")
        if side == "short" and stop <= entry:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "untuk short, stop loss harus di atas harga entry"
            )
    if exit_price is not None and entry is not None:
        values["realized_pnl"] = realized_pnl(
            entry,
            exit_price,
            values["quantity"],
            values.get("fees", Decimal(0)),
            side,
            values.get("funding") or Decimal(0),
        )
    else:
        values["realized_pnl"] = None
    return values


@router.get("/journal", response_model=JournalListOut, tags=["journal"])
async def list_journal(
    session: SessionDep,
    _: ReadRole,
    status_filter: Annotated[Literal["open", "closed", "all"], Query(alias="status")] = "all",
    is_paper: bool = False,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> JournalListOut:
    rows = await trepo.list_entries(session, status=status_filter, is_paper=is_paper, limit=limit)
    stats = compute_stats(await trepo.closed_trades(session, is_paper=is_paper))
    modes = await mrepo.by_id(session, {e.mode_trade_id for e, _s in rows if e.mode_trade_id})
    return JournalListOut(
        entries=[_entry_out(e, s, modes) for e, s in rows],
        stats=JournalStatsOut(**{f: getattr(stats, f) for f in JournalStatsOut.model_fields}),
    )


@router.post(
    "/journal", response_model=JournalEntryOut, status_code=status.HTTP_201_CREATED, tags=["journal"]
)
async def create_journal_entry(body: JournalEntryIn, session: SessionDep, _: WriteRole) -> JournalEntryOut:
    asset = await _asset(session, body.symbol, body.market)
    modes: dict[int, ModeTrade] = {}
    if body.mode_trade_id is not None:
        if body.is_paper:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "trade paper tidak bisa mengikuti sinyal"
            )
        side = body.side if body.market == "futures" else "long"
        modes = {
            body.mode_trade_id: await check_link(
                session, body.mode_trade_id, body.symbol, body.market, side, body.entry_time
            )
        }
    if body.signal_id is not None:
        signal = await session.get(Signal, body.signal_id)
        if signal is None or signal.asset_id != asset.id:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "signal_id bukan sinyal untuk pair ini"
            )
        values = _check_trade(body.model_dump(exclude={"symbol"}) | {"strategy_id": signal.strategy_id})
    else:
        values = _check_trade(body.model_dump(exclude={"symbol"}))
    entry = await trepo.create_entry(session, {**values, "asset_id": asset.id})
    await session.commit()
    return _entry_out(entry, body.symbol, modes)


@router.patch("/journal/{entry_id}", response_model=JournalEntryOut, tags=["journal"])
async def update_journal_entry(
    entry_id: int, body: JournalEntryPatch, session: SessionDep, _: WriteRole
) -> JournalEntryOut:
    found = await trepo.get_entry(session, entry_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"trade jurnal {entry_id} tidak ditemukan")
    entry, _symbol = found
    changes = body.model_dump(exclude_unset=True)
    for required in (
        "entry_time",
        "entry_price",
        "quantity",
        "fees",
        "is_paper",
        "tags",
        "market",
        "side",
        "funding",
    ):
        if required in changes and changes[required] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{required} tidak boleh kosong")
    current = {
        c: getattr(entry, c)
        for c in (
            "is_paper",
            "market",
            "side",
            "leverage",
            "funding",
            "entry_time",
            "entry_price",
            "quantity",
            "stop_loss",
            "take_profit",
            "exit_time",
            "exit_price",
            "fees",
            "setup",
            "notes",
            "tags",
        )
    }
    merged = _check_trade({**current, **changes})
    await trepo.update_entry(session, entry_id, merged)
    await session.commit()
    found = await trepo.get_entry(session, entry_id)
    assert found is not None
    await session.refresh(found[0])
    modes = await mrepo.by_id(session, {found[0].mode_trade_id} if found[0].mode_trade_id else set())
    return _entry_out(*found, modes)


@router.delete("/journal/{entry_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["journal"])
async def delete_journal_entry(entry_id: int, session: SessionDep, _: WriteRole) -> Response:
    deleted = await trepo.delete_entry(session, entry_id)
    await session.commit()
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"trade jurnal {entry_id} tidak ditemukan")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
