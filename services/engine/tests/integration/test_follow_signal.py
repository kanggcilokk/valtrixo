"""From a signal to the owner's own position and back out: recorded by hand, advised by the signal's exits."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.test_mode_paper_live import FALLING, RISING, World, healthy, world  # noqa: F401
from tests.integration.test_portfolio_api import READ, WRITE, FakePrices
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db.models import (
    AssetDecision,
    ModeTrade,
    NotificationLog,
    PortfolioTransaction,
    TradingJournal,
)
from valtrixo.decision import modes as mo
from valtrixo.decision import paper_service as ps
from valtrixo.decision import trend as tr
from valtrixo.decision.service import DecisionService
from valtrixo.signals.bars import Bars

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds


@pytest.fixture
async def api(sessions: async_sessionmaker[AsyncSession]) -> Any:
    settings = Settings(API_READ_TOKEN=READ, API_WRITE_TOKEN=WRITE, API_WS_TICKET_SECRET="s" * 32)
    prices = FakePrices()
    prices.now["SOLUSDT"] = Decimal(170)
    app = create_app(settings, sessions, prices)
    auth = {"Authorization": f"Bearer {WRITE}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t", headers=auth
    ) as client:
        yield client


async def signals(w: World, monkeypatch: pytest.MonkeyPatch, *modes: str) -> None:
    """A SOL signal of every mode at 170 with an ATR of 8, entered in the PAPER account."""
    await healthy(w)
    for mode in modes:
        await w.report(mode)

    async def found(_self: Any, _s: Any, _m: mo.Mode, _c: dict[str, Bars], _at: int) -> list[Any]:
        return [ps._Candidate("SOLUSDT", 170.0, 8.0, 1e8)]

    monkeypatch.setattr(ps.ModesPaper, "_days", found)
    w.engine.decisions = DecisionService(w.engine.settings, w.engine)
    await w.close()
    await w.step()


async def own(w: World, kind: str = "holding") -> list[AssetDecision]:
    return [d for d in await w.rows(AssetDecision) if d.kind == kind]


def trade(
    kind: str, qty: str, price: str, at: Any, link: int | None = None, asset: str = "SOL"
) -> dict[str, Any]:
    return {
        "kind": kind,
        "asset": asset,
        "quantity": qty,
        "price": price,
        "executed_at": at.isoformat(),
        "mode_trade_id": link,
    }


async def test_a_followed_buy_is_guided_to_its_sale(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await signals(world, monkeypatch, "spot_days")
    (signal,) = await world.rows(ModeTrade)
    (offered,) = (await api.get("/api/decisions/linkable?market=spot")).json()
    assert offered["id"] == signal.id and offered["symbol"] == "SOLUSDT" and offered["held"] == 0
    assert (await api.get("/api/decisions/linkable?market=futures")).json() == []

    # some SOL was held already, for no particular signal (its own advice: test_decisions.py)
    now = ms_to_datetime(world.now)
    put = "/api/portfolio/transactions"
    assert (await api.post(put, json=trade("BUY", "10", "150", now - timedelta(days=30)))).status_code == 201
    bought = await api.post(put, json=trade("BUY", "2", "171", now, signal.id))
    assert bought.status_code == 201 and bought.json()["follows"] == "spot_days"
    sent = len(world.telegram.texts())
    await world.step()
    rows = {d.ref_id: d for d in await own(world)}
    assert set(rows) == {signal.id} and rows[signal.id].details["quantity"] == "2"
    mine = rows[signal.id]
    assert mine.decision == "HOLD" and mine.details["stop"] == pytest.approx(171 - 16)
    assert mine.details["targets"] == pytest.approx([171 + 32, 171 + 64]) and mine.details["term"] == "days"
    told = world.telegram.texts()[sent:]
    assert len(told) == 1 and "Posisi SOL tercatat" in told[0] and "Stop   155" in told[0]
    await world.step()
    assert len(world.telegram.texts()) == sent + 1  # once
    paper = (await api.get("/api/decisions/paper")).json()["modes"][0]["running"][0]
    assert paper["followed"] is True

    # the first target: one message, about the owner's position, not a second one about the PAPER trade
    sent = len(world.telegram.texts())
    await world.step({"SOLUSDT": 1.21})
    told = world.telegram.texts()[sent:]
    assert [t for t in told if "SOL" in t] == told and len(told) == 1
    assert "JUAL SEBAGIAN SOL" in told[0] and "Jual <b>0.6 SOL</b>" in told[0]
    assert (await world.trades("spot_days"))["SOLUSDT"].hits == ["tp1"]
    mine = next(d for d in await own(world) if d.ref_id == signal.id)
    assert mine.decision == "PARTIAL_SELL" and mine.details["sell_pct"] == pytest.approx(0.3)
    held = {t.id: t.quantity for t in await world.rows(PortfolioTransaction)}
    assert len(held) == 2  # advice never writes to the portfolio

    # sold as advised: nothing left to do until the next level
    now = ms_to_datetime(world.now)
    assert (await api.post(put, json=trade("SELL", "0.6", "206", now, signal.id))).status_code == 201
    sent = len(world.telegram.texts())
    await world.step()
    mine = next(d for d in await own(world) if d.ref_id == signal.id)
    assert mine.decision == "HOLD" and mine.details["quantity"] == "1.4"
    assert world.telegram.texts()[sent:] == []

    # back to the entry: the rest goes
    await world.step({"SOLUSDT": 0.80})
    told = world.telegram.texts()[sent:]
    assert len(told) >= 1 and any("JUAL SEMUA SOL" in t and "Jual <b>1.4 SOL</b>" in t for t in told)
    assert not any("(PAPER)" in t and "SOL" in t for t in told)

    refused = await api.post(put, json=trade("SELL", "5", "160", ms_to_datetime(world.now), signal.id))
    assert refused.status_code == 409 and "sisa posisi dari sinyal" in refused.json()["error"]["message"]
    now = ms_to_datetime(world.now)
    assert (await api.post(put, json=trade("SELL", "1.4", "160", now, signal.id))).status_code == 201
    await world.step()
    assert await own(world) == []
    assert {m.kind for m in await world.rows(NotificationLog)} <= {"decision", "signal", "exit"}


async def test_a_coin_no_longer_tracked_gets_no_advice_and_the_paper_messages_again(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await signals(world, monkeypatch, "spot_days")
    (signal,) = await world.rows(ModeTrade)
    body = trade("BUY", "2", "171", ms_to_datetime(world.now), signal.id)
    await api.post("/api/portfolio/transactions", json=body)
    await api.patch("/api/portfolio/assets/SOL", json={"tracked": False})
    await world.step({"SOLUSDT": 1.21})
    assert await own(world) == []
    assert "PAPER" in world.telegram.texts()[-1] and "TP1 tercapai" in world.telegram.texts()[-1]


async def test_a_followed_futures_trade_in_the_journal(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await signals(world, monkeypatch, "futures_days_long")
    (signal,) = await world.rows(ModeTrade)
    body = {
        "symbol": "SOLUSDT",
        "market": "futures",
        "side": "long",
        "leverage": 2,
        "entry_time": ms_to_datetime(world.now).isoformat(),
        "entry_price": "171",
        "quantity": "3",
        "mode_trade_id": signal.id,
    }
    wrong = await api.post("/api/journal", json=body | {"side": "short"})
    assert wrong.status_code == 422 and "bukan untuk trade ini" in wrong.json()["error"]["message"]
    assert (await api.post("/api/journal", json=body | {"is_paper": True})).status_code == 422
    made = await api.post("/api/journal", json=body)
    assert made.status_code == 201 and made.json()["follows"] == "futures_days_long"
    assert (await api.get("/api/journal")).json()["entries"][0]["mode_trade_id"] == signal.id
    await world.step()
    (d,) = await own(world, "position")
    assert d.decision == "HOLD_LONG" and d.ref_id == made.json()["id"] and d.details["leverage"] == 2
    assert "Posisi SOL tercatat" in world.telegram.texts()[-1] and "Tutup 30%" in world.telegram.texts()[-1]
    sent = len(world.telegram.texts())
    await world.step({"SOLUSDT": 0.85})
    (d,) = await own(world, "position")
    assert d.decision == "CLOSE_LONG"
    (told,) = world.telegram.texts()[sent:]
    assert "TUTUP LONG SOL" in told and "Kena stop loss" in told
    async with world.sessions() as s:
        (entry,) = (await s.execute(select(TradingJournal))).scalars()
        assert entry.exit_time is None  # only the owner closes it


async def test_a_followed_short_on_btc_ends_when_its_trend_turns(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tr, "JOIN_DAYS", 10_000)  # BTC has been falling for a year here
    await world.history("BTCUSDT", FALLING, 9e8)
    await world.history("ETHUSDT", RISING / 10, 5e8)
    await world.history("SOLUSDT", RISING, 2e8)
    await world.report("futures_trend", side="both")
    world.engine.decisions = DecisionService(world.engine.settings, world.engine)
    await world.close()
    await world.step()
    signal = (await world.trades("futures_trend"))["BTCUSDT"]
    offered = (await api.get("/api/decisions/linkable?market=futures")).json()
    assert {(x["symbol"], x["side"], x["term"]) for x in offered} == {
        ("BTCUSDT", "short", "trend"),
        ("ETHUSDT", "long", "trend"),
    }
    price = world.last["BTCUSDT"]
    entry = {
        "symbol": "BTCUSDT",
        "is_paper": False,
        "market": "futures",
        "side": "short",
        "leverage": 1,
        "quantity": "0.1",
        "entry_price": f"{price:.2f}",
        "entry_time": ms_to_datetime(world.now).isoformat(),
        "mode_trade_id": signal.id,
    }
    created = await api.post("/api/journal", json=entry)
    assert created.status_code == 201, created.text
    sent = len(world.telegram.texts())
    await world.step()
    (mine,) = await own(world, "position")
    assert mine.decision == "HOLD_SHORT" and mine.details["stop"] == pytest.approx(
        price + 3 * signal.atr, rel=1e-3
    )
    assert mine.details["until"] is None and "dua dari tiga rata-rata" in " ".join(mine.reasons)
    (told,) = world.telegram.texts()[sent:]
    assert "ikut sinyal trend BTC dan ETH" in told and "Pasang stop itu sendiri" in told
    # up a little every day, never through the stop: closed at the first close without a majority
    for _ in range(40):
        await world.next_midnight({"BTCUSDT": 1.012})
        (mine,) = await own(world, "position")
        if mine.decision == "CLOSE_SHORT":
            break
    said = " ".join(mine.reasons)
    assert mine.decision == "CLOSE_SHORT" and ("sudah ganti arah" in said or "stop loss" in said)
    assert "TUTUP SHORT BTC" in world.telegram.texts()[-1]


async def test_a_long_term_position_is_sold_when_the_market_turns(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
) -> None:
    await healthy(world)
    await world.report("spot_weeks")
    world.engine.decisions = DecisionService(world.engine.settings, world.engine)
    await world.close()
    await world.step()
    signal = (await world.trades("spot_weeks"))["ETHUSDT"]
    price = f"{world.last['ETHUSDT']:.4f}"
    now = ms_to_datetime(world.now)
    made = await api.post(
        "/api/portfolio/transactions", json=trade("BUY", "4", price, now, signal.id, asset="ETH")
    )
    assert made.status_code == 201
    await world.step()
    (d,) = await own(world)
    assert d.decision == "HOLD" and d.details["term"] == "weeks" and d.details["targets"] == []
    await world.next_midnight({"BTCUSDT": 0.5})  # BTC under its average, ETH unchanged
    (d,) = await own(world)
    assert d.decision == "FULL_SELL" and "BTC turun ke bawah rata-rata" in d.reasons[0]
    assert "JUAL SEMUA ETH" in world.telegram.texts()[-1] or any(
        "JUAL SEMUA ETH" in t for t in world.telegram.texts()[-3:]
    )


async def test_a_link_has_to_make_sense(
    world: World,  # noqa: F811
    api: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await signals(world, monkeypatch, "spot_days")
    (signal,) = await world.rows(ModeTrade)
    put, now = "/api/portfolio/transactions", ms_to_datetime(world.now)

    async def why(body: dict[str, Any], code: int = 422) -> str:
        r = await api.post(put, json=body)
        assert r.status_code == code, r.text
        return str(r.json()["error"]["message"])

    assert "tidak ada" in await why(trade("BUY", "1", "170", now, 999_999))
    assert "untuk SOLUSDT Spot" in await why(trade("BUY", "1", "3000", now, signal.id, asset="ETH"))
    assert "sebelum sinyalnya keluar" in await why(
        trade("BUY", "1", "170", now - timedelta(days=2), signal.id)
    )
    cash = {"kind": "DEPOSIT", "quantity": "5", "executed_at": now.isoformat(), "mode_trade_id": signal.id}
    assert (await api.post(put, json=cash)).status_code == 422

    # a link can be added and taken away later, and the history shows it
    made = (await api.post(put, json=trade("BUY", "1", "170", now))).json()
    linked = (await api.put(f"{put}/{made['id']}", json=trade("BUY", "1", "170", now, signal.id))).json()
    assert linked["mode_trade_id"] == signal.id and linked["audit"][-1]["after"]["mode_trade_id"] == signal.id
    assert (await api.get("/api/decisions/linkable?market=spot")).json()[0]["held"] == 1
    # the buy cannot go while a sale of its position stands
    sold = (
        await api.post(put, json=trade("SELL", "1", "175", ms_to_datetime(world.now + BAR), signal.id))
    ).json()
    assert (await api.post(f"{put}/{made['id']}/reverse", json={})).status_code == 409
    assert (await api.put(f"{put}/{made['id']}", json=trade("BUY", "1", "170", now))).status_code == 409
    assert (await api.post(f"{put}/{sold['id']}/reverse", json={})).status_code == 200
    assert (await api.post(f"{put}/{made['id']}/reverse", json={})).status_code == 200
