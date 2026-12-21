"""AI analyst endpoints against PostgreSQL with stored candles and a fake provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D
from tests.synthetic import trending_15m
from valtrixo.ai.providers import AIClient, ProviderConfig
from valtrixo.ai.service import score_pending
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.models import Candle, CandleSource, SymbolInfo
from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import AIPrediction, AIProviderKey
from valtrixo.signals.bars import Bars, aggregate

pytestmark = pytest.mark.integration
READ, WRITE = "r" * 32, "w" * 32
SECRET = "k" * 40
KEY = "sk-ant-test-0123456789abcdefQRST"
ETH = SymbolInfo("ETHUSDT", "ETH", "USDT", "TRADING", True, D("0.01"), D("0.0001"), D("0.0001"), D(5), 8, 8)
SOL = SymbolInfo("SOLUSDT", "SOL", "USDT", "TRADING", True, D("0.01"), D("0.01"), D("0.01"), D(5), 8, 8)


def to_candles(symbol: str, b: Bars) -> list[Candle]:
    return [
        Candle(
            symbol,
            b.timeframe,
            int(b.open_time[i]),
            int(b.open_time[i]) + b.timeframe.milliseconds - 1,
            D(round(b.open[i], 6)),
            D(round(b.high[i], 6)),
            D(round(b.low[i], 6)),
            D(round(b.close[i], 6)),
            D(round(b.volume[i], 4)),
            D(0),
            1,
            D(0),
            D(0),
            True,
            CandleSource.REST,
        )
        for i in range(len(b))
    ]


class FakeProvider:
    def __init__(self) -> None:
        self.reply: dict[str, Any] | None = None
        self.status = 200
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5"}]})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "overloaded"}})
        return httpx.Response(
            200,
            json={
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5000, "output_tokens": 300},
                "content": [{"type": "text", "text": json.dumps(self.reply)}],
            },
        )


@pytest.fixture
async def env(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[dict[str, Any]]:
    now = datetime.now(UTC)
    last_open = Timeframe.M15.last_closed_open_time(int(now.timestamp() * 1000))
    n = 7000
    m15 = trending_15m(n, start=last_open - (n - 1) * Timeframe.M15.milliseconds, seed=5)
    async with sessions() as s, s.begin():
        ids = await repo.upsert_assets(s, [ETH, SOL])
        for tf in (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1):
            bars = m15 if tf is Timeframe.M15 else aggregate(m15, tf)
            await repo.upsert_closed_candles(s, to_candles("ETHUSDT", bars), ids)
        await trepo.update_risk_settings(
            s, {"trading_capital": Decimal(10_000), "min_risk_reward": Decimal("1.5")}
        )
    fake = FakeProvider()
    price = float(m15.close[-1])
    fake.reply = {
        "action": "BUY",
        "confidence": 58,
        "entry": round(price, 4),
        "stop_loss": round(price * 0.96, 4),
        "take_profits": [
            {"price": round(price * 1.08, 4), "sell_percent": 60},
            {"price": round(price * 1.14, 4), "sell_percent": 40},
        ],
        "max_hold_hours": 36,
        "summary": "Tren naik, pullback selesai.",
        "reasons": ["1D di atas EMA50"],
        "risks": ["Volume turun"],
        "invalidation": "Close 1H di bawah stop",
    }
    app = create_app(
        Settings(
            API_READ_TOKEN=READ,
            API_WRITE_TOKEN=WRITE,
            API_WS_TICKET_SECRET="s" * 32,
            AI_KEY_ENCRYPTION_SECRET=SECRET,
        ),
        sessions,
    )
    app.state.ai_client_factory = lambda: AIClient(
        ProviderConfig(), httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    )

    def make(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://t",
            headers={"Authorization": f"Bearer {token}"},
        )

    async with make(READ) as r, make(WRITE) as w:
        yield {"r": r, "w": w, "fake": fake, "m15": m15, "price": price, "sessions": sessions}
    async with sessions() as s, s.begin():
        await s.execute(text("DELETE FROM ai_predictions"))
        await s.execute(text("DELETE FROM ai_outlooks"))


async def save_key(w: httpx.AsyncClient) -> dict[str, Any]:
    res = await w.put("/api/ai/keys/anthropic", json={"api_key": KEY, "model": "claude-sonnet-5-5"})
    assert res.status_code == 200, res.text
    return res.json()


async def test_keys_are_write_only(env: dict[str, Any]) -> None:
    r, w = env["r"], env["w"]
    before = (await r.get("/api/ai/settings")).json()
    assert before["encryption_ready"] and before["active_provider"] is None
    assert (await r.put("/api/ai/keys/anthropic", json={"api_key": KEY, "model": "m1"})).status_code == 403
    after = await save_key(w)
    assert after["active_provider"] == "anthropic"
    anth = next(p for p in after["providers"] if p["provider"] == "anthropic")
    assert anth["configured"] and anth["key_hint"] == "QRST" and anth["model"] == "claude-sonnet-5-5"
    assert KEY not in json.dumps(after) and KEY not in (await r.get("/api/ai/settings")).text
    async with env["sessions"]() as s:
        row = await s.get(AIProviderKey, "anthropic")
        assert row is not None and KEY not in row.encrypted_key
    models = await w.post("/api/ai/keys/anthropic/models")
    assert models.json()["models"] == ["claude-sonnet-5-5"]
    assert env["fake"].requests[-1].headers["x-api-key"] == KEY
    # change only the model, keep the key
    assert (await w.put("/api/ai/keys/anthropic", json={"model": "claude-opus-5-5"})).status_code == 200
    bad = await w.put("/api/ai/keys/openai", json={"api_key": "has space in it 0123456789", "model": "gpt-x"})
    assert bad.status_code == 422
    assert (await w.put("/api/ai/settings", json={"active_provider": "openai"})).status_code == 422
    assert (await w.delete("/api/ai/keys/anthropic")).status_code == 204
    assert (await r.get("/api/ai/settings")).json()["active_provider"] is None


async def test_analyze_accepts_checked_buy(env: dict[str, Any]) -> None:
    r, w, fake = env["r"], env["w"], env["fake"]
    assert (await w.post("/api/ai/analyze", json={"symbol": "ETHUSDT"})).status_code == 422  # no key yet
    await save_key(w)
    res = await w.post("/api/ai/analyze", json={"symbol": "ETHUSDT"})
    assert res.status_code == 200, res.text
    p = res.json()
    assert p["status"] == "accepted" and p["action"] == "BUY" and p["outcome"] == "open"
    assert p["sizing"]["stop_pct"] == pytest.approx(4.0, abs=0.01) and p["input_tokens"] == 5000
    sent = json.loads(fake.requests[-1].content)
    data = json.loads(sent["messages"][0]["content"].split("\n", 1)[1])
    assert data["symbol"] == "ETHUSDT" and len(data["recent_closed_candles"]["15m"]) == 96
    assert "Bahasa Indonesia" in sent["system"]
    listing = (await r.get("/api/ai/predictions")).json()
    assert listing["predictions"][0]["id"] == p["id"]
    stats = listing["stats"]["anthropic/claude-sonnet-5-5"]
    assert stats["requests"] == 1 and stats["buy_accepted"] == 1 and stats["open"] == 1


async def test_rejections_errors_limits_and_stale_data(env: dict[str, Any]) -> None:
    r, w, fake = env["r"], env["w"], env["fake"]
    await save_key(w)
    fake.reply = fake.reply | {"entry": round(env["price"] * 1.05, 4)}  # chasing 5% above the price
    rejected = (await w.post("/api/ai/analyze", json={"symbol": "ETHUSDT"})).json()
    assert rejected["status"] == "rejected" and "di atas harga sekarang" in rejected["check_reasons"][0]
    assert rejected["outcome"] is None

    fake.status = 529
    failed = await w.post("/api/ai/analyze", json={"symbol": "ETHUSDT"})
    assert failed.status_code == 502 and "anthropic" in failed.json()["error"]["message"]
    logged = (await r.get("/api/ai/predictions")).json()["predictions"][0]
    assert logged["status"] == "error" and logged["error"]
    fake.status = 200

    stale = await w.post("/api/ai/analyze", json={"symbol": "SOLUSDT"})
    assert stale.status_code == 409 and "belum cukup baru" in stale.json()["error"]["message"]

    assert (
        await w.put("/api/ai/settings", json={"active_provider": "anthropic", "daily_request_limit": 2})
    ).status_code == 200
    limited = await w.post("/api/ai/analyze", json={"symbol": "ETHUSDT"})
    assert limited.status_code == 429 and "Jatah AI" in limited.json()["error"]["message"]


async def test_forward_scoring(env: dict[str, Any]) -> None:
    m15: Bars = env["m15"]
    i = len(m15) - 400  # 100 hours ago
    created = ms_to_datetime(int(m15.open_time[i]) - 60_000)
    entry = float(m15.open[i])
    async with env["sessions"]() as s, s.begin():
        for stop, tp, hold in (
            (entry * 0.5, entry * 1.0001, 48),
            (entry * 0.999999, entry * 3, 48),
            (entry * 0.5, entry * 3, 2),
        ):
            s.add(
                AIPrediction(
                    provider="anthropic",
                    model="m",
                    symbol="ETHUSDT",
                    status="accepted",
                    action="BUY",
                    entry=Decimal(str(entry)),
                    stop_loss=Decimal(str(stop)),
                    take_profits=[{"price": tp, "sell_percent": 100}],
                    max_hold_hours=Decimal(hold),
                    outcome="open",
                    created_at=created,
                )
            )
        s.add(
            AIPrediction(
                provider="anthropic",
                model="m",
                symbol="ETHUSDT",
                status="wait",
                action="WAIT",
                outcome="open",
                created_at=created,
            )
        )
    async with env["sessions"]() as s, s.begin():
        resolved = await score_pending(s, datetime.now(UTC), 0.0015)
    assert resolved == 4
    async with env["sessions"]() as s:
        rows = (await s.execute(select(AIPrediction).order_by(AIPrediction.id))).scalars().all()
        assert [x.outcome for x in rows] == ["tp1", "stop", "expired", "wait_reviewed"]
        assert rows[0].outcome_return_pct is not None and rows[3].mfe_pct is not None
        assert rows[2].outcome_at == created + timedelta(minutes=1) + timedelta(hours=2)


OUTLOOK = {
    "direction": "bullish",
    "confidence": 62,
    "summary": "Higher low di 1h, harga di atas EMA20.",
    "reasons": ["Close 1h di atas EMA20 dan EMA50"],
    "risks": ["Volume menurun"],
    "support_levels": [],
    "resistance_levels": [],
    "invalidation_price": 0,
    "invalidation": "Close 1h di bawah swing low terakhir",
}


async def test_outlook_from_the_live_chart(env: dict[str, Any]) -> None:
    r, w, fake = env["r"], env["w"], env["fake"]
    price = env["price"]
    await save_key(w)
    fake.reply = OUTLOOK | {
        "support_levels": [round(price * 0.98, 4), round(price * 1.02, 4)],  # the second is on the wrong side
        "resistance_levels": [round(price * 1.03, 4)],
        "invalidation_price": round(price * 0.97, 4),
    }
    res = await w.post("/api/ai/outlook", json={"symbol": "ETHUSDT", "timeframe": "1h"})
    assert res.status_code == 200, res.text
    o = res.json()
    assert o["direction"] == "bullish" and o["confidence"] == 62 and o["outcome"] == "open"
    assert o["timeframe"] == "1h" and o["horizon_hours"] == 24 and o["band_pct"] > 0
    assert o["support_levels"] == [round(price * 0.98, 4)] and o["resistance_levels"] == [
        round(price * 1.03, 4)
    ]
    assert float(o["invalidation_price"]) == pytest.approx(price * 0.97, rel=1e-6)
    sent = json.loads(fake.requests[-1].content)
    assert sent["output_config"]["format"]["schema"]["properties"]["direction"]["enum"] == [
        "bullish",
        "bearish",
        "sideways",
    ]
    data = json.loads(sent["messages"][0]["content"].split("\n", 1)[1])
    assert data["chart_timeframe"] == "1h" and len(data["chart"]["recent_closed_candles"]) == 120
    assert set(data["other_timeframes"]) == {"15m", "4h", "1d"} and "next 24 candles of 1h" in sent["system"]

    listing = (await r.get("/api/ai/outlooks", params={"symbol": "ETHUSDT"})).json()
    assert listing["outlooks"][0]["id"] == o["id"]
    assert listing["stats"]["anthropic/claude-sonnet-5-5"]["open"] == 1
    # outlooks share the daily AI limit with trade analyses
    assert (await r.get("/api/ai/settings")).json()["used_today"] == 1
    bad_tf = await w.post("/api/ai/outlook", json={"symbol": "ETHUSDT", "timeframe": "1m"})
    assert bad_tf.status_code == 422
    stale = await w.post("/api/ai/outlook", json={"symbol": "SOLUSDT", "timeframe": "1h"})
    assert stale.status_code == 409


async def test_outlooks_are_settled_after_their_horizon(env: dict[str, Any]) -> None:
    from valtrixo.ai.service import outlook_stats, score_outlooks
    from valtrixo.db.models import AIOutlook

    m15: Bars = env["m15"]
    i = len(m15) - 200  # 50 hours ago; a 1h outlook covers 24 hours
    created = ms_to_datetime(int(m15.open_time[i]))
    price = float(m15.open[i])
    end = int(m15.open_time[i]) + 24 * 3_600_000
    after = float(m15.close[(m15.close_time < end).nonzero()[0][-1]])
    move = (after / price - 1) * 100
    actual = "up" if move >= 0.5 else "down" if move <= -0.5 else "flat"
    async with env["sessions"]() as s, s.begin():
        for direction in ("bullish", "bearish", "sideways"):
            s.add(
                AIOutlook(
                    provider="anthropic",
                    model="m",
                    symbol="ETHUSDT",
                    timeframe="1h",
                    horizon_hours=Decimal(24),
                    price_at_request=Decimal(str(price)),
                    band_pct=Decimal("0.5"),
                    status="ok",
                    direction=direction,
                    confidence=50,
                    outcome="open",
                    created_at=created,
                )
            )
        s.add(  # still running: created an hour ago
            AIOutlook(
                provider="anthropic",
                model="m",
                symbol="ETHUSDT",
                timeframe="1h",
                horizon_hours=Decimal(24),
                price_at_request=Decimal(str(price)),
                band_pct=Decimal("0.5"),
                status="ok",
                direction="bullish",
                confidence=50,
                outcome="open",
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )
    async with env["sessions"]() as s, s.begin():
        assert await score_outlooks(s, datetime.now(UTC)) == 3
    async with env["sessions"]() as s:
        rows = (await s.execute(select(AIOutlook).order_by(AIOutlook.id))).scalars().all()
        settled = {o.direction: o for o in rows if o.outcome != "open"}
        assert {o.outcome for o in settled.values()} == {actual}
        assert sum(bool(o.correct) for o in settled.values()) == 1
        assert float(settled["bullish"].outcome_return_pct or 0) == pytest.approx(move, abs=0.01)
        assert float(settled["bullish"].max_up_pct or 0) >= float(settled["bullish"].outcome_return_pct or 0)
        stats = (await outlook_stats(s))["anthropic/m"]
        assert stats["settled"] == 3 and stats["open"] == 1 and stats["hit_rate_pct"] == pytest.approx(33.3)
        assert stats["naive_hit_rate_pct"] == 100.0
