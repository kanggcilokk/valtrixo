"""Live signals, paper trades and Telegram alerts on PostgreSQL, with a strategy that fires on one bar."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D
from tests.fake_futures import FakeFutures
from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.test_ai_api import ETH, READ, SECRET, WRITE, FakeProvider, save_key, to_candles
from tests.synthetic import trending_15m
from valtrixo.ai.crypto import KeyBox
from valtrixo.ai.providers import AIClient, ProviderConfig
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import HOUR_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    FuturesSymbol,
    LiveStrategy,
    Signal,
    SignalEngineState,
    SignalEvent,
    TradingJournal,
)
from valtrixo.paper.live import SignalEngine, ensure_live_rows
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import F64, STRATEGIES, Strategy, StrategySpec

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds
PLAN = {
    "stop_pct": 0.03,
    "take_profits": [{"pct": 0.02, "fraction": 0.5}, {"pct": 0.04, "fraction": 0.5}],
    "trail_pct": None,
    "breakeven_after_tp1": True,
    "max_hold_hours": 48,
    "stop_mode": "pct",
}


class FiresAt(Strategy):
    """Buys on exactly one 15m bar: the one opening at ``target``."""

    spec = StrategySpec(
        key="test_live",
        name="Test live",
        version="1",
        description="fires on one chosen bar",
        rules=("on the chosen bar",),
        params={},
    )

    def __init__(self) -> None:
        self.target = -1

    def extra_features(self, bars: Bars, f: dict[str, F64]) -> None:
        f["t"] = bars.open_time.astype(np.float64)

    def rules(self, f: dict[str, F64]) -> dict[str, np.ndarray]:
        return {"chosen_bar": f["t"] == float(self.target)}


class World:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], last: int, price: float) -> None:
        self.sessions = sessions
        self.last = last  # open time of the newest stored 15m candle
        self.price = price
        self.now = last + BAR + 40_000
        self.telegram = FakeTelegram()
        self.futures = FakeFutures()
        self.strategy = FiresAt()
        self.engine = SignalEngine(
            Settings(AI_KEY_ENCRYPTION_SECRET=SECRET),
            sessions,
            telegram=self.telegram.client(),
            futures=self.futures.client(),
            clock=lambda: self.now,
        )

    async def add_bar(
        self,
        o: float,
        h: float,
        lo: float,
        c: float,
        *,
        gap: int = 0,
        spot: bool = True,
        futures: bool = True,
    ) -> int:
        """A new closed 15m bar on Spot and on the perpetual (each can be left out to make it late)."""
        t = self.last + BAR * (1 + gap)
        self.futures.bars.setdefault("ETHUSDT", {})[t] = (o, h, lo, c)
        b = Bars(
            Timeframe.M15,
            np.array([t], dtype=np.int64),
            np.array([o]),
            np.array([h]),
            np.array([lo]),
            np.array([c]),
            np.array([1000.0]),
        )
        async with self.sessions() as s, s.begin():
            if spot:
                await repo.upsert_closed_candles(s, to_candles("ETHUSDT", b), await repo.asset_ids(s))
            if futures:
                await frepo.upsert_candles(s, to_candles("ETHUSDT", b))
        self.last = t
        self.now = t + BAR + 40_000
        return t

    async def bars_ready_for_futures(self, bar: int) -> bool:
        return await self.engine.bar_ready(bar)

    async def signals(self) -> list[Signal]:
        async with self.sessions() as s:
            return list((await s.execute(select(Signal).order_by(Signal.id))).scalars())

    async def events(self, signal_id: int) -> list[tuple[str | None, str]]:
        async with self.sessions() as s:
            rows = (
                await s.execute(
                    select(SignalEvent).where(SignalEvent.signal_id == signal_id).order_by(SignalEvent.id)
                )
            ).scalars()
            return [(e.from_state, e.to_state) for e in rows]


@pytest.fixture
async def world(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    # an hour-aligned last bar keeps the next two 15m closes inside the hour (only 15m candles get added)
    last = (now_ms() // HOUR_MS) * HOUR_MS - 2 * HOUR_MS
    n = 7000
    m15 = trending_15m(n, start=last - (n - 1) * BAR, seed=11)
    async with sessions() as s, s.begin():
        ids = await repo.upsert_assets(s, [ETH])
        await s.execute(update(Asset).values(in_universe=True, universe_rank=1))
        for tf in (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1):
            bars = m15 if tf is Timeframe.M15 else aggregate(m15, tf)
            await repo.upsert_closed_candles(s, to_candles("ETHUSDT", bars), ids)
            await frepo.upsert_candles(s, to_candles("ETHUSDT", bars))  # the perpetual's own candles
        s.add(  # ETHUSDT is in the futures universe, with the fake exchange's contract rules
            FuturesSymbol(
                symbol="ETHUSDT",
                step_size=D("0.001"),
                min_qty=D("0.001"),
                min_notional=D(5),
                tick_size=D("0.01"),
                in_universe=True,
                universe_rank=1,
            )
        )
    w = World(sessions, last, float(m15.close[-1]))
    monkeypatch.setitem(STRATEGIES, "test_live", w.strategy)
    w.strategy.target = last
    async with sessions() as s, s.begin():
        rows = await ensure_live_rows(s)
        rows["test_live"].enabled = True
        rows["test_live"].exit_plan = PLAN
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.telegram_token_encrypted = KeyBox(SECRET).encrypt("telegram", TOKEN)
        cfg.telegram_chat_id = "42"
        cfg.enabled = True
    yield w


async def test_signal_becomes_a_paper_trade_and_completes(world: World) -> None:
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 1 and summary["stale"] == []
    (sig,) = await world.signals()
    assert sig.state == "ACTIVE" and sig.setup_key == f"test_live:ETHUSDT:{world.last}"
    assert float(sig.stop_loss) == pytest.approx(float(sig.current_price) * 1.0006 * 0.97, rel=1e-3)
    assert sig.sizing and sig.sizing["nominal_capital"] is True  # no trading capital set: 1,000 USDT nominal
    assert "🟢 <b>BUY ETH</b>" in world.telegram.texts()[0] and "Test live" in world.telegram.texts()[0]
    assert world.telegram.sent[0]["chat_id"] == "42"

    # the same bar again changes nothing
    again = await world.engine.process(world.last)
    assert again["new_signals"] == 0 and len(await world.signals()) == 1

    p = world.price
    await world.add_bar(p, p * 1.004, p * 0.996, p)
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    entry = sig.position["entry_price"]
    assert sig.state == "TRIGGERED" and entry == pytest.approx(p * 1.0006, rel=1e-6)
    assert float(sig.stop_loss) == pytest.approx(entry * 0.97, rel=1e-6)
    assert float(sig.tp1) == pytest.approx(entry * 1.02, rel=1e-6)
    async with world.sessions() as s:
        journal = await s.get(TradingJournal, sig.paper_journal_id)
        assert journal is not None and journal.is_paper and journal.signal_id == sig.id
        assert journal.exit_time is None and float(journal.entry_price) == pytest.approx(entry, rel=1e-6)
        assert journal.setup == "Test live" and journal.tags == ["auto-paper"]

    await world.add_bar(p, entry * 1.025, p * 0.999, entry * 1.02)  # through TP1
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    assert sig.state == "TP1" and sig.position["next_stop"] == pytest.approx(
        entry
    )  # break-even from next bar

    await world.add_bar(entry * 1.02, entry * 1.05, entry * 1.01, entry * 1.045)  # through TP2
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    assert sig.state == "COMPLETED" and sig.closed_at is not None
    # +2% and +4% halves on a 3% stop = 1R before costs; sizing counts costs in the risk, fees cut profit
    assert float(sig.result_r) == pytest.approx(0.85, abs=0.03)
    assert await world.events(sig.id) == [
        (None, "ACTIVE"),
        ("ACTIVE", "TRIGGERED"),
        ("TRIGGERED", "TP1"),
        ("TP1", "TP2"),
        ("TP2", "COMPLETED"),
    ]
    async with world.sessions() as s:
        journal = await s.get(TradingJournal, sig.paper_journal_id)
        assert journal is not None and journal.exit_price is not None
        assert float(journal.exit_price) == pytest.approx(entry * 1.03, rel=2e-3)
        assert float(journal.realized_pnl) > 0
        state = await s.get(SignalEngineState, 1)
        assert (
            state is not None
            and state.last_bar_open == ms_to_datetime(world.last)
            and state.last_error is None
        )
    texts = world.telegram.texts()
    assert (
        len(texts) == 4
        and "masuk di" in texts[1]
        and "TP1 tercapai" in texts[2]
        and "Stop dipindah ke harga entry" in texts[2]
    )
    assert "ditutup, hasil" in texts[3] and "TP2" in texts[3]

    async with world.sessions() as s:  # the history is append-only
        with pytest.raises(DBAPIError):
            async with s.begin():
                await s.execute(text("UPDATE signal_events SET reason='edited'"))


async def test_stop_gap_and_switches(world: World) -> None:
    async with world.sessions() as s, s.begin():
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.notify_exits = False
    await world.engine.process(world.last)
    p = world.price
    await world.add_bar(p, p * 1.002, p * 0.998, p)
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    stop = float(sig.stop_loss)
    await world.add_bar(p, p * 1.001, stop * 0.99, stop * 0.995)
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    assert sig.state == "STOPPED" and float(sig.result_r) == pytest.approx(-1.0, abs=0.12)
    async with world.sessions() as s:
        journal = await s.get(TradingJournal, sig.paper_journal_id)
        assert journal is not None and float(journal.realized_pnl) < 0
    assert len(world.telegram.texts()) == 1  # exit alerts switched off

    # a new signal whose next candle is missing: no entry
    world.strategy.target = world.last
    async with world.sessions() as s, s.begin():
        await s.execute(update(LiveStrategy).values(paper_trading=False, alerts=False))
    assert (await world.engine.process(world.last))["new_signals"] == 1
    await world.add_bar(p, p, p, p, gap=1)
    await world.engine.process(world.last)
    second = (await world.signals())[-1]
    assert second.state == "EXPIRED" and second.paper_journal_id is None
    assert ("ACTIVE", "EXPIRED") in await world.events(second.id)


async def test_tick_waits_for_the_candle_and_skips_stale_data(world: World) -> None:
    world.now = world.last + 2 * BAR + 40_000  # the next bar has closed but is not stored yet
    await world.engine.tick()
    assert await world.signals() == []
    async with world.sessions() as s:
        state = await s.get(SignalEngineState, 1)
        assert state is not None and state.last_run_at is None
    p = world.price
    world.strategy.target = world.last + BAR
    await world.add_bar(p, p, p, p)
    world.engine._last_check = 0
    await world.engine.tick()
    assert len(await world.signals()) == 1

    # a day later with no new candles: nothing is published on stale data
    world.strategy.target = world.last
    world.now += 24 * HOUR_MS
    summary = await world.engine.process(Timeframe.M15.last_closed_open_time(world.now))
    assert summary["new_signals"] == 0 and summary["stale"] == ["ETHUSDT"]
    (sig,) = await world.signals()
    assert sig.state == "EXPIRED"  # no candle ever came to enter on


@pytest.fixture
async def api(world: World) -> AsyncIterator[dict[str, Any]]:
    app = create_app(
        Settings(
            API_READ_TOKEN=READ,
            API_WRITE_TOKEN=WRITE,
            API_WS_TICKET_SECRET="s" * 32,
            AI_KEY_ENCRYPTION_SECRET=SECRET,
        ),
        world.sessions,
    )
    fake = FakeTelegram()
    app.state.telegram_factory = fake.client

    def make(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://t",
            headers={"Authorization": f"Bearer {token}"},
        )

    async with make(READ) as r, make(WRITE) as w:
        yield {"r": r, "w": w, "fake": fake, "app": app}


async def test_live_strategy_settings_and_signal_listing(world: World, api: dict[str, Any]) -> None:
    r, w = api["r"], api["w"]
    listing = (await r.get("/api/live/strategies")).json()
    keys = {s["key"]: s for s in listing["strategies"]}
    assert {"pullback", "breakout", "mean_reversion", "candle_trend", "test_live"} <= set(keys)
    assert keys["test_live"]["enabled"] and not keys["pullback"]["enabled"]
    assert (
        keys["pullback_1h_short"]["markets"] == ["futures"]
        and keys["pullback_1h_short"]["market"] == "futures"
    )
    bad = await w.put("/api/live/strategies/pullback_1h_short", json={"enabled": True, "market": "spot"})
    assert bad.status_code == 422 and "futures" in bad.text
    fut = await w.put("/api/live/strategies/pullback_1h", json={"enabled": False, "market": "futures"})
    assert next(x for x in fut.json()["strategies"] if x["key"] == "pullback_1h")["market"] == "futures"
    assert keys["pullback"]["exit_plan_label"].startswith("stop -5%") and "atr" in listing["presets"]

    assert (await r.put("/api/live/strategies/pullback", json={"enabled": True})).status_code == 403
    assert (await w.put("/api/live/strategies/nope", json={"enabled": True})).status_code == 404
    assert (
        await w.put("/api/live/strategies/pullback", json={"enabled": True, "preset": "x"})
    ).status_code == 422
    res = await w.put("/api/live/strategies/mean_reversion", json={"enabled": True, "preset": "default"})
    mr = next(s for s in res.json()["strategies"] if s["key"] == "mean_reversion")
    assert mr["enabled"] and mr["exit_plan"]["stop_mode"] == "atr" and mr["paper_trading"]
    custom = {
        "enabled": True,
        "exit_plan": {"stop_pct": 0.04, "take_profits": [{"pct": 0.03, "fraction": 1}], "max_hold_hours": 24},
        "ai_second_opinion": True,
    }
    res = await w.put("/api/live/strategies/breakout", json=custom)
    assert res.status_code == 200, res.text
    bo = next(s for s in res.json()["strategies"] if s["key"] == "breakout")
    assert bo["exit_plan_label"].startswith("stop -4%, +3% tutup 100%") and bo["ai_second_opinion"]

    await world.engine.process(world.last)
    out = (await r.get("/api/signals", params={"status": "open"})).json()
    (sig,) = out["signals"]
    assert sig["symbol"] == "ETHUSDT" and sig["state"] == "ACTIVE" and len(sig["take_profits"]) == 2
    assert (sig["market"], sig["side"]) == ("spot", "long")
    assert out["stats"]["test_live"]["open"] == 1
    assert (await r.get("/api/signals", params={"status": "closed"})).json()["signals"] == []
    one = (await r.get(f"/api/signals/{sig['id']}")).json()
    assert one["events"][0]["to_state"] == "ACTIVE" and "t" in one["indicator_snapshot"]
    assert (await r.get("/api/signals/999999")).status_code == 404

    # recording a real trade that followed the signal links it to the signal and its strategy
    trade = {
        "symbol": "ETHUSDT",
        "signal_id": sig["id"],
        "entry_time": "2026-01-02T00:00:00Z",
        "entry_price": "100",
        "quantity": "1",
    }
    made = await w.post("/api/journal", json=trade)
    assert made.status_code == 201, made.text
    assert made.json()["signal_id"] == sig["id"] and made.json()["is_paper"] is False
    assert (await w.post("/api/journal", json=trade | {"signal_id": 999999})).status_code == 422


async def test_telegram_setup_never_returns_the_token(api: dict[str, Any]) -> None:
    r, w, fake = api["r"], api["w"], api["fake"]
    assert (await r.get("/api/alerts/settings")).json()[
        "telegram_configured"
    ] is True  # set up by the fixture
    assert (await w.delete("/api/alerts/telegram")).status_code == 204
    assert (await r.get("/api/alerts/settings")).json()["telegram_configured"] is False
    assert (
        await w.put("/api/alerts/telegram", json={"token": "not a token at all, sorry"})
    ).status_code == 422
    wrong = await w.put("/api/alerts/telegram", json={"token": "999:wrong-token-wrong-token-wrong"})
    assert wrong.status_code == 422 and "ditolak" in wrong.text
    assert (await r.put("/api/alerts/telegram", json={"token": TOKEN})).status_code == 403
    saved = await w.put("/api/alerts/telegram", json={"token": TOKEN, "enabled": False})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["telegram_configured"] and body["token_hint"] == TOKEN[-4:] and TOKEN not in json.dumps(body)

    assert (await w.post("/api/alerts/telegram/test")).status_code == 422  # no chat yet
    assert (await w.post("/api/alerts/telegram/detect-chat")).status_code == 404
    fake.updates = [{"update_id": 5, "message": {"chat": {"id": 777, "first_name": "Kang"}}}]
    found = (await w.post("/api/alerts/telegram/detect-chat")).json()
    assert found["chat_id"] == "777" and found["chat_name"] == "Kang"
    assert (await w.post("/api/alerts/telegram/test")).json() == {"ok": True}
    assert fake.sent[-1]["chat_id"] == "777" and "sudah terhubung" in fake.sent[-1]["text"]
    on = await w.put("/api/alerts/telegram", json={"enabled": True, "notify_exits": False})
    assert on.json()["enabled"] and on.json()["notify_exits"] is False and on.json()["chat_id"] == "777"
    assert (await w.delete("/api/alerts/telegram")).status_code == 204
    after = (await r.get("/api/alerts/settings")).json()
    assert after["telegram_configured"] is False and after["chat_id"] is None and not after["enabled"]


async def test_ai_second_opinion_is_linked_and_sent(world: World, api: dict[str, Any]) -> None:
    fake = FakeProvider()
    p = world.price
    fake.reply = {
        "action": "BUY",
        "confidence": 61,
        "entry": round(p, 4),
        "stop_loss": round(p * 0.96, 4),
        "take_profits": [{"price": round(p * 1.08, 4), "sell_percent": 100}],
        "max_hold_hours": 24,
        "summary": "Trend up, <b>pullback</b> done.",
        "reasons": ["1D above EMA50"],
        "risks": ["Thin volume"],
        "invalidation": "1H close below the stop",
    }

    def factory() -> AIClient:
        return AIClient(ProviderConfig(), httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))

    api["app"].state.ai_client_factory = factory
    await save_key(api["w"])
    world.engine.ai_client_factory = factory
    async with world.sessions() as s, s.begin():
        await s.execute(
            update(LiveStrategy)
            .where(LiveStrategy.strategy_key == "test_live")
            .values(ai_second_opinion=True)
        )
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    assert sig.ai_prediction_id is not None
    ai_text = world.telegram.texts()[-1]
    assert "Pendapat AI soal ETH: BUY" in ai_text and "61/100" in ai_text and "&lt;b&gt;pullback" in ai_text
    listed = (await api["r"].get("/api/signals")).json()["signals"][0]
    assert listed["ai"]["action"] == "BUY" and listed["ai"]["confidence"] == 61


class FiresShortAt(FiresAt):
    spec = dataclasses.replace(FiresAt.spec, key="test_short", name="Test short", side="short")


SHORT_PLAN = {
    "stop_pct": 0.01,
    "take_profits": [{"pct": 0.015, "fraction": 0.5}, {"pct": 0.03, "fraction": 0.5}],
    "trail_pct": None,
    "breakeven_after_tp1": True,
    "max_hold_hours": 48,
    "stop_mode": "pct",
}


async def _futures_short(world: World, monkeypatch: pytest.MonkeyPatch) -> FiresShortAt:
    short = FiresShortAt()
    short.target = world.last
    monkeypatch.setitem(STRATEGIES, "test_short", short)
    world.futures.marks["ETHUSDT"] = world.price
    async with world.sessions() as s, s.begin():
        rows = await ensure_live_rows(s)
        await s.execute(update(LiveStrategy).values(enabled=False))
        rows["test_short"].enabled = True
        rows["test_short"].market = "futures"
        rows["test_short"].exit_plan = SHORT_PLAN
    return short


async def test_futures_short_with_leverage_and_funding(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await _futures_short(world, monkeypatch)
    p = world.price
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 1 and summary["futures_error"] is None
    (sig,) = await world.signals()
    assert (sig.market, sig.side, sig.direction) == ("futures", "short", "SELL")
    assert float(sig.stop_loss) > p > float(sig.tp1) > float(sig.tp2)
    assert sig.sizing is not None and sig.sizing["leverage"] == 3  # ~820 USDT on 333 USDT of margin
    assert float(sig.sizing["liquidation_price"]) == pytest.approx(p * 0.9994 * (1 + 1 / 3 - 0.01), rel=1e-4)
    text = world.telegram.texts()[0]
    assert "🔴 <b>SHORT ETH</b>" in text and "Leverage 3x isolated" in text
    assert "Funding 0.0100% per settlement (long bayar)" in text and "Tutup 50%" in text
    async with world.sessions() as s:
        assert await s.get(FuturesSymbol, "ETHUSDT") is not None  # contracts were loaded on demand

    await world.add_bar(p, p * 1.002, p * 0.998, p)
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    entry = sig.position["entry_price"]
    assert sig.state == "TRIGGERED" and entry == pytest.approx(p * (1 - 0.0006))
    async with world.sessions() as s:
        journal = await s.get(TradingJournal, sig.paper_journal_id)
        assert journal is not None and (journal.market, journal.side, journal.leverage) == (
            "futures",
            "short",
            3,
        )
        assert float(journal.stop_loss) > float(journal.entry_price)

    for _ in range(3):  # the third bar opens on the hour: one funding settlement, received by the short
        await world.add_bar(p, p * 1.002, p * 0.998, p)
        await world.engine.process(world.last)
    (sig,) = await world.signals()
    qty = sig.position["initial_quantity"]
    assert sig.position["funding"] == pytest.approx(-qty * p * 0.0001)

    await world.add_bar(p, p * 1.001, entry * 0.984, entry * 0.986)  # through TP1 (below the entry)
    await world.engine.process(world.last)
    await world.add_bar(entry * 0.986, entry * 0.987, entry * 0.969, entry * 0.97)  # through TP2
    await world.engine.process(world.last)
    (sig,) = await world.signals()
    assert sig.state == "COMPLETED" and float(sig.result_r) > 1.5
    async with world.sessions() as s:
        journal = await s.get(TradingJournal, sig.paper_journal_id)
        assert journal is not None and float(journal.exit_price) == pytest.approx(entry * 0.9775, rel=1e-3)
        assert float(journal.funding) < 0 and float(journal.realized_pnl) > 0
    texts = world.telegram.texts()
    assert (
        all("Futures short" in t for t in texts[1:])
        and "masuk di" in texts[1]
        and "ditutup, hasil" in texts[-1]
    )


async def test_futures_unreachable_is_reported_not_fatal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _futures_short(world, monkeypatch)
    world.futures.refuse = 451
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 0 and "451" in (summary["futures_error"] or "")
    async with world.sessions() as s:
        state = await s.get(SignalEngineState, 1)
        assert state is not None and state.last_error is None  # the bar itself was processed
    world.futures.refuse = None
    async with world.sessions() as s, s.begin():  # a pair outside the futures universe gets no futures signal
        await s.execute(update(FuturesSymbol).values(in_universe=False))
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 0 and "universe" in (summary["futures_error"] or "").lower()


async def test_futures_signals_read_futures_candles_only(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = await _futures_short(world, monkeypatch)
    p = world.price
    short.target = await world.add_bar(p, p * 1.001, p * 0.999, p, spot=False)  # Spot is late, futures is not
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 1 and summary["futures_stale"] == []
    (sig,) = await world.signals()
    assert sig.market == "futures"


async def test_futures_signals_wait_when_futures_candles_are_late(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = await _futures_short(world, monkeypatch)
    p = world.price
    short.target = await world.add_bar(
        p, p * 1.001, p * 0.999, p, futures=False
    )  # fresh Spot is no substitute
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 0 and summary["futures_stale"] == ["ETHUSDT"]
    assert not await world.bars_ready_for_futures(world.last)


async def test_futures_switch_off_stops_futures_signals(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _futures_short(world, monkeypatch)
    world.engine.settings = Settings(AI_KEY_ENCRYPTION_SECRET=SECRET, FUTURES_ENABLED=False)
    summary = await world.engine.process(world.last)
    assert summary["new_signals"] == 0 and "FUTURES_ENABLED=false" in (summary["futures_error"] or "")


async def test_futures_calculator_and_short_journal(api: dict[str, Any], world: World) -> None:
    r, w = api["r"], api["w"]
    async with world.sessions() as s, s.begin():  # no contract rules stored: the calculator says so
        await s.execute(FuturesSymbol.__table__.delete())
    settings = {
        "trading_capital": "1000",
        "risk_per_trade_pct": "1",
        "max_open_positions": 3,
        "daily_loss_limit_pct": "3",
        "min_risk_reward": "1",
        "max_portfolio_exposure_pct": "100",
        "consecutive_loss_warning": 3,
        "fee_rate_pct": "0.1",
        "slippage_bps": "5",
        "max_leverage": 5,
    }
    saved = (await w.put("/api/settings/risk", json=settings)).json()
    assert saved["max_leverage"] == 5 and saved["futures_fee_rate_pct"] == "0.0500"
    kept = (await w.put("/api/settings/risk", json=settings | {"max_leverage": None})).json()
    assert kept["max_leverage"] == 5  # omitted futures fields keep their stored value

    calc = await r.post(
        "/api/risk/calculate",
        json={
            "symbol": "ETHUSDT",
            "entry_price": "100",
            "stop_loss": "101",
            "take_profits": ["98"],
            "market": "futures",
            "side": "short",
            "spread_bps": "2",
        },
    )
    body = calc.json()
    assert calc.status_code == 200, calc.text
    assert body["market"] == "futures" and body["side"] == "short" and body["futures"]["leverage"] == 3
    assert float(body["futures"]["liquidation_price"]) > 101
    assert any("contract rules" in x for x in body["warnings"])  # none stored in this test
    spot_short = await r.post(
        "/api/risk/calculate",
        json={"symbol": "ETHUSDT", "entry_price": "100", "stop_loss": "101", "side": "short"},
    )
    assert spot_short.status_code == 400

    trade = {
        "symbol": "ETHUSDT",
        "market": "futures",
        "side": "short",
        "leverage": 4,
        "entry_time": "2026-01-02T00:00:00Z",
        "entry_price": "100",
        "quantity": "2",
        "stop_loss": "102",
    }
    opened = await w.post("/api/journal", json=trade)
    assert opened.status_code == 201, opened.text
    assert opened.json()["margin"] == "50.00"
    status_body = (await r.get("/api/risk/status")).json()
    assert status_body["open_exposure"] == "50.00"  # the margin, not the 200 USDT position
    closed = await w.patch(
        f"/api/journal/{opened.json()['id']}",
        json={"exit_time": "2026-01-02T05:00:00Z", "exit_price": "95", "fees": "0.2", "funding": "-0.05"},
    )
    out = closed.json()
    assert out["realized_pnl"] == "9.85" and out["r_multiple"] == "2.46"
    bad = [
        trade | {"market": "spot", "leverage": None},  # a short needs futures
        trade | {"stop_loss": "98"},  # a short's stop goes above the entry
        trade
        | {"side": "long", "market": "spot", "stop_loss": "98", "leverage": 2},  # leverage is futures only
    ]
    for b in bad:
        assert (await w.post("/api/journal", json=b)).status_code == 422, b
