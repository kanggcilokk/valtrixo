"""WebSocket endpoints. Phase 1: /ws/market and /ws/scanner-status (/ws/signals arrives with Phase 2).

Authentication: ``?ticket=`` from ``POST /api/auth/ws-ticket`` (open only in development when no ticket
secret is configured). Updates are pushed by polling PostgreSQL every ``API_WS_POLL_SECONDS``; the worker
is the only process that talks to Binance.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.api.routes import SYMBOL_PATTERN, build_scanner_status
from valtrixo.api.security import verify_ws_ticket, ws_open_without_ticket
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe, datetime_to_ms
from valtrixo.db import repositories as repo

log = logging.getLogger(__name__)
ws_router = APIRouter()

INITIAL_CANDLES = 300


async def _authorise(ws: WebSocket, settings: Settings) -> bool:
    if ws_open_without_ticket(settings) or verify_ws_ticket(ws.query_params.get("ticket"), settings):
        return True
    await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="invalid or expired ticket")
    return False


def _candle_json(c: Any) -> dict[str, Any]:
    return {
        "open_time": c.open_time,
        "close_time": c.close_time,
        "open": format(c.open, "f"),
        "high": format(c.high, "f"),
        "low": format(c.low, "f"),
        "close": format(c.close, "f"),
        "volume": format(c.volume, "f"),
        "trades": c.trades,
        "source": c.source.value,
    }


def _forming_json(f: Any) -> dict[str, Any] | None:
    if f is None:
        return None
    return {
        "open_time": datetime_to_ms(f.open_time),
        "open": format(f.open, "f"),
        "high": format(f.high, "f"),
        "low": format(f.low, "f"),
        "close": format(f.close, "f"),
        "volume": format(f.volume, "f"),
        "trades": f.trades,
        "is_partial": f.is_partial,
        "updated_at": f.updated_at.isoformat(),
    }


@ws_router.websocket("/ws/market")
async def ws_market(ws: WebSocket) -> None:
    settings: Settings = ws.app.state.settings
    sessions: async_sessionmaker[AsyncSession] = ws.app.state.sessions
    if not await _authorise(ws, settings):
        return
    symbol = ws.query_params.get("symbol", "")
    try:
        timeframe = Timeframe(ws.query_params.get("timeframe", "1m"))
    except ValueError:
        timeframe = None
    if not re.fullmatch(SYMBOL_PATTERN, symbol) or timeframe is None or timeframe not in settings.timeframes:
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="invalid symbol or timeframe")
        return
    await ws.accept()
    last_sent: int | None = None
    last_forming: str | None = None
    try:
        while True:
            async with sessions() as session:
                if last_sent is None:
                    closed = await repo.get_closed_candles(session, symbol, timeframe, limit=INITIAL_CANDLES)
                else:
                    closed = await repo.get_closed_candles(
                        session, symbol, timeframe, start_ms=last_sent + 1, limit=INITIAL_CANDLES
                    )
                forming = await repo.get_forming(session, symbol, timeframe)
            forming_payload = _forming_json(forming)
            if forming_payload and closed and forming_payload["open_time"] <= closed[-1].open_time:
                forming_payload = None
            forming_key = json.dumps(forming_payload, sort_keys=True)
            if closed or forming_key != last_forming or last_sent is None:
                await ws.send_json(
                    {
                        "type": "snapshot" if last_sent is None else "update",
                        "symbol": symbol,
                        "timeframe": timeframe.value,
                        "closed": [_candle_json(c) for c in closed],
                        "forming": forming_payload,
                    }
                )
                if closed:
                    last_sent = closed[-1].open_time
                elif last_sent is None:
                    last_sent = -1
                last_forming = forming_key
            await asyncio.sleep(settings.api_ws_poll_seconds)
    except (WebSocketDisconnect, RuntimeError):
        return
    except Exception:
        log.exception("ws.market_failed")
        with contextlib.suppress(Exception):
            await ws.close(code=status.WS_1011_INTERNAL_ERROR)


@ws_router.websocket("/ws/scanner-status")
async def ws_scanner_status(ws: WebSocket) -> None:
    settings: Settings = ws.app.state.settings
    sessions: async_sessionmaker[AsyncSession] = ws.app.state.sessions
    if not await _authorise(ws, settings):
        return
    await ws.accept()
    last: str | None = None
    try:
        while True:
            async with sessions() as session:
                status_out = await build_scanner_status(session, settings)
            payload = status_out.model_dump(mode="json", exclude={"heartbeat_age_seconds"})
            key = json.dumps(payload, sort_keys=True, default=str)
            if key != last:
                await ws.send_json({"type": "scanner_status", **status_out.model_dump(mode="json")})
                last = key
            await asyncio.sleep(settings.api_ws_poll_seconds)
    except (WebSocketDisconnect, RuntimeError):
        return
    except Exception:
        log.exception("ws.scanner_status_failed")
        with contextlib.suppress(Exception):
            await ws.close(code=status.WS_1011_INTERNAL_ERROR)
