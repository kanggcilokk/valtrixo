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
