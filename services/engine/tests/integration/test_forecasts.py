"""Forecast service and API against PostgreSQL: schedule, separate markets, scoring, frozen predictions."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

import httpx
import numpy as np
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D, candle
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.models import Candle, SymbolInfo
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import Asset, Forecast, ForecastModel, FuturesSymbol
from valtrixo.forecast.service import ClosesUnavailableError, ForecastService

pytestmark = pytest.mark.integration
MIDNIGHT = now_ms() // DAY_MS * DAY_MS  # the latest 00:00 UTC: every horizon is due
COINS = {"BTCUSDT": 100_000.0, "ETHUSDT": 3_500.0}


class Closes:
    def __init__(self) -> None:
        self.prices: dict[tuple[str, str], Decimal | None] = {}
        self.down = False
        self.asked: list[tuple[str, str, int]] = []

    async def close(self, market: str, symbol: str, at_ms: int) -> Decimal | None:
        self.asked.append((market, symbol, at_ms))
        if self.down:
            raise ClosesUnavailableError("offline")
        return self.prices.get((market, symbol))


def series(symbol: str, tf: Timeframe, n: int, end: int, price: float, seed: int) -> list[Candle]:
    steps = np.random.default_rng(seed).normal(0, 0.004 * math.sqrt(tf.milliseconds / HOUR_MS), n)
    path = price * np.exp(np.cumsum(steps) - steps.sum())  # ends exactly at ``price``
    out = []
    for i, p in enumerate(path):
        c = str(round(float(p), 6))
        out.append(candle(end - (n - i) * tf.milliseconds, c, c, c, c, symbol=symbol, tf=tf))
    return out


class World:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions
        self.now = MIDNIGHT + 2 * MINUTE_MS
        self.closes = Closes()
        self.service = self.make()

    def make(self, **settings: Any) -> ForecastService:
        s = Settings(**({"FORECAST_ENABLED": True} | settings))
        return ForecastService(s, self.sessions, closes=self.closes, clock=lambda: self.now)

    async def load(self, end: int = MIDNIGHT, *, spot: bool = True, futures: bool = True) -> None:
        async with self.sessions() as s, s.begin():
            for i, (sym, price) in enumerate(COINS.items()):
                for tf, n in ((Timeframe.H1, 700), (Timeframe.H4, 250), (Timeframe.D1, 260)):
                    rows = series(sym, tf, n, tf.bucket_start(end), price, 10 * i + n)
                    if spot:
                        await repo.upsert_closed_candles(s, rows, await repo.asset_ids(s))
                    if futures:
                        await frepo.upsert_candles(s, [c for c in rows])

    async def hour(
        self, at: int, prices: dict[str, float], *, spot: bool = True, futures: bool = True
    ) -> None:
        """The hourly candle closing at ``at``."""
        async with self.sessions() as s, s.begin():
            rows = []
            for sym, p in prices.items():
                c = str(p)
                rows.append(candle(at - HOUR_MS, c, c, c, c, symbol=sym, tf=Timeframe.H1))
            if spot:
                await repo.upsert_closed_candles(s, rows, await repo.asset_ids(s))
            if futures:
                await frepo.upsert_candles(s, rows)

    async def rows(self, **where: Any) -> list[tuple[Forecast, ForecastModel]]:
        async with self.sessions() as s:
            q = select(Forecast, ForecastModel).join(ForecastModel, ForecastModel.id == Forecast.model_id)
            for k, v in where.items():
                q = q.where(
                    getattr(ForecastModel if hasattr(ForecastModel, k) and k != "status" else Forecast, k)
                    == v
                )
            return [(f, m) for f, m in (await s.execute(q.order_by(Forecast.id))).all()]


@pytest.fixture
async def world(sessions: async_sessionmaker[AsyncSession]) -> World:
    async with sessions() as s, s.begin():
        await repo.upsert_assets(
            s,
            [
                SymbolInfo(
                    sym, sym[:-4], "USDT", "TRADING", True, D("0.01"), D("0.001"), D("0.001"), D(5), 8, 8
                )
                for sym in COINS
            ],
        )
        for rank, sym in enumerate(COINS, start=1):
            await s.execute(
                update(Asset).where(Asset.symbol == sym).values(in_universe=True, universe_rank=rank)
            )
            s.add(FuturesSymbol(symbol=sym, in_universe=True, universe_rank=rank))
    return World(sessions)


async def test_every_horizon_is_forecast_once_for_both_markets(world: World) -> None:
    await world.load()
    await world.service.tick()
    rows = await world.rows()
    assert len(rows) == 2 * 2 * 2 * 5  # coins x markets x baselines x horizons
    walk = {
        m.horizon: f
        for f, m in rows
        if m.key == "random_walk" and m.market == "spot" and f.symbol == "ETHUSDT"
    }
    assert set(walk) == {"1H", "4H", "24H", "3D", "7D"}
    day = walk["24H"]
    assert day.reference_at == ms_to_datetime(MIDNIGHT) and day.target_at == ms_to_datetime(MIDNIGHT + DAY_MS)
    assert day.reference_price == D(3500) and day.q50 == 0 and day.direction == "NEUTRAL"
    assert day.evidence and walk["1H"].valid_until == walk["1H"].target_at
    assert all(f.evidence is None for f, m in rows if m.key == "momentum")
    assert {m.status for _f, m in rows} == {"baseline"}
    await world.service.tick()
    again = world.make()  # a restarted worker does not repeat the hour either
    await again.tick()
    assert len(await world.rows()) == len(rows)


async def test_nothing_is_written_when_switched_off_too_early_or_too_late(world: World) -> None:
    await world.load()
    await world.make(FORECAST_ENABLED=False).tick()
    world.now = MIDNIGHT + 30_000  # the hour's candles are still being checked
    await world.service.tick()
    assert await world.rows() == []
    world.now = MIDNIGHT + 20 * MINUTE_MS  # too late for 1H, in time for the rest
    await world.service.tick()
    assert {m.horizon for _f, m in await world.rows()} == {"4H", "24H", "3D", "7D"}


async def test_late_candles_wait_and_spot_never_stands_in_for_futures(world: World) -> None:
    await world.load(futures=False)
    await world.load(MIDNIGHT - HOUR_MS, spot=False)  # futures candles are an hour behind
    await world.service.tick()
    assert {m.market for _f, m in await world.rows()} == {"spot"}
    futures = world.service.status()["rounds"]["futures"]
    assert futures["waiting"] == 2 and "telat" in futures["skipped"]["ETHUSDT"]
    await world.load(spot=False)
    await world.service.tick()
    assert len(await world.rows(market="futures")) == 2 * 2 * 5
    assert world.service.status()["rounds"]["futures"]["skipped"] == {}


async def test_futures_switch_stops_futures_forecasts(world: World) -> None:
    await world.load()
    await world.make(FUTURES_ENABLED=False).tick()
    assert {m.market for _f, m in await world.rows()} == {"spot"}


async def test_outcomes_come_from_the_candle_closing_at_the_target(world: World) -> None:
    await world.load()
    await world.service.tick()
    end = MIDNIGHT + HOUR_MS
    await world.hour(end, {"BTCUSDT": 100_100.0, "ETHUSDT": 3_850.0})  # +0.1% and +10%
    world.now = end + 30_000
    assert await world.service.score_due() == 0  # not before the candle has settled
    world.now = end + 3 * MINUTE_MS
    assert await world.service.score_due() == 8  # 1H only: coins x markets x baselines
    scored = {(f.symbol, m.key): f for f, m in await world.rows(market="spot", horizon="1H")}
    btc, eth = scored[("BTCUSDT", "random_walk")], scored[("ETHUSDT", "random_walk")]
    assert btc.in_range is True and eth.in_range is False
    assert eth.actual_return == pytest.approx(math.log(1.1)) and eth.actual_price == D(3850)
    assert eth.direction_correct is None  # the random walk claims no direction
    assert all(f.status == "open" for f, m in await world.rows() if m.horizon != "1H")


async def test_a_coin_that_left_the_universe_is_still_scored(world: World) -> None:
    await world.load()
    await world.service.tick()
    end = MIDNIGHT + HOUR_MS
    await world.hour(end, {"BTCUSDT": 100_000.0})  # ETH candles are no longer collected
    world.closes.prices = {("spot", "ETHUSDT"): D(1750)}  # it halved
    world.now = end + 5 * MINUTE_MS
    await world.service.score_due()
    assert world.closes.asked == []  # the stored candle gets some time first
    world.now = end + 20 * MINUTE_MS
    world.closes.down = True
    await world.service.score_due()
    assert {f.status for f, _m in await world.rows(symbol="ETHUSDT", horizon="1H")} == {"open"}
    world.closes.down = False
    world.now += 11 * MINUTE_MS
    await world.service.score_due()
    eth = {m.market: f for f, m in await world.rows(symbol="ETHUSDT", horizon="1H", key="random_walk")}
    assert eth["spot"].status == "scored" and eth["spot"].actual_return == pytest.approx(math.log(0.5))
    assert eth["futures"].status == "open"  # Binance has no futures candle: asked again, then given up
    world.now = end + 3 * DAY_MS
    await world.service.score_due()
    eth = {m.market: f for f, m in await world.rows(symbol="ETHUSDT", horizon="1H", key="random_walk")}
    assert eth["futures"].status == "no_data" and eth["futures"].actual_price is None


async def test_the_database_keeps_predictions_as_they_were(world: World) -> None:
    await world.load()
    await world.service.tick()
    await world.hour(MIDNIGHT + HOUR_MS, COINS)
    world.now = MIDNIGHT + HOUR_MS + 3 * MINUTE_MS
    await world.service.score_due()
    async with world.sessions() as s:
        for sql, message in (
            ("UPDATE forecasts SET q90 = q90 + 1 WHERE status = 'open'", "cannot change"),
            ("UPDATE forecasts SET actual_return = 0 WHERE status = 'scored'", "is closed"),
            ("DELETE FROM forecasts", "are kept"),
        ):
            with pytest.raises(DBAPIError, match=message):
                await s.execute(text(sql))
            await s.rollback()


async def add_history(world: World, hours: int, share_up: float) -> None:
    """Scored 1H momentum and random-walk rows with a known result."""
    await world.service._register()
    async with world.sessions() as s, s.begin():
        for i in range(hours):
            ref = MIDNIGHT - (i + 2) * HOUR_MS
            actual = 0.004 if i < hours * share_up else -0.004
            for key, q50, direction in (("random_walk", 0.0, "NEUTRAL"), ("momentum", 0.004, "BULLISH")):
                loss = 0.0002 if key == "momentum" and actual > 0 else 0.0004
                s.add(
                    Forecast(
                        model_id=world.service._models[(key, "spot", "1H")],
                        symbol="ETHUSDT",
                        reference_at=ms_to_datetime(ref),
                        target_at=ms_to_datetime(ref + HOUR_MS),
                        valid_until=ms_to_datetime(ref + HOUR_MS),
                        issued_at=ms_to_datetime(ref + MINUTE_MS),
                        reference_price=D(3500),
                        q10=q50 - 0.005,
                        q50=q50,
                        q90=q50 + 0.005,
                        direction=direction,
                        uncertainty="normal",
                        regime="trend_up" if i % 2 else "sideways",
                        status="scored",
                        scored_at=ms_to_datetime(ref + HOUR_MS + MINUTE_MS),
                        actual_price=D(3500),
                        actual_return=actual,
                        in_range=actual > 0 or key == "random_walk",
                        direction_correct=None if direction == "NEUTRAL" else actual > 0,
                        pinball=loss,
                    )
                )


def client(world: World) -> httpx.AsyncClient:
    app = create_app(Settings(API_READ_TOKEN="r" * 32, API_WS_TICKET_SECRET="s" * 32), world.sessions)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": "Bearer " + "r" * 32},
    )


async def test_api_shows_a_range_without_a_direction_while_there_is_no_edge(world: World) -> None:
    await world.load()
    await world.service.tick()
    async with client(world) as r:
        body = (await r.get("/api/forecasts?market=spot")).json()
        assert [a["symbol"] for a in body["assets"]] == ["BTCUSDT", "ETHUSDT"]
        eth = body["assets"][1]
        assert [f["horizon"] for f in eth["forecasts"]] == ["1H", "4H", "24H", "3D", "7D"]
        for f in eth["forecasts"]:
            assert f["edge"] is False and f["direction"] is None and f["model"] == "random_walk"
            assert float(f["lower_price"]) < 3500 < float(f["upper_price"]) and f["expected_pct"] == 0
        detail = (await r.get("/api/forecasts/ethusdt?horizon=1H")).json()
        assert detail["symbol"] == "ETHUSDT" and detail["evidence"] and detail["history"] == []
        assert (await r.get("/api/forecasts?market=options")).status_code == 422
        models = (await r.get("/api/forecasts/models")).json()
        assert len(models) == 20 and {m["status"] for m in models} == {"baseline"}
        r.headers.pop("Authorization")
        assert (await r.get("/api/forecasts")).status_code == 401


async def test_performance_needs_enough_distinct_times_and_compares_like_with_like(world: World) -> None:
    await add_history(world, 20, 0.75)
    async with client(world) as r:
        rows = (await r.get("/api/performance/forecasts?market=spot")).json()["rows"]
        assert rows[0]["scored"] == 20 and rows[0]["enough"] is False and rows[0]["coverage_pct"] is None
    async with world.sessions() as s, s.begin():
        await s.execute(text("ALTER TABLE forecasts DISABLE TRIGGER USER"))
        await s.execute(text("DELETE FROM forecasts"))
        await s.execute(text("ALTER TABLE forecasts ENABLE TRIGGER USER"))
    await add_history(world, 40, 0.75)
    async with client(world) as r:
        body = (await r.get("/api/performance/forecasts?market=spot")).json()
        walk, momentum = body["rows"]
        assert (walk["model"], momentum["model"]) == ("random_walk", "momentum")
        assert (
            walk["coverage_pct"] == 100 and walk["skill_pct"] == 0 and walk["direction_accuracy_pct"] is None
        )
        assert momentum["direction_accuracy_pct"] == 75 and momentum["always_one_way_pct"] == 75
        assert momentum["skill_pct"] == pytest.approx((1 - (0.75 * 2 + 0.25 * 4) / 4) * 100)
        by_regime = (await r.get("/api/performance/forecasts?market=spot&by=regime")).json()["rows"]
        assert {x["regime"] for x in by_regime} == {"trend_up", "sideways"}
        assert sum(x["scored"] for x in by_regime) == 80 and not any(x["enough"] for x in by_regime)
        assert (await r.get("/api/performance/forecasts?market=futures")).json()["rows"] == []


async def test_row_size_is_known(world: World) -> None:
    """docs/FORECASTS.md quotes the yearly size; keep it honest."""
    await world.load()
    await world.service.tick()
    async with world.sessions() as s:
        size = (await s.execute(text("SELECT avg(pg_column_size(f.*)) FROM forecasts f"))).scalar_one()
        n = (await s.execute(select(func.count()).select_from(Forecast))).scalar_one()
    assert n == 40 and 100 < float(size) < 450
