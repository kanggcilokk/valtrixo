"""Price forecasts (1H to 7D) and how they have done. Read-only: the worker issues and scores them.

``validated`` says that the range comes from a trained model that beat the random walk on data it had not
seen; otherwise the random walk's own range is reported. ``edge`` says that the model's direction was proven
too. Without it no direction is reported.

``side`` answers a smaller question, whether the price ends higher or lower, and is reported for every horizon
with how often answers of that strength were right on unseen data and whether that was enough to call it
proven."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.api.deps import ReadRole, SessionDep, SettingsDep
from valtrixo.api.schemas import DecimalStr
from valtrixo.core.timeframes import ms_to_datetime
from valtrixo.db import forecast_repo as fcrepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import repositories as repo
from valtrixo.forecast.baseline import SIDE, Horizon

router = APIRouter(tags=["forecasts"])
Market = Annotated[Literal["spot", "futures"], Query()]
HorizonName = Literal["1H", "4H", "24H", "3D", "7D"]
MIN_TIMES = 30  # fewer distinct times than this are not enough to report a percentage

EVIDENCE_TEXT = {
    "d1_vs_ema200": ("Harga di atas EMA200 harian ({v:+.1f}%)", "Harga di bawah EMA200 harian ({v:+.1f}%)"),
    "h4_ema20_vs_ema50": ("EMA20 di atas EMA50 di 4 jam", "EMA20 di bawah EMA50 di 4 jam"),
    "h4_rsi_high": ("", "RSI 4 jam tinggi ({v:.0f}): sudah naik banyak"),
    "h4_rsi_low": ("RSI 4 jam rendah ({v:.0f}): sudah turun banyak", ""),
    "btc_d1_vs_ema200": ("BTC di atas EMA200 harian", "BTC di bawah EMA200 harian"),
    "funding_crowded": (
        "Funding sangat negatif ({v:+.3f}%): short sudah ramai",
        "Funding sangat positif ({v:+.3f}%): long sudah ramai",
    ),
    **{
        f"model_{group}": (f"{label} mendorong naik", f"{label} mendorong turun")
        for group, label in {
            "short_trend": "Gerak 1 sampai 24 jam terakhir",
            "long_trend": "Gerak 3 sampai 30 hari dan posisi terhadap rata-rata",
            "volatility": "Volatilitas",
            "volume": "Volume",
            "btc": "Kondisi BTC",
            "vs_btc": "Kekuatan dibanding BTC",
            "time": "Jam dan hari",
            "funding": "Funding",
        }.items()
    },
}


class EvidenceOut(BaseModel):
    lean: Literal["up", "down"]
    text: str


class SideOut(BaseModel):
    """Higher or lower than the reference price at the end of the horizon."""

    lean: Literal["up", "down"]
    chance_up_pct: float
    proven: bool  # right often enough on data the model had not seen
    right_pct: float | None  # how often answers of this strength were right there; None: too few of them
    gain_pct: float | None  # what those moves were worth on average, before costs
    cost_pct: float | None  # what buying and selling costs
    reasons: list[EvidenceOut]


class ForecastOut(BaseModel):
    horizon: HorizonName
    model: str
    version: str
    validated: bool  # the range comes from a trained model that beat the random walk out of sample
    edge: bool  # the direction was proven out of sample; false: only the range means anything
    direction: Literal["BULLISH", "BEARISH", "NEUTRAL"] | None  # None without an edge
    reference_at: datetime
    issued_at: datetime
    target_at: datetime
    valid_until: datetime
    expired: bool
    reference_price: DecimalStr
    predicted_price: DecimalStr
    lower_price: DecimalStr
    upper_price: DecimalStr
    expected_pct: float
    lower_pct: float
    upper_pct: float
    uncertainty: Literal["low", "normal", "high"]
    reasons: list[EvidenceOut]  # what moved the model's median; empty without an edge
    side: SideOut | None  # None when no model answered in this round


class AssetForecasts(BaseModel):
    symbol: str
    rank: int | None
    held: bool
    regime: str | None
    forecasts: list[ForecastOut]


class TrainingOut(BaseModel):
    """The last or running training, as it reported itself."""

    state: Literal["running", "done", "failed", "interrupted"]
    stage: str | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None


class ModelsStatus(BaseModel):
    enabled: bool
    active: int  # trained models in charge of a horizon, both markets
    error: str | None
    training: TrainingOut | None


class ForecastStatus(BaseModel):
    enabled: bool
    models: ModelsStatus
    last_error: str | None
    reference_at: datetime | None
    waiting: int
    skipped: dict[str, str]


class ForecastListOut(BaseModel):
    market: Literal["spot", "futures"]
    as_of: datetime
    status: ForecastStatus
    assets: list[AssetForecasts]


class PastForecast(BaseModel):
    reference_at: datetime
    target_at: datetime
    reference_price: DecimalStr
    lower_price: DecimalStr
    upper_price: DecimalStr
    lower_pct: float
    upper_pct: float
    actual_price: DecimalStr | None
    actual_pct: float | None
    in_range: bool | None
    status: Literal["scored", "no_data"]


class ForecastDetailOut(BaseModel):
    symbol: str
    market: Literal["spot", "futures"]
    regime: str | None
    forecasts: list[ForecastOut]
    evidence: list[EvidenceOut]
    history_horizon: HorizonName
    history: list[PastForecast]


class ModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    version: str
    market: str
    horizon: str
    status: Literal["baseline", "candidate", "active", "retired"]
    params: dict[str, Any]
    features: list[Any]
    data_from: datetime | None
    data_to: datetime | None
    validation: dict[str, Any] | None
    created_at: datetime
    activated_at: datetime | None


class PerformanceRow(BaseModel):
    horizon: HorizonName
    model: str
    version: str
    status: str
    regime: str | None
    scored: int
    times: int  # distinct reference times: coins at the same hour move together, so this is the honest count
    open: int
    no_data: int
    enough: bool
    coverage_pct: float | None
    mae_pct: float | None
    rmse_pct: float | None
    pinball: float | None
    skill_pct: (
        float | None
    )  # lower pinball loss than the random walk on the same forecasts; above 0 is better
    directional: int
    directional_times: int
    direction_enough: bool
    direction_accuracy_pct: float | None
    always_one_way_pct: float | None  # what always guessing the commoner direction would have scored


class PerformanceOut(BaseModel):
    market: Literal["spot", "futures"]
    since: datetime | None
    min_times: int
    target_coverage_pct: float
    rows: list[PerformanceRow]


def _pct(log_return: float) -> float:
    return round((math.exp(log_return) - 1) * 100, 3)


def _price(reference: Decimal, log_return: float) -> Decimal:
    value = float(reference) * math.exp(log_return)
    digits = max(2, 5 - math.floor(math.log10(value))) if value > 0 else 8
    return Decimal(str(round(value, min(digits, 12))))


Sides = dict[tuple[str, str, datetime], SideOut]


async def _sides(session: AsyncSession, market: str, symbol: str | None = None) -> Sides:
    rows = await fcrepo.latest_sides(session, market, symbol)
    checked = await fcrepo.validations(session, {r["model_id"] for r in rows})
    return {(r["symbol"], r["horizon"], r["reference_at"]): _side(r, checked[r["model_id"]]) for r in rows}


def _side(r: RowMapping, checked: dict[str, Any]) -> SideOut:
    up = float(r["chance_up"])
    strength = max(up, 1 - up)
    # an answer stronger than any that were tested often enough counts as the strongest of those
    known = [b for b in checked.get("bands") or [] if b["low"] <= strength]
    band = max(known, key=lambda b: b["low"], default=None)
    return SideOut(
        lean="up" if up > 0.5 else "down",
        chance_up_pct=round(up * 100, 1),
        proven=bool(checked.get("passed")),
        right_pct=round(band["right"] * 100, 1) if band else None,
        gain_pct=round(band["gain_pct"], 3) if band else None,
        cost_pct=checked.get("cost_pct"),
        reasons=_evidence(r["evidence"]),
    )


def _forecast(r: RowMapping, now: datetime, sides: Sides) -> ForecastOut:
    ref: Decimal = r["reference_price"]
    return ForecastOut(
        horizon=r["horizon"],
        model=r["model"],
        version=r["version"],
        validated=r["validated"],
        edge=r["edge"],
        direction=r["direction"] if r["edge"] else None,
        reference_at=r["reference_at"],
        issued_at=r["issued_at"],
        target_at=r["target_at"],
        valid_until=r["valid_until"],
        expired=r["valid_until"] <= now,
        reference_price=ref,
        predicted_price=_price(ref, r["q50"]),
        lower_price=_price(ref, r["q10"]),
        upper_price=_price(ref, r["q90"]),
        expected_pct=_pct(r["q50"]),
        lower_pct=_pct(r["q10"]),
        upper_pct=_pct(r["q90"]),
        uncertainty=r["uncertainty"],
        reasons=_evidence(r["evidence"]) if r["edge"] else [],
        side=sides.get((r["symbol"], r["horizon"], r["reference_at"])),
    )


def _evidence(items: list[dict[str, Any]] | None) -> list[EvidenceOut]:
    out = []
    for e in items or []:
        texts = EVIDENCE_TEXT.get(str(e.get("code")))
        if texts is None:
            continue
        up = e.get("lean") == "up"
        out.append(EvidenceOut(lean="up" if up else "down", text=texts[0 if up else 1].format(v=e["value"])))
    return out


def reported(status: dict[str, Any] | None, now: datetime) -> TrainingOut | None:
    """A training or evaluation as it reported itself; ``interrupted`` when a running one went quiet."""
    if not status:
        return None
    out = TrainingOut.model_validate(status)
    # it reports every few seconds to minutes
    if out.state == "running" and out.updated_at is not None and now - out.updated_at > timedelta(hours=2):
        out.state = "interrupted"
    return out


def _models_status(worker: dict[str, Any], enabled: bool, now: datetime) -> ModelsStatus:
    models: dict[str, Any] = worker.get("models") or {}
    return ModelsStatus(
        enabled=bool(models.get("enabled", enabled)),
        active=int(models.get("active") or 0),
        error=models.get("error"),
        training=reported(models.get("training"), now),
    )


ORDER = {h.value: i for i, h in enumerate(Horizon)}


@router.get("/api/forecasts", response_model=ForecastListOut)
async def forecasts(
    session: SessionDep, settings: SettingsDep, _: ReadRole, market: Market = "spot"
) -> ForecastListOut:
    """The newest forecast per symbol and horizon, held coins first, then by 24h volume."""
    now = datetime.now(UTC)
    held = set(await prepo.held_symbols(session)) if market == "spot" else set()
    if market == "spot":
        ranks = {a.symbol: a.universe_rank for a in await repo.list_assets(session)}
    else:
        ranks = {c.symbol: c.universe_rank for c in await frepo.universe(session)}
    sides = await _sides(session, market)
    grouped: dict[str, list[RowMapping]] = {}
    for r in await fcrepo.latest(session, market):
        if r["symbol"] in ranks:  # a coin that left the universe gets no new forecasts
            grouped.setdefault(r["symbol"], []).append(r)
    assets = [
        AssetForecasts(
            symbol=sym,
            rank=ranks[sym],
            held=sym in held,
            regime=max(rows, key=lambda r: r["reference_at"])["regime"],
            forecasts=[_forecast(r, now, sides) for r in sorted(rows, key=lambda r: ORDER[r["horizon"]])],
        )
        for sym, rows in grouped.items()
    ]
    assets.sort(key=lambda a: (not a.held, a.rank if a.rank is not None else 10**6, a.symbol))
    worker: dict[str, Any] = (await repo.get_scanner_state(session)).details.get("forecasts") or {}
    this_round: dict[str, Any] = (worker.get("rounds") or {}).get(market) or {}
    reference = this_round.get("reference_at")
    return ForecastListOut(
        market=market,
        as_of=now,
        status=ForecastStatus(
            enabled=bool(worker.get("enabled", settings.forecast_enabled)),
            models=_models_status(worker, settings.forecast_model_enabled, now),
            last_error=worker.get("last_error"),
            reference_at=ms_to_datetime(int(reference)) if reference else None,
            waiting=int(this_round.get("waiting") or 0),
            skipped=this_round.get("skipped") or {},
        ),
        assets=assets,
    )


@router.get("/api/forecasts/models", response_model=list[ModelOut])
async def forecast_models(
    session: SessionDep,
    _: ReadRole,
    current: Annotated[bool, Query(description="Leave out models that were replaced")] = False,
) -> list[ModelOut]:
    """The registry: every model with its validation results."""
    rows = await fcrepo.models(session)
    return [ModelOut.model_validate(m) for m in rows if not current or m.status != "retired"]


@router.get("/api/forecasts/training", response_model=ModelsStatus)
async def forecast_training(session: SessionDep, settings: SettingsDep, _: ReadRole) -> ModelsStatus:
    """Whether trained models are switched on, how many are in use, and the last or running training."""
    worker: dict[str, Any] = (await repo.get_scanner_state(session)).details.get("forecasts") or {}
    return _models_status(worker, settings.forecast_model_enabled, datetime.now(UTC))


@router.get("/api/forecasts/{symbol}", response_model=ForecastDetailOut)
async def forecast_detail(
    symbol: str,
    session: SessionDep,
    _: ReadRole,
    market: Market = "spot",
    horizon: Annotated[HorizonName, Query()] = "24H",
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> ForecastDetailOut:
    """One symbol: its newest forecasts, what the market looks like, and finished forecasts of one horizon."""
    now = datetime.now(UTC)
    symbol = symbol.upper()
    rows = sorted(await fcrepo.latest(session, market, symbol), key=lambda r: ORDER[r["horizon"]])
    sides = await _sides(session, market, symbol)
    facts = await fcrepo.market_facts(session, market, symbol)
    past = await fcrepo.history(session, market, symbol, horizon, limit)
    return ForecastDetailOut(
        symbol=symbol,
        market=market,
        regime=facts["regime"] if facts else None,
        forecasts=[_forecast(r, now, sides) for r in rows],
        evidence=_evidence(facts["evidence"]) if facts else [],
        history_horizon=horizon,
        history=[
            PastForecast(
                reference_at=p["reference_at"],
                target_at=p["target_at"],
                reference_price=p["reference_price"],
                lower_price=_price(p["reference_price"], p["q10"]),
                upper_price=_price(p["reference_price"], p["q90"]),
                lower_pct=_pct(p["q10"]),
                upper_pct=_pct(p["q90"]),
                actual_price=p["actual_price"],
                actual_pct=_pct(p["actual_return"]) if p["actual_return"] is not None else None,
                in_range=p["in_range"],
                status=p["status"],
            )
            for p in past
        ],
    )


def _percent(v: Any, digits: int = 1) -> float | None:
    return round(float(v) * 100, digits) if v is not None else None


@router.get("/api/performance/forecasts", response_model=PerformanceOut)
async def forecast_performance(
    session: SessionDep,
    _: ReadRole,
    market: Market = "spot",
    days: Annotated[int | None, Query(ge=1, le=3650)] = 30,
    by: Annotated[Literal["none", "regime"], Query()] = "none",
) -> PerformanceOut:
    """Measured forecast results per horizon and model. Percentages are withheld (null) below 30 distinct
    times; trading results are a different report."""
    since = datetime.now(UTC) - timedelta(days=days) if days else None
    out: list[PerformanceRow] = []
    for r in await fcrepo.performance(session, market, since, by == "regime"):
        enough = r["times"] >= MIN_TIMES
        sure = r["directional_times"] >= MIN_TIMES
        own, base = r["pinball"], r["base_pinball"]
        if r["model"] == SIDE:  # these have no range of their own: only the direction is measured
            own = base = None
            enough = False
        skill = (1 - float(own) / float(base)) * 100 if own is not None and base else None
        out.append(
            PerformanceRow(
                horizon=r["horizon"],
                model=r["model"],
                version=r["version"],
                status=r["status"],
                regime=r["regime"],
                scored=r["scored"],
                times=r["times"],
                open=r["open"],
                no_data=r["no_data"],
                enough=enough,
                coverage_pct=_percent(r["coverage"]) if enough else None,
                mae_pct=_percent(r["mae"], 3) if enough else None,
                rmse_pct=_percent(r["rmse"], 3) if enough else None,
                pinball=round(float(own), 6) if enough and own is not None else None,
                skill_pct=round(skill, 2) if enough and skill is not None else None,
                directional=r["directional"],
                directional_times=r["directional_times"],
                direction_enough=sure,
                direction_accuracy_pct=_percent(r["direction_accuracy"]) if sure else None,
                always_one_way_pct=_percent(r["always_one_way"]) if sure else None,
            )
        )
    out.sort(key=lambda p: (ORDER[p.horizon], p.model != "random_walk", p.model, p.regime or ""))
    return PerformanceOut(market=market, since=since, min_times=MIN_TIMES, target_coverage_pct=80.0, rows=out)
