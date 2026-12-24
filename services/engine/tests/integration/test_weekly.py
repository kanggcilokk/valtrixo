"""The weekly recap on PostgreSQL: once, on Monday morning, and never in the way of the signals."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text, update

from tests.integration.conftest import ENGINE_ROOT
from tests.integration.test_ai_api import READ, SECRET
from tests.integration.test_mode_paper_live import RISING, World, healthy, world  # noqa: F401
from tests.unit.test_layout import balanced
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, ms_to_datetime, now_ms
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    AssetDecision,
    ModeTrade,
    NotificationLog,
    PortfolioTransaction,
    TradingJournal,
)
from valtrixo.db.session import create_engine
from valtrixo.decision import weekly
from valtrixo.decision.weekly import WeeklyRecap

pytestmark = pytest.mark.integration
WRITE = "w" * 32


@pytest.fixture
async def monday(world: World) -> AsyncIterator[World]:  # noqa: F811
    """The world just before a Monday 00:00 UTC, with the recap switched on."""
    world.day = world.now = weekly.monday(now_ms()) - 7 * DAY_MS
    world.engine.recap = WeeklyRecap(world.engine.settings)
    await healthy(world)
    yield world


async def recaps(w: World) -> list[NotificationLog]:
    return [m for m in await w.rows(NotificationLog) if m.kind == "weekly"]


async def portfolio(w: World) -> None:
    at = ms_to_datetime(w.day)
    async with w.sessions() as s, s.begin():
        for kind, asset, quantity, price, days in (
            ("DEPOSIT", "USDT", "1000", None, 20),
            ("BUY", "ETH", "10", "18", 15),
        ):
            s.add(
                PortfolioTransaction(
                    kind=kind,
                    asset=asset,
                    quantity=Decimal(quantity),
                    price=Decimal(price) if price else None,
                    executed_at=at - timedelta(days=days),
                )
            )
        s.add(
            AssetDecision(
                market="spot",
                symbol="ETHUSDT",
                kind="holding",
                decision="FULL_SELL",
                since=at,
                reasons=[],
                risks=[],
                details={},
                engine_version="1.0",
                data_as_of=at,
            )
        )


async def test_the_recap_comes_once_on_monday_morning(monday: World) -> None:
    await monday.report()
    await portfolio(monday)
    await monday.close()  # 00:00: the signals of the new week first
    await monday.step()
    assert await recaps(monday) == []
    await monday.step()  # 00:30
    (sent,) = await recaps(monday)
    assert sent.status == "sent" and sent.fingerprint == f"weekly:{ms_to_datetime(monday.day):%Y-%m-%d}"
    assert monday.telegram.texts()[-1] == sent.text and balanced(sent.text)
    eth, before = RISING[-1] / 10, RISING[-8] / 10
    for words in (
        "JUAL SEMUA ETH",
        "BTC 200.8",
        "di atas rata-rata 200 harinya",
        "2 dibuka, 0 selesai, 2 masih jalan",
        "Spot panjang   0/30",
        f"Nilai <b>{820 + 10 * eth:,.2f} USDT</b>",
        f"{10 * (eth - before):+.2f} USDT",
        f"ETH  {(eth / before - 1) * 100:+.1f}%",
    ):
        assert words in sent.text, words
    monday.engine = monday.build()  # a restart
    monday.engine.recap = WeeklyRecap(monday.engine.settings)
    await monday.step(bars=4)
    assert len(await recaps(monday)) == 1


async def test_a_server_that_was_off_makes_up_for_it_but_not_for_ever(monday: World) -> None:
    await monday.close()
    await monday.step(bars=30 * 4)  # Tuesday morning
    (late,) = await recaps(monday)
    assert "belum lolos uji" in late.text or "Belum ada mode" in late.text
    async with monday.sessions() as s, s.begin():
        recap = WeeklyRecap(monday.engine.settings)
        assert not await recap.run(s, monday.day + 7 * DAY_MS + 29 * 60_000)
        assert not await recap.run(s, monday.day + 7 * DAY_MS + 37 * HOUR_MS)


async def test_it_has_its_own_switch(monday: World) -> None:
    async with monday.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(notify_weekly=False))
    await monday.close()
    await monday.step(bars=2)
    (kept,) = await recaps(monday)
    assert kept.status == "muted" and monday.telegram.texts() == []


async def test_an_error_in_the_recap_leaves_the_signals_alone(
    monday: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_a: Any) -> Any:
        raise RuntimeError("rusak")

    await monday.report()
    monkeypatch.setattr(weekly, "collect", broken)
    await monday.close()
    out = await monday.step(bars=2)
    assert out["bar"] == monday.now - 900_000 and await recaps(monday) == []
    assert {t.symbol for t in await monday.rows(ModeTrade)} == {"BTCUSDT", "ETHUSDT"}
    monkeypatch.undo()
    await monday.step()  # the next candle tries again
    assert len(await recaps(monday)) == 1


async def test_what_the_journal_and_the_modes_did(monday: World) -> None:
    await monday.report()
    at = ms_to_datetime(monday.day)
    async with monday.sessions() as s, s.begin():
        eth = (await s.execute(Asset.__table__.select().where(Asset.symbol == "ETHUSDT"))).first()
        assert eth is not None
        for days, pnl, paper in ((3, "24.1", False), (9, "50", False), (2, "7", True), (None, None, False)):
            done = days is not None
            s.add(
                TradingJournal(
                    asset_id=eth.id,
                    is_paper=paper,
                    entry_time=at - timedelta(days=12),
                    entry_price=Decimal(20),
                    quantity=Decimal(1),
                    exit_time=at - timedelta(days=days) if done and days else None,
                    exit_price=Decimal(21) if done else None,
                    realized_pnl=Decimal(pnl) if pnl else None,
                )
            )
    await monday.close()
    await monday.step(bars=2)
    (sent,) = await recaps(monday)
    assert "1 trade ditutup, hasil <b>+24.10 USDT</b>. 1 masih terbuka." in sent.text


async def test_the_page_can_send_it_now(monday: World) -> None:
    await monday.report()
    await portfolio(monday)
    settings = Settings(
        API_READ_TOKEN=READ,
        API_WRITE_TOKEN=WRITE,
        API_WS_TICKET_SECRET="s" * 32,
        AI_KEY_ENCRYPTION_SECRET=SECRET,
        DECISION_ENGINE_ENABLED=True,
    )
    app = create_app(settings, monday.sessions)
    app.state.telegram_factory = monday.telegram.client
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        read, write = ({"Authorization": f"Bearer {t}"} for t in (READ, WRITE))
        assert (await api.post("/api/alerts/telegram/recap", headers=read)).status_code == 403
        assert (await api.post("/api/alerts/telegram/recap", headers=write)).json() == {"ok": True}
        said = monday.telegram.texts()[-1]
        assert "Rekap mingguan" in said and "Harga ETH belum ada" in said  # these candles end days ago
        assert await recaps(monday) == []
        assert (await api.get("/api/alerts/settings", headers=read)).json()["notify_weekly"] is True
        off = await api.put(
            "/api/alerts/telegram", headers=write, json={"enabled": True, "notify_weekly": False}
        )
        assert off.json()["notify_weekly"] is False and off.json()["notify_decisions"] is True
        kept = await api.put("/api/alerts/telegram", headers=write, json={"enabled": True})
        assert kept.json()["notify_weekly"] is False
        assert kept.json()["notify_trial"] is True
        silent = await api.put(
            "/api/alerts/telegram", headers=write, json={"enabled": True, "notify_trial": False}
        )
        assert silent.json()["notify_trial"] is False and silent.json()["notify_signals"] is True


def test_the_downgrade_keeps_the_messages_that_were_sent(migrated_db: str) -> None:
    async def run(sql: str) -> list[Any]:
        engine = create_engine(Settings(DATABASE_URL=migrated_db))
        try:
            async with engine.begin() as c:
                result = await c.execute(text(sql))
                return [tuple(r) for r in result.all()] if result.returns_rows else []
        finally:
            await engine.dispose()

    asyncio.run(run("DELETE FROM notification_log"))
    asyncio.run(
        run(
            "INSERT INTO notification_log (fingerprint, kind, text) "
            "VALUES ('weekly:x','weekly','x'), ('mode:1:new','trial','x')"
        )
    )
    cfg = Config(str(ENGINE_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = migrated_db
    try:
        command.downgrade(cfg, "0013")
        assert asyncio.run(run("SELECT kind FROM notification_log")) == [("decision",)] * 2
    finally:
        command.upgrade(cfg, "head")
        asyncio.run(run("DELETE FROM notification_log"))
