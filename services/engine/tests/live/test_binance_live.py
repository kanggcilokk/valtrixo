"""Live checks against the real Binance public market-data API.

Skipped by default. Run from an allowed location (not the US) with network access:
    VALTRIXO_LIVE_TESTS=1 pytest tests/live -v
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from valtrixo.core.config import Settings
from valtrixo.core.models import Candle
from valtrixo.core.timeframes import Timeframe, now_ms
from valtrixo.market.binance_rest import BinanceRestClient
from valtrixo.market.binance_ws import KlineStreamManager
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.market.validation import validate_series

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("VALTRIXO_LIVE_TESTS") != "1", reason="set VALTRIXO_LIVE_TESTS=1"),
]
S = Settings()


@pytest.fixture
async def rest() -> Any:
    client = BinanceRestClient(S.binance_rest_base_url, WeightLimiter(500))
    yield client
    await client.aclose()


async def test_clock_skew_is_small(rest: BinanceRestClient) -> None:
    server = await rest.server_time()
    assert abs(server - now_ms()) < 5_000, "host clock differs from Binance by more than 5 s"


async def test_exchange_info_and_rate_limit(rest: BinanceRestClient) -> None:
    symbols, limit = await rest.exchange_info()
    btc = next(s for s in symbols if s.symbol == "BTCUSDT")
    assert btc.status == "TRADING" and btc.tick_size is not None
    assert limit is not None and limit > 0


@pytest.mark.parametrize("tf", list(Timeframe))
async def test_recent_closed_klines_are_valid(rest: BinanceRestClient, tf: Timeframe) -> None:
    candles = await rest.recent_closed_klines("BTCUSDT", tf, 50)
    report = validate_series(candles, "BTCUSDT", tf, now_ms())
    assert report.ok, report.issues
    assert len(candles) == 50 and all(c.is_closed for c in candles)


async def test_websocket_delivers_kline_events() -> None:
    got: list[Candle] = []

    async def on_event(data: dict[str, Any]) -> None:
        got.append(Candle.from_ws_kline(data))

    async def on_reconnect(*_: Any) -> None:
        return None

    mgr = KlineStreamManager(S.binance_ws_base_url, Timeframe.M1, on_event, on_reconnect)
    await mgr.set_symbols(["BTCUSDT", "ETHUSDT"])
    for _ in range(100):
        if len(got) >= 2:
            break
        await asyncio.sleep(0.1)
    await mgr.stop()
    assert got and {c.symbol for c in got} <= {"BTCUSDT", "ETHUSDT"}
