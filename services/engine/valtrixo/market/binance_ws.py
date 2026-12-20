"""Binance Spot market-stream WebSocket client for kline streams.

Behaviour (per Binance WebSocket stream rules):
  * combined streams: ``<base>/stream?streams=a@kline_1m/b@kline_1m`` (lowercase symbols);
  * at most ``max_streams`` streams per connection (Binance hard limit: 1024);
  * the server pings every 20 s; the ``websockets`` library answers with pongs automatically. We send
    no client pings, keeping well under the 5 incoming-messages-per-second limit;
  * a connection lives at most 24 h, so connections are rotated proactively before that;
  * a connection silent for ``stale_s`` seconds is treated as dead and replaced;
  * reconnects use exponential backoff with jitter (Binance allows 300 connection attempts / 5 min / IP);
  * after every reconnect ``on_reconnect`` is called with the disconnect time so the caller can backfill
    missed candles over REST.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import Timeframe, now_ms

log = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]
ReconnectHandler = Callable[[tuple[str, ...], int], Awaitable[None]]


def kline_stream_name(symbol: str, timeframe: Timeframe) -> str:
    return f"{symbol.lower()}@kline_{timeframe.binance_interval}"


@dataclass(slots=True)
class ConnectionStats:
    connected: bool = False
    connects: int = 0
    reconnects: int = 0
    messages: int = 0
    last_message_ms: int | None = None
    last_error: str | None = None
    connected_since_ms: int | None = None
    disconnected_since_ms: int | None = None


@dataclass(slots=True)
class _StreamConnection:
    base_url: str
    symbols: tuple[str, ...]
    timeframe: Timeframe
    on_event: EventHandler
    on_reconnect: ReconnectHandler
    stale_s: float
    rotate_s: float
    backoff_base_s: float = 1.0
    stats: ConnectionStats = field(default_factory=ConnectionStats)
    _task: asyncio.Task[None] | None = None
    _stopping: bool = False

    @property
    def url(self) -> str:
        streams = "/".join(kline_stream_name(s, self.timeframe) for s in self.symbols)
        return f"{self.base_url.rstrip('/')}/stream?streams={streams}"

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"ws:{self.symbols[0]}+{len(self.symbols) - 1}")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        attempt = 0
        first = True
        while not self._stopping:
            disconnected_at = self.stats.disconnected_since_ms
            try:
                async with connect(
                    self.url,
                    ping_interval=None,  # server drives ping/pong; library auto-replies to pings
                    open_timeout=15,
                    close_timeout=5,
                    max_size=2**22,
                    max_queue=4096,
                ) as ws:
                    self.stats.connected = True
                    self.stats.connects += 1
                    self.stats.connected_since_ms = now_ms()
                    self.stats.disconnected_since_ms = None
                    log.info("ws.connected", extra=ctx(streams=len(self.symbols), first=first))
                    if not first and disconnected_at is not None:
                        self.stats.reconnects += 1
                        await self._safe_reconnect_callback(disconnected_at)
                    first = False
                    stable = await self._consume(ws)
                    if stable:
                        attempt = 0
            except asyncio.CancelledError:
                raise
            except (OSError, InvalidHandshake, InvalidStatus, ConnectionClosed, TimeoutError) as exc:
                self.stats.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("ws.connection_error", extra=ctx(error=self.stats.last_error, attempt=attempt))
            except Exception as exc:  # handler bugs must not kill ingestion forever
                self.stats.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("ws.unexpected_error")
            finally:
                if self.stats.connected or self.stats.disconnected_since_ms is None:
                    self.stats.disconnected_since_ms = now_ms()
                self.stats.connected = False
            if self._stopping:
                break
            delay = min(60.0, self.backoff_base_s * 2.0**attempt) + random.uniform(0, self.backoff_base_s)
            attempt += 1
            log.info("ws.reconnect_scheduled", extra=ctx(delay_s=round(delay, 2), attempt=attempt))
            await asyncio.sleep(delay)

    async def _safe_reconnect_callback(self, disconnected_at: int) -> None:
        try:
            await self.on_reconnect(self.symbols, disconnected_at)
        except Exception:
            log.exception("ws.reconnect_callback_failed")

    async def _consume(self, ws: ClientConnection) -> bool:
        """Read until the connection drops, goes stale or is due for rotation. True if it was stable."""
        opened = time.monotonic()
        while not self._stopping:
            if time.monotonic() - opened >= self.rotate_s:
                log.info("ws.rotating", extra=ctx(age_s=round(time.monotonic() - opened)))
                await ws.close()
                return True
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_s)
            except TimeoutError:
                log.warning("ws.stale", extra=ctx(silent_s=self.stale_s))
                self.stats.last_error = f"stale: no message for {self.stale_s}s"
                await ws.close()
                return time.monotonic() - opened > 60
            self.stats.messages += 1
            self.stats.last_message_ms = now_ms()
            try:
                msg = json.loads(raw)
            except ValueError:
                log.warning("ws.bad_json")
                continue
            data = msg.get("data", msg) if isinstance(msg, dict) else None
            if not isinstance(data, dict):
                continue
            if data.get("e") == "serverShutdown":
                log.info("ws.server_shutdown")
                await ws.close()
                return True
            if data.get("e") == "kline":
                await self.on_event(data)
        return True


class KlineStreamManager:
    """Keeps one or more combined-stream connections open for a set of symbols on one interval."""

    def __init__(
        self,
        base_url: str,
        timeframe: Timeframe,
        on_event: EventHandler,
        on_reconnect: ReconnectHandler,
        *,
        max_streams: int = 200,
        stale_s: float = 30.0,
        rotate_s: float = 23 * 3600,
        backoff_base_s: float = 1.0,
    ) -> None:
        if not 1 <= max_streams <= 1024:
            raise ValueError("max_streams must be within 1..1024")
        self._base_url = base_url
        self._timeframe = timeframe
        self._on_event = on_event
        self._on_reconnect = on_reconnect
        self._max_streams = max_streams
        self._stale_s = stale_s
        self._rotate_s = rotate_s
        self._backoff_base_s = backoff_base_s
        self._connections: dict[tuple[str, ...], _StreamConnection] = {}

    def _chunks(self, symbols: Sequence[str]) -> list[tuple[str, ...]]:
        ordered = sorted({s.upper() for s in symbols})
        return [tuple(ordered[i : i + self._max_streams]) for i in range(0, len(ordered), self._max_streams)]

    async def set_symbols(self, symbols: Sequence[str]) -> None:
        wanted = set(self._chunks(symbols))
        for key in [k for k in self._connections if k not in wanted]:
            await self._connections.pop(key).stop()
        for key in wanted:
            if key not in self._connections:
                conn = _StreamConnection(
                    self._base_url,
                    key,
                    self._timeframe,
                    self._on_event,
                    self._on_reconnect,
                    self._stale_s,
                    self._rotate_s,
                    self._backoff_base_s,
                )
                self._connections[key] = conn
                conn.start()

    async def stop(self) -> None:
        for conn in list(self._connections.values()):
            await conn.stop()
        self._connections.clear()

    @property
    def symbols(self) -> list[str]:
        return sorted(s for key in self._connections for s in key)

    def stats(self) -> list[ConnectionStats]:
        return [c.stats for c in self._connections.values()]

    @property
    def all_connected(self) -> bool:
        return bool(self._connections) and all(c.stats.connected for c in self._connections.values())
