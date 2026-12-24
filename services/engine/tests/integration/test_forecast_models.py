"""Trained forecast models against PostgreSQL: training, registry, use by the worker and the API."""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.test_forecasts import MIDNIGHT, World
from tests.integration.test_forecasts import world as world  # the fixture
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime
from valtrixo.db import forecast_repo as fcrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import Forecast, ForecastModel
from valtrixo.forecast import features as ft
from valtrixo.forecast import model as fm
from valtrixo.forecast import train as tr
from valtrixo.forecast.baseline import TRAINED, Horizon
from valtrixo.forecast.history import Collected, HistoryError
from valtrixo.forecast.service import ForecastService, FundingUnavailableError
from valtrixo.forecast.store import ModelStore, read_status
from valtrixo.signals.bars import Bars, aggregate

pytestmark = pytest.mark.integration
DAYS = 800


# --------------------------------------------------------------------------------------------- training
def trending(seed: int, drift: float, end: int) -> Bars:
    """Hourly candles whose drift keeps its sign for days: a pattern the past does show."""
    rng = np.random.default_rng(seed)
    n = (DAYS + tr.DAILY_WARMUP_DAYS) * 24
    sign = np.sign(rng.normal(size=n // 96 + 1)).repeat(96)[:n]
    r = 0.006 * (rng.normal(0, 1, n) + drift * sign)
    close = 50 * np.exp(np.cumsum(r - r.mean()))
    opened = np.concatenate([[50.0], close[:-1]])
    t = end - (n - np.arange(n, dtype=np.int64)) * HOUR_MS
    top, bottom = np.maximum(opened, close) * 1.001, np.minimum(opened, close) * 0.999
    return Bars(Timeframe.H1, t, opened, top, bottom, close, rng.lognormal(8, 0.5, n))


class StubHistory:
    def __init__(self, drift: float, end: int) -> None:
        self.h1 = {("BTCUSDT" if i == 0 else f"C{i:02d}USDT"): trending(i, drift, end) for i in range(12)}
        self.d1 = {s: aggregate(b, Timeframe.D1) for s, b in self.h1.items()}
        self.progress: Callable[[str], None] = lambda _t: None
        self.fail: str | None = None

    async def collect(self, market: str, start: int, end: int, daily_from: int) -> Collected:
        if self.fail:
            raise HistoryError(self.fail)
        self.progress("daftar koin")
        places = {s: [(start, end, i)] for i, s in enumerate(self.h1, start=1)}
        return Collected(market, start, end, {s: [(start, end)] for s in self.h1}, ["C11USDT"], places=places)

    async def bars(self, _m: str, symbol: str, tf: Timeframe, start: int, end: int, _dead: bool) -> Bars:
        b = (self.h1 if tf is Timeframe.H1 else self.d1)[symbol].until(end - 1)
        n = int(np.searchsorted(b.open_time, start))
        cols = (b.open_time, b.open, b.high, b.low, b.close, b.volume)
        return Bars(tf, *(c[n:] for c in cols))

    async def each(
        self, _label: str, symbols: list[str], work: Callable[[str], Awaitable[None]], _width: int
    ) -> dict[str, str]:
        for s in symbols:
            await work(s)
        return {}

    async def aclose(self) -> None:
        return None


def settings(tmp_path: Path, **over: Any) -> Settings:
    base = {
        "FORECAST_ENABLED": True,
        "FORECAST_MODEL_ENABLED": True,
        "FORECAST_TRAIN_DAYS": DAYS,
        "VALTRIXO_DATA_DIR": str(tmp_path),
        "ONCHAIN_ENABLED": False,  # no test may ask the real service
    }
    return Settings(**(base | over))


async def registry(sessions: async_sessionmaker[AsyncSession]) -> list[ForecastModel]:
    async with sessions() as s:
        q = select(ForecastModel).where(ForecastModel.key == TRAINED).order_by(ForecastModel.id)
        return list((await s.execute(q)).scalars())


async def test_only_a_model_that_proved_itself_is_switched_on(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fm, "ROUNDS", 60)
    s = settings(tmp_path)
    status = tr.Status(tmp_path)
    kwargs: dict[str, Any] = {"markets": ("spot",), "horizons": (Horizon.H4,), "end": MIDNIGHT}
    with_pattern = StubHistory(0.5, MIDNIGHT)
    [(_r, verdict)] = await tr.train(s, sessions, history=with_pattern, status=status, **kwargs)
    assert verdict.passed and verdict.direction_passed
    [first] = await registry(sessions)
    assert first.status == "active" and first.activated_at is not None
    assert first.validation is not None and first.validation["skill_low_pct"] > 0
    assert first.params["coins"] == 12 and first.params["delisted_coins"] == 1
    assert first.data_to is not None and first.data_to < ms_to_datetime(MIDNIGHT - 8 * HOUR_MS)
    model, extra = ModelStore(tmp_path).load(first.params["file"], first.params["sha256"])
    assert extra["features"] == list(ft.names("spot")) and model.scale_centered > 0
    reported = read_status(tmp_path)
    assert reported is not None and reported["state"] == "running" and "spot 4H" in reported["stage"]

    [(_r, verdict)] = await tr.train(s, sessions, history=StubHistory(0.0, MIDNIGHT), **kwargs)
    assert not verdict.passed and "not_better" in verdict.reasons
    old, new = await registry(sessions)
    assert (old.status, new.status) == ("retired", "candidate")  # the newest verdict decides
    assert new.activated_at is None

    before = len(await registry(sessions))
    await tr.train(s, None, history=StubHistory(0.0, MIDNIGHT), **kwargs)  # a dry run registers nothing
    assert len(await registry(sessions)) == before


async def test_a_failed_download_is_reported_and_changes_nothing(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    history = StubHistory(0.0, MIDNIGHT)
    history.fail = "30 dari 50 koin gagal diunduh"
    with pytest.raises(HistoryError):
        await tr.train(settings(tmp_path), sessions, markets=("spot",), history=history, end=MIDNIGHT)
    assert await registry(sessions) == []


def test_the_live_record_overrules_the_history() -> None:
    good = verdict_of(directional=True)

    def live(skill: float, times: int = 40, accuracy: float = 0.6) -> fcrepo.LiveRecord:
        return fcrepo.LiveRecord(times, skill, times, accuracy, 0.55)

    assert tr.with_live_record(good, None) is good
    assert tr.with_live_record(good, live(-5, times=10)) is good  # too few to say anything
    assert tr.with_live_record(good, live(2)).passed
    worse = tr.with_live_record(good, live(-0.5))
    assert not worse.passed and not worse.direction_passed and worse.reasons == ["live_not_better"]
    wrong = tr.with_live_record(good, live(2, accuracy=0.5))
    assert not wrong.passed and wrong.reasons == ["live_claims_not_better"]


# ------------------------------------------------------------------------------------------- the worker
def verdict_of(*, directional: bool, passed: bool = True) -> fm.Verdict:
    return fm.Verdict(
        passed=passed,
        direction_passed=directional and passed,
        reasons=[] if passed else ["not_better"],
        direction_reasons=[] if directional else ["median_not_better"],
        forecasts=5000,
        times=900,
        test_from=MIDNIGHT - 500 * DAY_MS,
        test_to=MIDNIGHT - DAY_MS,
        skill_pct=2.0,
        skill_low_pct=1.0,
        coverage=0.8,
        base_coverage=0.84,
        median_skill_pct=1.0,
        median_skill_low_pct=0.2,
        claims=400,
        claim_times=200,
        direction_accuracy=0.6,
        always_one_way=0.52,
    )


def bullish(market: str) -> fm.QuantileModel:
    """A model that always expects a rise of about one volatility."""
    rng = np.random.default_rng(1)
    n, names = 4000, ft.names(market)
    x = rng.normal(0, 1, (n, len(names))).astype(np.float32)
    y = 1.0 + 0.2 * x[:, 0] + rng.normal(0, 0.3, n)
    rows = fm.Samples(x, y, np.ones(n), np.arange(n, dtype=np.int64))
    calibration = rows.where(rows.ref < 1000)
    return fm.fit(rows, calibration, names)


class FundingRates:
    down = False
    asked = 0

    async def funding(self, symbol: str, start_ms: int, end_ms: int) -> ft.Funding:
        self.asked += 1
        if self.down:
            raise FundingUnavailableError("offline")
        t = np.arange(-(-start_ms // HOUR_MS) * HOUR_MS, end_ms + 1, 8 * HOUR_MS, dtype=np.int64)
        return ft.Funding(t, np.full(len(t), 1e-4))


class Trained:
    def __init__(self, world: World, tmp_path: Path) -> None:
        self.world, self.path, self.rates = world, tmp_path, FundingRates()
        self.store = ModelStore(tmp_path)

    def worker(self, **over: Any) -> ForecastService:
        return ForecastService(
            settings(self.path, **over),
            self.world.sessions,
            closes=self.world.closes,
            funding=self.rates,
            clock=lambda: self.world.now,
        )

    async def add(self, market: str, horizon: Horizon, verdict: fm.Verdict, version: str = "1-a") -> int:
        saved = self.store.save(f"{market}-{horizon.value}-{version}", bullish(market), {})
        async with self.world.sessions() as s, s.begin():
            return await fcrepo.add_trained_model(
                s,
                {
                    "key": TRAINED,
                    "version": version,
                    "market": market,
                    "horizon": horizon.value,
                    "status": "active" if verdict.passed else "candidate",
                    "params": saved,
                    "features": list(ft.names(market)),
                    "validation": verdict.to_dict(),
                },
            )

    async def show(self, path: str, service: ForecastService | None = None) -> Any:
        if service is not None:
            async with self.world.sessions() as s, s.begin():
                await repo.report_observed_state(
                    s,
                    observed="running",
                    worker_id="t",
                    now=ms_to_datetime(self.world.now),
                    started_at=None,
                    last_error=None,
                    details={"forecasts": service.status()},
                )
        transport = httpx.ASGITransport(app=create_app(settings(self.path), self.world.sessions))
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            r = await c.get(path)
            assert r.status_code == 200, r.text
            return r.json()


@pytest.fixture
def trained(world: World, tmp_path: Path) -> Trained:
    return Trained(world, tmp_path)


def by_horizon(asset: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["horizon"]: f for f in asset["forecasts"]}


async def test_an_active_model_is_in_charge_and_says_why(trained: Trained) -> None:
    await trained.world.load()
    await trained.add("spot", Horizon.H24, verdict_of(directional=True))
    await trained.add("spot", Horizon.H4, verdict_of(directional=False))
    await trained.add("spot", Horizon.H1, verdict_of(directional=False, passed=False))
    service = trained.worker()
    await service.tick()
    rows = await trained.world.rows(key=TRAINED)
    assert {(f.symbol, m.horizon) for f, m in rows} == {
        (s, h) for s in ("BTCUSDT", "ETHUSDT") for h in ("24H", "4H", "1H")
    }
    # only the proven direction moves the median
    assert all((f.q50 != 0) == (m.horizon == "24H") for f, m in rows)
    assert all(f.q10 < f.q50 < f.q90 for f, _m in rows)

    shown = await trained.show("/api/forecasts?market=spot", service)
    models = shown["status"]["models"]
    assert models["enabled"] and models["active"] == 2 and models["error"] is None
    got = by_horizon(next(a for a in shown["assets"] if a["symbol"] == "ETHUSDT"))
    day, four, one = got["24H"], got["4H"], got["1H"]
    assert (day["model"], day["validated"], day["edge"], day["direction"]) == (TRAINED, True, True, "BULLISH")
    assert day["expected_pct"] > 0 and day["reasons"]
    assert (four["model"], four["validated"], four["edge"]) == (TRAINED, True, False)
    assert four["direction"] is None and four["expected_pct"] == 0 and four["reasons"] == []
    assert (one["model"], one["validated"], one["edge"]) == ("random_walk", False, False)
    assert got["7D"]["model"] == "random_walk"
    await trained.add("spot", Horizon.H24, verdict_of(directional=False), version="1-b")
    every = await trained.show("/api/forecasts/models")
    current = await trained.show("/api/forecasts/models?current=true")
    assert len(every) == 24 and len(current) == 23  # 20 baselines, one replaced model
    detail = await trained.show("/api/forecasts/ETHUSDT?market=spot&horizon=24H")
    assert detail["evidence"] and not any("mendorong" in e["text"] for e in detail["evidence"])
    assert detail["regime"]


async def test_futures_models_need_funding(trained: Trained) -> None:
    await trained.world.load()
    await trained.add("futures", Horizon.H4, verdict_of(directional=False))
    trained.rates.down = True
    await trained.worker().tick()
    assert await trained.world.rows(key=TRAINED) == []  # no guess in place of the missing input
    assert len(await trained.world.rows(market="futures")) == 2 * 2 * 5  # the baselines do not wait for it
    trained.rates.down = False
    end = MIDNIGHT + HOUR_MS
    await trained.world.hour(end, {"BTCUSDT": 100_000.0, "ETHUSDT": 3_500.0})
    trained.world.now = end + 2 * MINUTE_MS
    trained.rates.asked = 0
    await trained.worker().tick()
    assert len(await trained.world.rows(key=TRAINED)) == 2 and trained.rates.asked == 2


async def test_a_model_that_cannot_be_used_leaves_the_baseline_in_charge(trained: Trained) -> None:
    await trained.world.load()
    await trained.add("spot", Horizon.H24, verdict_of(directional=True))
    [file] = trained.store.root.glob("*.json.gz")
    body = file.read_bytes()
    for damage, message in ((lambda: file.write_bytes(body[:-1]), "berubah"), (file.unlink, "tidak ada")):
        damage()
        service = trained.worker()
        await service.tick()
        assert message in service.status()["models"]["error"]
    shown = await trained.show("/api/forecasts?market=spot", service)
    assert "tidak ada" in shown["status"]["models"]["error"]
    assert not any(f["validated"] or f["direction"] for a in shown["assets"] for f in a["forecasts"])
    assert await trained.world.rows(key=TRAINED) == []


async def test_old_and_switched_off_models_are_not_used(trained: Trained) -> None:
    await trained.world.load()
    model_id = await trained.add("spot", Horizon.H24, verdict_of(directional=True))
    await trained.worker(FORECAST_MODEL_ENABLED=False).tick()
    assert await trained.world.rows(key=TRAINED) == [] and await trained.world.rows(key="random_walk")
    async with trained.world.sessions() as s, s.begin():
        long_ago = ms_to_datetime(trained.world.now) - timedelta(days=31)
        await s.execute(update(ForecastModel).where(ForecastModel.id == model_id).values(created_at=long_ago))
    end = MIDNIGHT + 4 * HOUR_MS
    for i in range(1, 5):
        await trained.world.hour(MIDNIGHT + i * HOUR_MS, {"BTCUSDT": 100_000.0, "ETHUSDT": 3_500.0})
    trained.world.now = end + 2 * MINUTE_MS
    await trained.worker().tick()
    assert await trained.world.rows(key=TRAINED) == []


async def test_versions_of_a_model_count_as_one_record(trained: Trained) -> None:
    """Every week brings a new version; the slow horizons would otherwise never collect enough results."""
    await trained.world.service._register()
    versions = [
        await trained.add("spot", Horizon.H1, verdict_of(directional=False), version=f"1-{v}") for v in "ab"
    ]
    walk = trained.world.service._models[("random_walk", "spot", "1H")]
    async with trained.world.sessions() as s, s.begin():
        for i in range(60):
            ref = ms_to_datetime(MIDNIGHT - (i + 2) * HOUR_MS)
            for model_id, loss in ((walk, 0.0010), (versions[i % 2], 0.0009)):
                s.add(
                    Forecast(
                        model_id=model_id,
                        symbol="ETHUSDT",
                        reference_at=ref,
                        target_at=ref + timedelta(hours=1),
                        valid_until=ref + timedelta(hours=1),
                        issued_at=ref + timedelta(minutes=1),
                        reference_price=3500,
                        q10=-0.01,
                        q50=0.0,
                        q90=0.01,
                        direction="NEUTRAL",
                        uncertainty="normal",
                        status="scored",
                        scored_at=ref + timedelta(minutes=63),
                        actual_price=3500,
                        actual_return=0.0,
                        in_range=True,
                        pinball=loss,
                    )
                )
    report = await trained.show("/api/performance/forecasts?market=spot&days=30")
    [row] = [r for r in report["rows"] if r["model"] == TRAINED]
    assert (row["times"], row["version"], row["status"]) == (60, "1-b", "active")
    assert row["skill_pct"] == pytest.approx(10.0) and row["enough"]
    async with trained.world.sessions() as s:
        live = await fcrepo.live_record(s, "spot", "1H", TRAINED, ms_to_datetime(MIDNIGHT - 60 * DAY_MS))
    assert live is not None and live.times == 60 and math.isclose(live.skill_pct, 10.0, rel_tol=1e-6)


async def test_the_api_reports_a_training_that_died(trained: Trained) -> None:
    status = tr.Status(trained.path)
    status.stage("spot: candle per jam 20/180")
    service = trained.worker()
    shown = await trained.show("/api/forecasts?market=spot", service)
    training = shown["status"]["models"]["training"]
    assert training["state"] == "running" and training["stage"].endswith("20/180")
    path = trained.path / "forecast" / "training.json"
    data = json.loads(path.read_text())
    data["updated_at"] = (ms_to_datetime(MIDNIGHT) - timedelta(hours=9)).isoformat()
    path.write_text(json.dumps(data))
    shown = await trained.show("/api/forecasts/training", service)
    assert shown["enabled"] and shown["training"]["state"] == "interrupted"
