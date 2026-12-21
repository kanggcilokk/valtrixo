"""Risk settings, position calculator, risk status and journal endpoints against PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.models import SymbolInfo
from valtrixo.db import repositories as repo

pytestmark = pytest.mark.integration
READ, WRITE, ADMIN = "r" * 32, "w" * 32, "a" * 32
SOL = SymbolInfo("SOLUSDT", "SOL", "USDT", "TRADING", True, D("0.01"), D("0.01"), D("0.01"), D(5), 8, 8)
SETTINGS: dict[str, Any] = {
    "trading_capital": "10000",
    "risk_per_trade_pct": "1",
    "max_open_positions": 3,
    "daily_loss_limit_pct": "3",
    "min_risk_reward": "2",
    "max_portfolio_exposure_pct": "50",
    "consecutive_loss_warning": 3,
    "fee_rate_pct": "0.1",
    "slippage_bps": "5",
}


def iso(dt: datetime) -> str:
    return dt.isoformat()


@pytest.fixture
async def api(sessions: async_sessionmaker[AsyncSession]) -> Any:
    async with sessions() as s, s.begin():
        await repo.upsert_assets(s, [SOL])
    app = create_app(
        Settings(
            API_READ_TOKEN=READ, API_WRITE_TOKEN=WRITE, API_ADMIN_TOKEN=ADMIN, API_WS_TICKET_SECRET="s" * 32
        ),
        sessions,
    )

    def make(token: str | None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=headers)

    async with make(READ) as r, make(WRITE) as w, make(None) as anon:
        yield r, w, anon
    async with sessions() as s, s.begin():
        from sqlalchemy import text

        await s.execute(text("DELETE FROM trading_journal"))
        await s.execute(
            text(
                "UPDATE risk_settings SET trading_capital=0, risk_per_trade_pct=1, max_open_positions=3, "
                "daily_loss_limit_pct=3, min_risk_reward=2, max_portfolio_exposure_pct=50, "
                "consecutive_loss_warning=3, fee_rate_pct=0.1, slippage_bps=5"
            )
        )


async def test_risk_settings_roundtrip_and_roles(api: Any) -> None:
    r, w, anon = api
    default = (await r.get("/api/settings/risk")).json()
    assert default["trading_capital"] == "0.00" and default["risk_per_trade_pct"] == "1.000"
    assert (await anon.put("/api/settings/risk", json=SETTINGS)).status_code == 401
    assert (await r.put("/api/settings/risk", json=SETTINGS)).status_code == 403
    saved = await w.put("/api/settings/risk", json=SETTINGS)
    assert saved.status_code == 200 and saved.json()["trading_capital"] == "10000.00"
    bad = await w.put("/api/settings/risk", json={**SETTINGS, "risk_per_trade_pct": "0"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"
    extra = await w.put("/api/settings/risk", json={**SETTINGS, "leverage": 10})
    assert extra.status_code == 422


async def test_calculator(api: Any) -> None:
    r, w, _ = api
    body = {"symbol": "SOLUSDT", "entry_price": "100", "stop_loss": "95", "take_profits": ["115"]}
    no_capital = await r.post("/api/risk/calculate", json=body)
    assert no_capital.status_code == 400 and "modal trading" in no_capital.json()["error"]["message"]

    await w.put("/api/settings/risk", json=SETTINGS)
    res = (await r.post("/api/risk/calculate", json=body)).json()
    # Same arithmetic as the unit test: c = 0.1% fee + 5 bps slippage = 0.0015 per fill.
    assert res["status"] == "ok" and res["quantity"] == "18.89" and res["primary_risk_reward"] == "2.77"
    assert res["inputs"]["step_size"] == "0.01" and res["inputs"]["spread_bps"] is None

    # With a 2 bps spread: c = 0.0016; loss/unit = 100.16 - 94.848 = 5.312; 100 / 5.312 = 18.82
    res = (await r.post("/api/risk/calculate", json={**body, "spread_bps": "2"})).json()
    assert res["quantity"] == "18.82"

    bad = await r.post("/api/risk/calculate", json={**body, "stop_loss": "101"})
    assert bad.status_code == 400 and "hanya long" in bad.json()["error"]["message"]
    assert (await r.post("/api/risk/calculate", json={**body, "symbol": "NOPEUSDT"})).status_code == 404


async def test_journal_lifecycle_stats_and_risk_status(api: Any) -> None:
    r, w, _ = api
    await w.put("/api/settings/risk", json=SETTINGS)
    now = datetime.now(tz=UTC)

    created = await w.post(
        "/api/journal",
        json={
            "symbol": "SOLUSDT",
            "entry_time": iso(now - timedelta(hours=5)),
            "entry_price": "100",
            "quantity": "10",
            "stop_loss": "95",
            "setup": "4H breakout retest",
            "tags": ["breakout"],
        },
    )
    assert created.status_code == 201
    trade = created.json()
    assert trade["status"] == "open" and trade["notional"] == "1000.00" and trade["initial_risk"] == "50.00"

    status = (await r.get("/api/risk/status")).json()
    assert status["open_positions"] == 1 and status["exposure_pct"] == "10.00"

    # The open trade counts against the calculator's limits.
    calc = (
        await r.post(
            "/api/risk/calculate",
            json={"symbol": "SOLUSDT", "entry_price": "100", "stop_loss": "95", "take_profits": ["115"]},
        )
    ).json()
    assert calc["inputs"]["open_positions"] == 1 and calc["exposure_after_pct"] == "28.89"

    closed = (
        await w.patch(
            f"/api/journal/{trade['id']}",
            json={"exit_time": iso(now - timedelta(hours=1)), "exit_price": "110", "fees": "1"},
        )
    ).json()
    # (110 - 100) x 10 - 1 = 99; R = 99 / ((100 - 95) x 10) = 1.98; held 4 h
    assert (
        closed["realized_pnl"] == "99" and closed["r_multiple"] == "1.98" and closed["holding_hours"] == "4.0"
    )

    loss = await w.post(
        "/api/journal",
        json={
            "symbol": "SOLUSDT",
            "entry_time": iso(now - timedelta(hours=3)),
            "entry_price": "100",
            "quantity": "10",
            "stop_loss": "95",
            "exit_time": iso(now - timedelta(minutes=30)),
            "exit_price": "90",
        },
    )
    assert loss.json()["realized_pnl"] == "-100" and loss.json()["r_multiple"] == "-2.00"

    await w.post(
        "/api/journal",
        json={  # paper trades never touch live risk numbers
            "symbol": "SOLUSDT",
            "is_paper": True,
            "entry_time": iso(now - timedelta(hours=2)),
            "entry_price": "100",
            "quantity": "50",
        },
    )

    body = (await r.get("/api/journal")).json()
    assert len(body["entries"]) == 2
    s = body["stats"]
    assert (s["closed_trades"], s["wins"], s["losses"]) == (2, 1, 1)
    assert s["win_rate_pct"] == "50.00" and s["net_pnl"] == "-1.00" and s["profit_factor"] == "0.99"
    assert s["average_r"] == "-0.01" and s["current_loss_streak"] == 1
    assert len((await r.get("/api/journal", params={"is_paper": "true"})).json()["entries"]) == 1

    status = (await r.get("/api/risk/status")).json()
    # "today" is the UTC day: just after midnight the exits above can fall on yesterday
    today = now.date()
    pnl_today = (99 if (now - timedelta(hours=1)).date() == today else 0) + (
        -100 if (now - timedelta(minutes=30)).date() == today else 0
    )
    used = f"{max(0, -pnl_today) / 300 * 100:.2f}"  # of the 300 USDT daily loss limit
    assert status["open_positions"] == 0 and Decimal(status["realized_pnl_today"]) == pnl_today
    assert status["daily_loss_used_pct"] == used and status["consecutive_losses"] == 1

    reopened = (
        await w.patch(f"/api/journal/{trade['id']}", json={"exit_time": None, "exit_price": None})
    ).json()
    assert reopened["status"] == "open" and reopened["realized_pnl"] is None

    assert (await w.delete(f"/api/journal/{trade['id']}")).status_code == 204
    assert (await w.delete(f"/api/journal/{trade['id']}")).status_code == 404


async def test_journal_validation_and_roles(api: Any) -> None:
    r, w, anon = api
    now = datetime.now(tz=UTC)
    base = {
        "symbol": "SOLUSDT",
        "entry_time": iso(now - timedelta(hours=1)),
        "entry_price": "100",
        "quantity": "1",
    }
    assert (await anon.post("/api/journal", json=base)).status_code == 401
    assert (await r.post("/api/journal", json=base)).status_code == 403
    cases = [
        ({"stop_loss": "100"}, 422),
        ({"exit_time": iso(now)}, 422),
        ({"entry_time": iso(now + timedelta(hours=1))}, 422),
        ({"exit_time": iso(now - timedelta(hours=2)), "exit_price": "101"}, 422),
        ({"entry_time": "2026-01-01T00:00:00"}, 422),  # naive datetime rejected
        ({"symbol": "NOPEUSDT"}, 404),
        ({"quantity": "0"}, 422),
    ]
    for change, code in cases:
        res = await w.post("/api/journal", json={**base, **change})
        assert res.status_code == code, (change, res.json())
    ok = (await w.post("/api/journal", json=base)).json()
    res = await w.patch(f"/api/journal/{ok['id']}", json={"quantity": None})
    assert res.status_code == 422


async def test_writes_open_in_development_without_tokens(sessions: async_sessionmaker[AsyncSession]) -> None:
    app = create_app(Settings(), sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        res = await c.put("/api/settings/risk", json=SETTINGS)
    assert res.status_code == 200
    async with sessions() as s, s.begin():
        from sqlalchemy import text

        await s.execute(text("UPDATE risk_settings SET trading_capital=0"))
