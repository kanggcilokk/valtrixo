"""Futures data service against PostgreSQL and a stand-in for Binance USDT-M futures endpoints."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, MINUTE_MS, Timeframe
from valtrixo.db import futures_repo as frepo
from valtrixo.db.models import FuturesCandle, FuturesMetric, FuturesSymbol
from valtrixo.market import futures_data
from valtrixo.market.binance_futures import FuturesClient
from valtrixo.market.futures_data import FUT_TFS, FuturesDataService

pytestmark = pytest.mark.integration
NOW = (1_766_300_000_000 // DAY_MS) * DAY_MS + 7 * 3_600_000 + 20_000  # 07:00:20 UTC, just after a 15m close


class Exchange:
    """Deterministic contracts, tickers, books, candles, premium index and open interest."""

    def __init__(self) -> None:
        self.volumes = {
            "BTCUSDT": "5000000000",
            "ETHUSDT": "3000000000",
            "SOLUSDT": "900000000",
            "DOGEUSDT": "10",
        }
        self.now = NOW
        self.refuse: int | None = None
        self.weight = 0
        self.kline_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, request.url.params
        if self.refuse:
            return httpx.Response(self.refuse, json={"code": 0, "msg": "refused"})
        if path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json={"symbols": [self._contract(s) for s in self.volumes]})
        if path == "/fapi/v1/ticker/24hr":
            return httpx.Response(
                200,
                json=[
                    {"symbol": s, "lastPrice": self._price(s), "priceChangePercent": "1.5", "quoteVolume": v}
                    for s, v in self.volumes.items()
                ],
            )
        if path == "/fapi/v1/ticker/bookTicker":
            return httpx.Response(
                200,
                json=[
                    {"symbol": s, "bidPrice": self._price(s), "askPrice": self._price(s)}
                    for s in self.volumes
                ],
            )
        if path == "/fapi/v1/klines":
            self.kline_calls += 1
            tf = Timeframe(q["interval"])
            start, end, limit = int(q["startTime"]), int(q["endTime"]), int(q["limit"])
            rows = []
            t = start
            while t <= end and len(rows) < limit:
                p = float(self._price(q["symbol"])) * (1 + (t // tf.milliseconds % 7) / 1000)
                rows.append([t, str(p), str(p * 1.01), str(p * 0.99), str(p), "10", t + tf.milliseconds - 1,
                             str(10 * p), 5, "4", str(4 * p), "0"])  # fmt: skip
                t += tf.milliseconds
            return httpx.Response(200, json=rows)
        if path == "/fapi/v1/premiumIndex":
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": s,
                        "markPrice": self._price(s),
                        "indexPrice": str(float(self._price(s)) * 0.999),
                        "lastFundingRate": "0.0001",
                        "nextFundingTime": NOW + 3_600_000,
                    }
                    for s in self.volumes
                ],
            )
        if path == "/fapi/v1/openInterest":
            return httpx.Response(200, json={"symbol": q["symbol"], "openInterest": "12345.5", "time": NOW})
        return httpx.Response(404, json={})

    @staticmethod
    def _price(sym: str) -> str:
        return {"BTCUSDT": "100000", "ETHUSDT": "3500", "SOLUSDT": "200", "DOGEUSDT": "0.4"}[sym]

    def _contract(self, sym: str) -> dict[str, Any]:
        return {
            "symbol": sym,
            "baseAsset": sym.removesuffix("USDT"),
            "contractType": "PERPETUAL",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "onboardDate": NOW - 900 * DAY_MS,
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"},
            ],
        }


@pytest.fixture
def exchange() -> Exchange:
    return Exchange()


@pytest.fixture
async def service(sessions: async_sessionmaker[AsyncSession], exchange: Exchange) -> Any:
    http = httpx.AsyncClient(transport=httpx.MockTransport(exchange.handler))
    settings = Settings(FUTURES_UNIVERSE_SIZE=2, FUTURES_BACKFILL_CANDLES=300)
    svc = FuturesDataService(
        settings,
        sessions,
        client=FuturesClient("https://fapi.test", client=http),
        clock=lambda: exchange.now,
    )
    yield svc
    await http.aclose()


async def count(sessions: async_sessionmaker[AsyncSession], model: Any, **where: Any) -> int:
    async with sessions() as s:
        q = select(func.count()).select_from(model)
        for k, v in where.items():
            q = q.where(getattr(model, k) == v)
        return int((await s.execute(q)).scalar_one())


async def test_universe_is_chosen_from_futures_volume(
    service: FuturesDataService, sessions: async_sessionmaker[AsyncSession]
) -> None:
    chosen = await service.refresh_universe(NOW)
    assert chosen == ["BTCUSDT", "ETHUSDT"]
    async with sessions() as s:
        rows = {r.symbol: r for r in (await s.execute(select(FuturesSymbol))).scalars()}
    assert rows["BTCUSDT"].universe_rank == 1 and rows["ETHUSDT"].in_universe
    assert rows["SOLUSDT"].exclusion_reason == "below_rank_cutoff"
    assert rows["DOGEUSDT"].exclusion_reason == "insufficient_liquidity"
    assert rows["ETHUSDT"].quote_volume_24h == Decimal(3_000_000_000) and rows["ETHUSDT"].base_asset == "ETH"


async def test_backfill_spreads_over_ticks_then_keeps_up(
    service: FuturesDataService,
    sessions: async_sessionmaker[AsyncSession],
    exchange: Exchange,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(futures_data, "TICK_WEIGHT", 4)  # two 300-candle requests (weight 2 each) per tick
    await service.refresh_universe(NOW)
    ticks = 0
    while True:
        ticks += 1
        await service.sync_candles(exchange.now)
        if service.pending_fetches == 0:
            break
        assert ticks < 20
    assert ticks == 4  # 2 symbols x 4 timeframes, two requests per tick
    for tf in FUT_TFS:
        assert await count(sessions, FuturesCandle, symbol="ETHUSDT", timeframe=tf.value) == 300
    async with sessions() as s:
        last = await frepo.latest_open_times(s, ["BTCUSDT", "ETHUSDT"], Timeframe.M15)
    assert set(last.values()) == {Timeframe.M15.last_closed_open_time(NOW)}

    exchange.now += 31 * MINUTE_MS  # two more 15m candles closed
    calls = exchange.kline_calls
    await service.sync_candles(exchange.now)
    assert exchange.kline_calls - calls == 2  # one small request per symbol, 15m only
    assert await count(sessions, FuturesCandle, symbol="BTCUSDT", timeframe="15m") == 302


async def test_metrics_snapshot_with_basis_and_open_interest(
    service: FuturesDataService, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await service.refresh_universe(NOW)
    assert await service.collect_metrics(NOW) == 2
    async with sessions() as s:
        latest = await frepo.latest_metrics(s, ["ETHUSDT"])
    m = latest["ETHUSDT"]
    assert m.mark_price == Decimal(3500) and m.funding_rate == Decimal("0.0001")
    assert m.basis_bps == Decimal("10.01")  # mark 0.1% over index
    assert m.open_interest == Decimal("12345.5") and m.open_interest_usdt == Decimal("43209250.00")


async def test_refusal_pauses_and_is_reported(service: FuturesDataService, exchange: Exchange) -> None:
    exchange.refuse = 451
    await service.tick()
    status = service.status()
    assert "451" in (status["last_error"] or "") and status["paused_until"] > NOW
    exchange.refuse = None
    await service.tick()  # still paused: nothing is asked
    assert exchange.kline_calls == 0
    exchange.now = status["paused_until"]
    await service.tick()
    assert service.status()["last_error"] is None and exchange.kline_calls > 0


async def test_switched_off_does_nothing(
    sessions: async_sessionmaker[AsyncSession], exchange: Exchange
) -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(exchange.handler))
    svc = FuturesDataService(
        Settings(FUTURES_ENABLED=False),
        sessions,
        client=FuturesClient("https://fapi.test", client=http),
        clock=lambda: exchange.now,
    )
    await svc.tick()
    await http.aclose()
    assert await count(sessions, FuturesSymbol) == 0 and exchange.kline_calls == 0


async def test_prune_keeps_recent_rows(
    service: FuturesDataService, sessions: async_sessionmaker[AsyncSession], exchange: Exchange
) -> None:
    await service.refresh_universe(NOW)
    while True:
        await service.sync_candles(NOW)
        if service.pending_fetches == 0:
            break
    await service.collect_metrics(NOW)
    before = await count(sessions, FuturesCandle, timeframe="15m")
    assert await service.prune(NOW + 61 * DAY_MS) >= before  # every 15m candle and the metrics are now old
    assert await count(sessions, FuturesCandle, timeframe="15m") == 0
    assert await count(sessions, FuturesCandle, timeframe="1d") > 0  # daily candles are kept
    assert await count(sessions, FuturesMetric) == 0


async def test_api_shows_universe_metrics_and_freshness(
    service: FuturesDataService, sessions: async_sessionmaker[AsyncSession], exchange: Exchange
) -> None:
    await service.refresh_universe(NOW)
    while True:
        await service.sync_candles(NOW)
        if service.pending_fetches == 0:
            break
    await service.collect_metrics(NOW)
    app = create_app(Settings(API_READ_TOKEN="r" * 32, API_WS_TICKET_SECRET="s" * 32), sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": "Bearer " + "r" * 32},
    ) as r:
        body = (await r.get("/api/futures/universe")).json()
        assert [c["symbol"] for c in body["contracts"]] == ["BTCUSDT", "ETHUSDT"]
        eth = body["contracts"][1]
        assert eth["rank"] == 2 and eth["basis_bps"] == "10.01" and eth["funding_rate"] == "0.0001"
        assert set(eth["candles"]) == {"15m", "1h", "4h", "1d"}
        # the fixture's clock is a year behind the real one, so the API reports every contract as late
        assert body["status"]["universe_size"] == 2 and body["status"]["stale"] == ["BTCUSDT", "ETHUSDT"]
        bars = (await r.get("/api/futures/candles?symbol=ETHUSDT&timeframe=4h&limit=50")).json()
        assert len(bars) == 50 and bars[-1]["open_time"] == Timeframe.H4.last_closed_open_time(NOW)
        assert (await r.get("/api/futures/metrics?symbol=NOPEUSDT")).status_code == 404
        assert (await r.get("/api/futures/candles?symbol=ETHUSDT&timeframe=5m")).status_code == 422
