"""WebSocket client behaviour against a local fake Binance stream server (no network access needed)."""

import asyncio
import json
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from tests.factories import T0, candle, ws_event
from valtrixo.core.models import Candle
from valtrixo.core.timeframes import Timeframe
from valtrixo.market.binance_ws import KlineStreamManager

pytestmark = pytest.mark.integration
M = 60_000


class FakeStreamServer:
    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour
        self.paths: list[str] = []
        self.connections = 0

    async def handler(self, ws: ServerConnection) -> None:
        self.connections += 1
        assert ws.request is not None
        self.paths.append(ws.request.path)
        n = self.connections
        for i in range(3):
            c = candle(T0 + (10 * n + i) * M, symbol="BTCUSDT")
            await ws.send(json.dumps({"stream": "btcusdt@kline_1m", "data": ws_event(c)}))
        if self.behaviour == "drop_first" and n == 1:
            return  # closing the connection simulates a network drop
        if self.behaviour == "silent":
            await ws.wait_closed()
            return
        if self.behaviour == "shutdown" and n == 1:
            await ws.send(json.dumps({"data": {"e": "serverShutdown", "E": T0}}))
        await ws.wait_closed()


async def run_manager(
    behaviour: str, until_events: int, **kw: Any
) -> tuple[FakeStreamServer, list[Candle], list]:  # type: ignore[type-arg]
    server = FakeStreamServer(behaviour)
    received: list[Candle] = []
    reconnects: list[tuple[tuple[str, ...], int]] = []

    async def on_event(data: dict[str, Any]) -> None:
        received.append(Candle.from_ws_kline(data))

    async def on_reconnect(symbols: tuple[str, ...], disconnected_at: int) -> None:
        reconnects.append((symbols, disconnected_at))

    async with serve(server.handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        mgr = KlineStreamManager(
            f"ws://127.0.0.1:{port}", Timeframe.M1, on_event, on_reconnect, backoff_base_s=0.05, **kw
        )
        await mgr.set_symbols(["ethusdt", "BTCUSDT"])
        for _ in range(200):
            if len(received) >= until_events:
                break
            await asyncio.sleep(0.05)
        await mgr.stop()
    return server, received, reconnects


async def test_combined_stream_url_and_parsing() -> None:
    server, received, reconnects = await run_manager("normal", 3)
    assert server.paths[0] == "/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m"
    assert [c.open_time for c in received[:3]] == [T0 + 10 * M, T0 + 11 * M, T0 + 12 * M]
    assert received[0].symbol == "BTCUSDT" and received[0].is_closed
    assert reconnects == []


async def test_reconnects_after_drop_and_reports_disconnect_time() -> None:
    server, received, reconnects = await run_manager("drop_first", 6)
    assert server.connections >= 2
    assert len(received) >= 6
    assert len(reconnects) == 1
    symbols, disconnected_at = reconnects[0]
    assert symbols == ("BTCUSDT", "ETHUSDT") and disconnected_at > 0


async def test_stale_connection_is_replaced() -> None:
    server, received, _ = await run_manager("silent", 6, stale_s=0.3)
    assert server.connections >= 2 and len(received) >= 6


async def test_server_shutdown_event_triggers_reconnect() -> None:
    server, _, reconnects = await run_manager("shutdown", 6)
    assert server.connections >= 2 and len(reconnects) == 1


async def test_symbols_are_split_across_connections() -> None:
    server = FakeStreamServer("normal")

    async def noop(*_: Any) -> None:
        return None

    async with serve(server.handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        mgr = KlineStreamManager(f"ws://127.0.0.1:{port}", Timeframe.M1, noop, noop, max_streams=2)
        await mgr.set_symbols(["AUSDT", "BUSDT", "CUSDT", "DUSDT", "EUSDT"])
        for _ in range(100):
            if server.connections >= 3:
                break
            await asyncio.sleep(0.02)
        assert server.connections == 3
        await mgr.set_symbols(["AUSDT", "BUSDT"])  # only the unchanged chunk survives
        assert mgr.symbols == ["AUSDT", "BUSDT"]
        await mgr.stop()
