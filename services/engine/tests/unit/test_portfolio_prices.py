"""Binance price source for the portfolio, against a mock transport (no network)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from valtrixo.core.config import Settings
from valtrixo.portfolio.prices import BinancePriceSource, PriceUnavailableError, UnknownSymbolError

PRICES = {"BTCUSDT": "60000.5", "ETHUSDT": "3500", "BNBUSDT": "600"}


class Exchange:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        if self.status != 200:
            return httpx.Response(self.status, json={"code": -1003, "msg": "busy"})
        params = request.url.params
        if request.url.path == "/api/v3/ticker/price":
            if "symbol" in params:
                sym = params["symbol"]
                if sym not in PRICES:
                    return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
                return httpx.Response(200, json={"symbol": sym, "price": PRICES[sym]})
            wanted = json.loads(params["symbols"])
            if any(s not in PRICES for s in wanted):
                return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
            return httpx.Response(200, json=[{"symbol": s, "price": PRICES[s]} for s in wanted])
        if request.url.path == "/api/v3/klines":
            if params["symbol"] not in PRICES:
                return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
            start = int(params["startTime"])
            if start < 1_600_000_000_000:
                return httpx.Response(200, json=[])
            row = [start, "499", "501", "498", "500.25", "10", start + 59_999, "5000", 9, "4", "2000", "0"]
            return httpx.Response(200, json=[row])
        return httpx.Response(404)


@pytest.fixture
def exchange() -> Exchange:
    return Exchange()


@pytest.fixture
def clock() -> list[float]:
    return [1000.0]


@pytest.fixture
def source(exchange: Exchange, clock: list[float]) -> BinancePriceSource:
    return BinancePriceSource(
        Settings(BINANCE_REST_BASE_URL="https://binance.test"),
        transport=httpx.MockTransport(exchange),
        clock=lambda: clock[0],
    )


async def test_batch_prices_are_cached_for_a_while(
    source: BinancePriceSource, exchange: Exchange, clock: list[float]
) -> None:
    got = await source.current(["BTCUSDT", "ETHUSDT"])
    assert got == {"BTCUSDT": Decimal("60000.5"), "ETHUSDT": Decimal(3500)}
    await source.current(["ETHUSDT", "BTCUSDT"])
    assert len(exchange.calls) == 1
    clock[0] += 20
    await source.current(["BTCUSDT"])
    assert len(exchange.calls) == 2
    await source.aclose()


async def test_one_unknown_pair_does_not_hide_the_others(
    source: BinancePriceSource, exchange: Exchange
) -> None:
    got = await source.current(["BTCUSDT", "NOPEUSDT"])
    assert got == {"BTCUSDT": Decimal("60000.5")}
    assert await source.exists("NOPEUSDT") is False
    assert await source.exists("BNBUSDT") is True
    await source.aclose()


async def test_price_at_a_minute(source: BinancePriceSource) -> None:
    when = datetime(2026, 12, 1, 9, 30, 42, tzinfo=UTC)
    assert await source.at("BNBUSDT", when) == Decimal("500.25")
    assert await source.at("BNBUSDT", datetime(2019, 1, 1, tzinfo=UTC)) is None
    with pytest.raises(UnknownSymbolError):
        await source.at("NOPEUSDT", when)
    await source.aclose()


async def test_unreachable_binance_is_reported_fast_and_not_retried_at_once(
    source: BinancePriceSource, exchange: Exchange, clock: list[float]
) -> None:
    exchange.status = 403  # WAF-style refusal
    with pytest.raises(PriceUnavailableError):
        await source.current(["BTCUSDT"])
    assert len(exchange.calls) == 1  # one attempt, no back-off
    assert await source.exists("BTCUSDT") is None
    with pytest.raises(PriceUnavailableError):
        await source.at("BNBUSDT", datetime(2026, 12, 1, tzinfo=UTC))
    assert len(exchange.calls) == 1  # answered from the recent failure
    exchange.status = 200
    clock[0] += 31
    assert await source.exists("BTCUSDT") is True
    await source.aclose()
