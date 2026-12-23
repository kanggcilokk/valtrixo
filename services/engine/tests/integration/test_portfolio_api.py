"""Portfolio endpoints against PostgreSQL, with a stand-in for Binance prices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D, candle
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.models import SymbolInfo
from valtrixo.core.timeframes import MINUTE_MS
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import repositories as repo
from valtrixo.market.universe import UniverseSelection
from valtrixo.portfolio.prices import PriceUnavailableError, UnknownSymbolError

pytestmark = pytest.mark.integration
READ, WRITE, ADMIN = "r" * 32, "w" * 32, "a" * 32
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakePrices:
    def __init__(self) -> None:
        self.now: dict[str, Decimal] = {"BTCUSDT": D(60000), "ETHUSDT": D(3500), "BNBUSDT": D(600)}
        self.history: dict[str, Decimal] = {"BNBUSDT": D(500)}
        self.down = False

    async def current(self, symbols: list[str]) -> dict[str, Decimal]:
        if self.down:
            raise PriceUnavailableError("offline")
        return {s: self.now[s] for s in symbols if s in self.now}

    async def at(self, symbol: str, when: datetime) -> Decimal | None:
        if self.down:
            raise PriceUnavailableError("offline")
        if symbol not in self.now:
            raise UnknownSymbolError(symbol)
        return self.history.get(symbol)

    async def exists(self, symbol: str) -> bool | None:
        return None if self.down else symbol in self.now

    async def aclose(self) -> None:
        return None


def at(hours: float) -> str:
    return (T0 + timedelta(hours=hours)).isoformat()


def tx(
    kind: str, asset: str = "USDT", qty: str = "1", price: str | None = None, h: float = 0, **kw: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {"kind": kind, "asset": asset, "quantity": qty, "executed_at": at(h), **kw}
    if price is not None:
        body["price"] = price
    return body


@pytest.fixture
async def api(sessions: async_sessionmaker[AsyncSession]) -> Any:
    prices = FakePrices()
    app = create_app(
        Settings(
            API_READ_TOKEN=READ, API_WRITE_TOKEN=WRITE, API_ADMIN_TOKEN=ADMIN, API_WS_TICKET_SECRET="s" * 32
        ),
        sessions,
        prices,
    )

    def make(token: str | None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=headers)

    async with make(READ) as r, make(WRITE) as w, make(None) as anon:
        yield r, w, anon, prices


async def post(w: httpx.AsyncClient, body: dict[str, Any], code: int = 201) -> dict[str, Any]:
    resp = await w.post("/api/portfolio/transactions", json=body)
    assert resp.status_code == code, resp.text
    out: dict[str, Any] = resp.json()
    return out


async def test_writes_need_the_write_token(api: Any) -> None:
    r, _w, anon, _p = api
    body = tx("DEPOSIT", qty="100")
    assert (await anon.post("/api/portfolio/transactions", json=body)).status_code == 401
    assert (await r.post("/api/portfolio/transactions", json=body)).status_code == 403
    assert (await anon.get("/api/portfolio/overview")).status_code == 401


async def test_overview_keeps_capital_balance_and_pnl_apart(api: Any) -> None:
    r, w, _anon, _p = api
    await post(w, tx("DEPOSIT", qty="10000", h=0))
    buy = await post(w, tx("BUY", "btc", "0.1", "50000", 1, fee="5", fee_asset="USDT"))
    assert buy["asset"] == "BTC" and buy["fee_usdt_source"] == "usdt" and D(buy["total"]) == 5000
    await post(w, tx("BUY", "ETH", "1", "3000", 2))
    await post(w, tx("SELL", "ETH", "0.5", "3600", 3))
    o = (await r.get("/api/portfolio/overview")).json()
    assert D(o["invested"]) == D(5005) + D(1500)
    assert D(o["market_value"]) == D(6000) + D(1750)
    assert D(o["usdt_balance"]) == D(10000) - D(5005) - D(3000) + D(1800)
    assert D(o["total_value"]) == D(o["market_value"]) + D(o["usdt_balance"])
    assert D(o["realized_pnl"]) == D(300)
    assert D(o["unrealized_pnl"]) == D(995) + D(250)
    assert o["complete"] is True and o["warnings"] == []
    assert [h["asset"] for h in o["holdings"]] == ["BTC", "ETH"]
    btc = o["holdings"][0]
    assert btc["tracked"] is True and btc["price_source"] == "binance" and D(btc["avg_cost"]) == D(50050)


async def test_unknown_pair_future_time_and_oversell_are_refused(api: Any) -> None:
    r, w, _anon, _p = api
    resp = await w.post("/api/portfolio/transactions", json=tx("BUY", "BTCC", "1", "1"))
    assert resp.status_code == 400 and "BTCCUSDT" in resp.json()["error"]["message"]
    future = tx("DEPOSIT", qty="1") | {"executed_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
    assert (await w.post("/api/portfolio/transactions", json=future)).status_code == 400
    await post(w, tx("BUY", "BTC", "0.5", "50000", 0))
    resp = await w.post("/api/portfolio/transactions", json=tx("SELL", "BTC", "0.6", "60000", 1))
    assert resp.status_code == 409 and "melebihi saldo" in resp.json()["error"]["message"]
    listed = (await r.get("/api/portfolio/transactions")).json()["transactions"]
    assert len(listed) == 1  # the refused sale was not stored


async def test_bnb_fee_is_valued_at_the_trade_minute_or_by_hand(api: Any) -> None:
    r, w, _anon, prices = api
    auto = await post(w, tx("BUY", "ETH", "1", "3000", 0, fee="0.005", fee_asset="bnb"))
    assert (auto["fee_asset"], auto["fee_usdt"], auto["fee_usdt_source"]) == ("BNB", "2.50000000", "auto")
    manual = await post(w, tx("BUY", "ETH", "1", "3100", 1, fee="0.005", fee_asset="BNB", fee_usdt="2.7"))
    assert (manual["fee_usdt"], manual["fee_usdt_source"]) == ("2.7", "manual")
    prices.down = True
    resp = await w.post(
        "/api/portfolio/transactions", json=tx("BUY", "ETH", "1", "3000", 2, fee="1", fee_asset="BNB")
    )
    assert resp.status_code == 503 and "manual" in resp.json()["error"]["message"]
    await post(
        w, tx("BUY", "ETH", "1", "3000", 2, fee="0.004", fee_asset="BNB", fee_usdt="2")
    )  # still possible
    prices.down = False
    eth = (await r.get("/api/portfolio/assets/eth")).json()["holding"]
    assert D(eth["cost"]) == D(9100) + D("2.5") + D("2.7") + D(2)


async def test_bnb_fee_comes_out_of_a_bnb_holding(api: Any) -> None:
    r, w, _anon, _p = api
    await post(w, tx("BUY", "BNB", "1", "450", 0))
    await post(w, tx("BUY", "ETH", "1", "3000", 1, fee="0.01", fee_asset="BNB"))
    bnb = (await r.get("/api/portfolio/assets/BNB")).json()
    assert D(bnb["holding"]["quantity"]) == D("0.99")
    assert D(bnb["holding"]["realized_pnl"]) == D(5) - D("4.5")  # 0.01 BNB valued 500, bought at 450
    assert [t["asset"] for t in bnb["transactions"]] == ["ETH", "BNB"]  # the fee payment is listed too


async def test_editing_an_old_buy_recomputes_and_is_audited(api: Any) -> None:
    r, w, _anon, _p = api
    first = await post(w, tx("BUY", "BTC", "1", "40000", 0))
    await post(w, tx("BUY", "BTC", "1", "50000", 1))
    await post(w, tx("SELL", "BTC", "1.5", "60000", 2))
    too_small = tx("BUY", "BTC", "0.4", "40000", 0)
    resp = await w.put(f"/api/portfolio/transactions/{first['id']}", json=too_small)
    assert resp.status_code == 409 and "SELL 1,5 BTC" in resp.json()["error"]["message"]
    fixed = tx("BUY", "BTC", "1", "42000", 0, note="harga salah ketik")
    edited = (await w.put(f"/api/portfolio/transactions/{first['id']}", json=fixed)).json()
    assert [a["action"] for a in edited["audit"]] == ["create", "edit"]
    assert (
        edited["audit"][1]["before"]["price"] == "40000" and edited["audit"][1]["after"]["price"] == "42000"
    )
    o = (await r.get("/api/portfolio/overview")).json()
    assert D(o["realized_pnl"]) == D(90000) - D(69000)  # 1.5 x 60000 - 1.5 x 46000
    same = (await w.put(f"/api/portfolio/transactions/{first['id']}", json=fixed)).json()
    assert len(same["audit"]) == 2  # no change, no new audit row
    respelled = fixed | {"price": "42000.00", "quantity": "1.0", "executed_at": "2026-12-01T16:00:00+07:00"}
    again = (await w.put(f"/api/portfolio/transactions/{first['id']}", json=respelled)).json()
    assert len(again["audit"]) == 2  # same instant and amounts written differently: still no change


async def test_reversing_keeps_history_and_protects_later_sales(api: Any) -> None:
    r, w, _anon, _p = api
    buy = await post(w, tx("BUY", "ETH", "2", "3000", 0))
    sale = await post(w, tx("SELL", "ETH", "1", "3500", 1))
    resp = await w.post(f"/api/portfolio/transactions/{buy['id']}/reverse", json={})
    assert resp.status_code == 409 and "tidak bisa dibatalkan" in resp.json()["error"]["message"]
    rev = (
        await w.post(f"/api/portfolio/transactions/{sale['id']}/reverse", json={"reason": "salah input"})
    ).json()
    assert rev["status"] == "reversed" and rev["reverse_reason"] == "salah input"
    assert [a["action"] for a in rev["audit"]] == ["create", "reverse"]
    assert (await w.post(f"/api/portfolio/transactions/{sale['id']}/reverse", json={})).status_code == 409
    assert (
        await w.put(f"/api/portfolio/transactions/{sale['id']}", json=tx("SELL", "ETH", "1", "1", 1))
    ).status_code == 409
    o = (await r.get("/api/portfolio/overview")).json()
    assert D(o["holdings"][0]["quantity"]) == 2 and D(o["realized_pnl"]) == 0
    active = (await r.get("/api/portfolio/transactions?include_reversed=false")).json()["transactions"]
    everything = (await r.get("/api/portfolio/transactions")).json()["transactions"]
    assert (len(active), len(everything)) == (1, 2)


async def test_tracking_off_keeps_the_holding_and_its_history(api: Any) -> None:
    r, w, _anon, _p = api
    await post(w, tx("BUY", "BTC", "0.1", "50000", 0))
    off = await w.patch("/api/portfolio/assets/btc", json={"tracked": False, "note": "simpan jangka panjang"})
    assert off.status_code == 200, off.text
    body = off.json()
    assert body["holding"]["tracked"] is False and body["holding"]["note"] == "simpan jangka panjang"
    assert len(body["transactions"]) == 1
    o = (await r.get("/api/portfolio/overview")).json()
    assert o["holdings"][0]["tracked"] is False and D(o["holdings"][0]["quantity"]) == D("0.1")
    assert (await w.patch("/api/portfolio/assets/DOGE", json={"tracked": False})).status_code == 404
    inv = (await w.patch("/api/portfolio/assets/BTC", json={"invalidation_price": "45000"})).json()
    assert inv["holding"]["invalidation_price"] == "45000"
    cleared = (await w.patch("/api/portfolio/assets/BTC", json={"clear_invalidation": True})).json()
    assert cleared["holding"]["invalidation_price"] is None


async def test_prices_fall_back_to_stored_candles_and_warn(
    api: Any, sessions: async_sessionmaker[AsyncSession]
) -> None:
    r, w, _anon, prices = api
    await post(w, tx("BUY", "BTC", "0.1", "50000", 0))
    await post(w, tx("BUY", "ETH", "1", "3000", 1))
    btc = SymbolInfo(
        "BTCUSDT", "BTC", "USDT", "TRADING", True, D("0.01"), D("0.00001"), D("0.00001"), D(5), 8, 8
    )
    async with sessions() as s, s.begin():
        ids = await repo.upsert_assets(s, [btc])
        await repo.upsert_closed_candles(
            s, [candle(1_765_000_000_000 - 1_765_000_000_000 % MINUTE_MS, c="58000")], ids
        )
    prices.down = True
    o = (await r.get("/api/portfolio/overview")).json()
    held = {h["asset"]: h for h in o["holdings"]}
    assert held["BTC"]["price_source"] == "stored" and D(held["BTC"]["price"]) == D(58000)
    assert held["ETH"]["price"] is None and o["complete"] is False
    messages = " ".join(x["message"] for x in o["warnings"])
    assert "ETH" in messages and "tidak bisa dihubungi" in messages


async def test_negative_usdt_balance_is_a_warning(api: Any) -> None:
    r, w, _anon, _p = api
    await post(w, tx("BUY", "BTC", "0.1", "50000", 0))
    o = (await r.get("/api/portfolio/overview")).json()
    assert D(o["usdt_balance"]) == D(-5000)
    assert any("Saldo USDT negatif" in x["message"] for x in o["warnings"])


async def test_audit_rows_cannot_be_changed(api: Any, sessions: async_sessionmaker[AsyncSession]) -> None:
    _r, w, _anon, _p = api
    await post(w, tx("DEPOSIT", qty="100"))
    async with sessions() as s:
        with pytest.raises(DBAPIError, match="append-only"):
            await s.execute(text("UPDATE portfolio_transaction_audit SET reason = 'x'"))
        await s.rollback()
        with pytest.raises(DBAPIError, match="append-only"):
            await s.execute(text("DELETE FROM portfolio_transaction_audit"))


async def test_held_and_tracked_coins_stay_watched(
    api: Any, sessions: async_sessionmaker[AsyncSession]
) -> None:
    _r, w, _anon, _p = api
    await post(w, tx("BUY", "BTC", "0.1", "50000", 0))
    await post(w, tx("BUY", "ETH", "1", "3000", 1))
    await post(w, tx("SELL", "ETH", "1", "3100", 2))  # sold out: no longer watched for the portfolio
    await post(w, tx("BUY", "BNB", "1", "500", 3))
    assert (await w.patch("/api/portfolio/assets/BNB", json={"tracked": False})).status_code == 200
    names = ("BTC", "BNB")
    async with sessions() as s, s.begin():
        assert await prepo.held_symbols(s) == ["BTCUSDT"]
        infos = [
            SymbolInfo(f"{a}USDT", a, "USDT", "TRADING", True, None, None, None, None, 8, 8) for a in names
        ]
        await repo.upsert_assets(s, infos)
        await repo.apply_universe(s, UniverseSelection(held=["BTCUSDT"]), {})
        (row,) = await repo.list_assets(s)
    assert row.symbol == "BTCUSDT" and row.in_universe and row.universe_rank is None
