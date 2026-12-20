from typing import Any

import httpx
import pytest

from tests.factories import T0, candle, rest_row
from tests.unit.test_rate_limit import FakeClock
from valtrixo.core.timeframes import Timeframe
from valtrixo.market.binance_rest import (
    BinanceBannedError,
    BinanceRequestError,
    BinanceRestClient,
    BinanceRestrictedLocationError,
    BinanceUnavailableError,
)
from valtrixo.market.rate_limit import WeightLimiter

M = 60_000
NOW_MS = T0 + 10_000 * M


def make_client(handler: Any, budget: int = 6000) -> tuple[BinanceRestClient, FakeClock]:
    clock = FakeClock(1_000_020.0)
    limiter = WeightLimiter(budget, clock=clock, sleep=clock.sleep)
    client = BinanceRestClient(
        "https://example.invalid",
        limiter,
        max_retries=3,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock_ms=lambda: NOW_MS,
    )
    return client, clock


async def test_klines_paginate_forward_and_parse() -> None:
    all_rows = [rest_row(candle(T0 + i * M)) for i in range(2500)]
    calls: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        params = dict(req.url.params)
        calls.append(params)
        start = int(params["startTime"])
        limit = int(params["limit"])
        rows = [r for r in all_rows if r[0] >= start][:limit]
        return httpx.Response(200, json=rows, headers={"X-MBX-USED-WEIGHT-1M": str(2 * len(calls))})

    client, _ = make_client(handler)
    out = await client.klines_range("BTCUSDT", Timeframe.M1, T0, T0 + 2499 * M)
    assert len(out) == 2500 and out[0].open_time == T0 and out[-1].open_time == T0 + 2499 * M
    assert [int(c["startTime"]) for c in calls] == [T0, T0 + 1000 * M, T0 + 2000 * M]
    assert all(c["interval"] == "1m" and c["symbol"] == "BTCUSDT" for c in calls)
    assert client.limiter.used == 6  # 3 requests x weight 2
    await client.aclose()


async def test_forming_rest_kline_is_excluded_from_closed_range() -> None:
    forming_open = Timeframe.M1.bucket_start(NOW_MS)
    rows = [rest_row(candle(forming_open - M)), rest_row(candle(forming_open, closed=False))]

    client, _ = make_client(lambda req: httpx.Response(200, json=rows))
    out = await client.klines_range("BTCUSDT", Timeframe.M1, forming_open - M, forming_open)
    assert [c.open_time for c in out] == [forming_open - M]
    await client.aclose()


async def test_429_honours_retry_after_then_succeeds() -> None:
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}, json={"code": -1003}),
            httpx.Response(200, json={}),
        ]
    )
    client, clock = make_client(lambda req: next(responses))
    await client.ping()
    assert any(s == pytest.approx(7.0) for s in clock.sleeps)
    await client.aclose()


async def test_418_raises_banned() -> None:
    client, _ = make_client(lambda req: httpx.Response(418, headers={"Retry-After": "120"}))
    with pytest.raises(BinanceBannedError) as exc:
        await client.ping()
    assert exc.value.retry_after_s == 120
    assert client.limiter.blocked_until >= 1_000_020.0 + 120
    await client.aclose()


async def test_451_restricted_location_is_not_retried() -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(451, json={"code": 0, "msg": "Service unavailable from a restricted location"})

    client, _ = make_client(handler)
    with pytest.raises(BinanceRestrictedLocationError):
        await client.ping()
    assert len(calls) == 1
    await client.aclose()


async def test_5xx_retries_then_succeeds_and_exhaustion_raises() -> None:
    responses = iter([httpx.Response(502), httpx.Response(503), httpx.Response(200, json={"serverTime": 42})])
    client, _ = make_client(lambda req: next(responses))
    assert await client.server_time() == 42
    await client.aclose()

    client2, _ = make_client(lambda req: httpx.Response(500))
    with pytest.raises(BinanceUnavailableError):
        await client2.ping()
    await client2.aclose()


async def test_4xx_raises_request_error_with_code() -> None:
    client, _ = make_client(lambda req: httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."}))
    with pytest.raises(BinanceRequestError) as exc:
        await client.klines("NOPE", Timeframe.M1)
    assert exc.value.code == -1121
    await client.aclose()


async def test_network_error_is_retried() -> None:
    state = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ConnectError("boom", request=req)
        return httpx.Response(200, json={})

    client, _ = make_client(handler)
    await client.ping()
    assert state["n"] == 2
    await client.aclose()


async def test_exchange_info_parses_filters_and_rate_limit() -> None:
    body = {
        "rateLimits": [
            {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 6000},
            {"rateLimitType": "ORDERS", "interval": "SECOND", "intervalNum": 10, "limit": 100},
        ],
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "status": "TRADING",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "isSpotTradingAllowed": True,
                "baseAssetPrecision": 8,
                "quoteAssetPrecision": 8,
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001000", "minQty": "0.00001000"},
                    {"filterType": "NOTIONAL", "minNotional": "5.00000000"},
                ],
            }
        ],
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["permissions"] == "SPOT"
        return httpx.Response(200, json=body)

    client, _ = make_client(handler)
    symbols, limit = await client.exchange_info()
    assert limit == 6000
    s = symbols[0]
    assert (s.symbol, s.base_asset, s.status, s.is_spot_trading_allowed) == (
        "BTCUSDT",
        "BTC",
        "TRADING",
        True,
    )
    assert str(s.tick_size) == "0.01000000" and str(s.min_notional) == "5.00000000"
    await client.aclose()
