"""API contract tests against a real PostgreSQL database (data inserted through the repositories)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from tests.factories import T0, D, candle
from valtrixo.api.main import create_app
from valtrixo.api.security import Role, issue_ws_ticket
from valtrixo.core.config import Settings
from valtrixo.core.models import SymbolInfo
from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db import repositories as repo
from valtrixo.market.universe import Candidate, UniverseSelection

pytestmark = pytest.mark.integration
M = 60_000
READ, ADMIN, SECRET = "r" * 32, "a" * 32, "s" * 32
BTC = SymbolInfo("BTCUSDT", "BTC", "USDT", "TRADING", True, D("0.01"), D("0.00001"), D("0.00001"), D(5), 8, 8)
ETH = SymbolInfo("ETHUSDT", "ETH", "USDT", "TRADING", True, D("0.01"), D("0.0001"), D("0.0001"), D(5), 8, 8)


def settings(**kw: object) -> Settings:
    base: dict[str, object] = {
        "API_READ_TOKEN": READ,
        "API_ADMIN_TOKEN": ADMIN,
        "API_WS_TICKET_SECRET": SECRET,
        "TIMEFRAMES": "1m,5m,15m,30m,1h,4h,1d,1w",
        "LOG_FORMAT": "text",
    }
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


async def seed(sessions: async_sessionmaker[AsyncSession]) -> None:
    sel = UniverseSelection(
        selected=[
            Candidate(ETH, D(1), D(1), D(1), D(1), T0 - 1000 * 86_400_000),
            Candidate(BTC, D(2), D(1), D(1), D(1), T0 - 2000 * 86_400_000),
        ]
    )
    async with sessions() as s, s.begin():
        ids = await repo.upsert_assets(s, [BTC, ETH])
        await repo.apply_universe(s, sel, {"BTCUSDT": T0 - 2000 * 86_400_000})
        await repo.upsert_closed_candles(s, [candle(T0 + i * M) for i in range(5)], ids)
        await repo.upsert_forming(
            s, [(candle(T0 + 5 * M, c="107", closed=False), False)], ids, datetime(2026, 1, 1, tzinfo=UTC)
        )


def client(app: object, token: str | None = READ) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers)  # type: ignore[arg-type]


async def test_health_is_public(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with client(create_app(settings(), sessions), token=None) as c:
        r = await c.get("/api/health")
    assert r.status_code == 200 and r.json()["database"] is True
    assert r.headers["x-request-id"]


async def test_auth_roles(sessions: async_sessionmaker[AsyncSession]) -> None:
    app = create_app(settings(), sessions)
    async with client(app, token=None) as c:
        r = await c.get("/api/market/assets")
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    async with client(app, token="wrong") as c:
        assert (await c.get("/api/market/assets")).status_code == 401
    async with client(app, token=READ) as c:
        assert (await c.get("/api/market/assets")).status_code == 200
        r = await c.post("/api/scanner/start")
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    async with client(app, token=ADMIN) as c:
        r = await c.post("/api/scanner/stop")
        assert r.status_code == 200 and r.json()["desired_state"] == "stopped"
        r = await c.post("/api/scanner/start")
        assert r.json()["desired_state"] == "running"


async def test_admin_disabled_without_token(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with client(create_app(settings(API_ADMIN_TOKEN=""), sessions), token=READ) as c:
        r = await c.post("/api/scanner/start")
    assert r.status_code == 503


async def test_assets_ranked(sessions: async_sessionmaker[AsyncSession]) -> None:
    await seed(sessions)
    async with client(create_app(settings(), sessions)) as c:
        body = (await c.get("/api/market/assets")).json()
    assert [a["symbol"] for a in body] == ["ETHUSDT", "BTCUSDT"]
    assert body[1]["tick_size"] == "0.01" and body[1]["listed_at"].startswith("2018")


async def test_candles_contract(sessions: async_sessionmaker[AsyncSession]) -> None:
    await seed(sessions)
    async with client(create_app(settings(), sessions)) as c:
        r = await c.get("/api/market/candles", params={"symbol": "BTCUSDT", "timeframe": "1m", "limit": 3})
        body = r.json()
        assert r.status_code == 200
        assert [k["open_time"] for k in body["candles"]] == [T0 + 2 * M, T0 + 3 * M, T0 + 4 * M]
        assert body["candles"][0]["open"] == "100" and body["candles"][0]["close"] == "105"
        assert body["forming"]["open_time"] == T0 + 5 * M and body["forming"]["close"] == "107"
        assert body["data_status"] == "stale"  # 2024 data is old relative to the wall clock

        r = await c.get(
            "/api/market/candles", params={"symbol": "BTCUSDT", "timeframe": "1m", "end_time": T0 + M}
        )
        assert [k["open_time"] for k in r.json()["candles"]] == [T0, T0 + M] and r.json()["forming"] is None

        assert (
            await c.get("/api/market/candles", params={"symbol": "NOPEUSDT", "timeframe": "1m"})
        ).status_code == 404
        r = await c.get("/api/market/candles", params={"symbol": "btc;drop", "timeframe": "1m"})
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
        assert (
            await c.get("/api/market/candles", params={"symbol": "BTCUSDT", "timeframe": "3m"})
        ).status_code == 422
    async with client(create_app(settings(TIMEFRAMES="1m,5m"), sessions)) as c:
        r = await c.get("/api/market/candles", params={"symbol": "BTCUSDT", "timeframe": "1h"})
        assert r.status_code == 400


async def test_ticker_from_latest_scan(sessions: async_sessionmaker[AsyncSession]) -> None:
    await seed(sessions)
    app = create_app(settings(), sessions)
    async with client(app) as c:
        empty = (await c.get("/api/market/ticker")).json()
    assert empty["tickers"] == [] and empty["is_stale"] is True

    now = datetime.now(tz=UTC)
    async with sessions() as s, s.begin():
        ids = await repo.asset_ids(s)
        run_id = await repo.create_scanner_run(s, "w", ["ETHUSDT", "BTCUSDT"], now)
        health = {"1m": {"status": "ok", "last_closed_open_time": T0, "forming_partial": False}}
        await repo.insert_snapshots(
            s,
            [
                {
                    "scanner_run_id": run_id,
                    "asset_id": ids["BTCUSDT"],
                    "captured_at": now,
                    "last_price": D("64000.5"),
                    "price_change_pct_24h": D("-1.2"),
                    "spread_bps": D("0.15"),
                    "universe_rank": 2,
                    "data_status": "ok",
                    "timeframe_health": health,
                },
                {
                    "scanner_run_id": run_id,
                    "asset_id": ids["ETHUSDT"],
                    "captured_at": now,
                    "last_price": D("3000"),
                    "universe_rank": 1,
                    "data_status": "stale",
                    "timeframe_health": health,
                },
            ],
        )
        await repo.finish_scanner_run(s, run_id, status="completed", now=now, scanned=2, ok=1, degraded=1)
    async with client(app) as c:
        body = (await c.get("/api/market/ticker")).json()
        one = await c.get("/api/market/ticker", params={"symbol": "BTCUSDT"})
        missing = await c.get("/api/market/ticker", params={"symbol": "XRPUSDT"})
    assert body["scanner_run_id"] == run_id and body["is_stale"] is False
    assert [t["symbol"] for t in body["tickers"]] == ["ETHUSDT", "BTCUSDT"]
    assert one.json()["tickers"][0]["last_price"] == "64000.5"
    assert missing.status_code == 404


async def test_scanner_status_without_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with client(create_app(settings(), sessions)) as c:
        body = (await c.get("/api/scanner/status")).json()
    assert body["worker_alive"] is False and body["desired_state"] == "running"
    assert "heartbeat" in body["last_error"]


async def test_scanner_status_with_live_heartbeat(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as s, s.begin():
        await repo.report_observed_state(
            s,
            observed="running",
            worker_id="w1",
            now=datetime.now(tz=UTC),
            started_at=datetime.now(tz=UTC),
            last_error=None,
            details={"symbols": 100},
        )
    async with client(create_app(settings(), sessions)) as c:
        body = (await c.get("/api/scanner/status")).json()
    assert body["worker_alive"] is True and body["observed_state"] == "running"
    assert body["details"] == {"symbols": 100} and body["last_error"] is None


async def test_rate_limit(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with client(create_app(settings(API_RATE_LIMIT_PER_MINUTE=3), sessions)) as c:
        codes = [(await c.get("/api/scanner/status")).status_code for _ in range(4)]
        health = (await c.get("/api/health")).status_code
    assert codes == [200, 200, 200, 429] and health == 200


async def test_ws_ticket_endpoint(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with client(create_app(settings(), sessions)) as c:
        r = await c.post("/api/auth/ws-ticket")
    assert r.status_code == 200 and "." in r.json()["ticket"]


async def test_websocket_market_and_status(
    migrated_db: str, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await seed(sessions)
    cfg = settings(DATABASE_URL=migrated_db, API_WS_POLL_SECONDS=0.5)
    ticket, _ = issue_ws_ticket(cfg, Role.READ)

    def run() -> None:
        with TestClient(create_app(cfg)) as tc:
            with (
                pytest.raises(WebSocketDisconnect) as exc,
                tc.websocket_connect("/ws/market?symbol=BTCUSDT&timeframe=1m") as ws,
            ):
                ws.receive_json()
            assert exc.value.code == 1008
            with tc.websocket_connect(f"/ws/market?symbol=BTCUSDT&timeframe=1m&ticket={ticket}") as ws:
                msg = ws.receive_json()
                assert msg["type"] == "snapshot" and len(msg["closed"]) == 5
                assert msg["forming"]["close"] == "107"
            with tc.websocket_connect(f"/ws/scanner-status?ticket={ticket}") as ws:
                msg = ws.receive_json()
                assert msg["type"] == "scanner_status" and msg["desired_state"] == "running"

    await asyncio.to_thread(run)
    _ = (Timeframe, ms_to_datetime)
