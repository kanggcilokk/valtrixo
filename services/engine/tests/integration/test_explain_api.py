"""The AI as explainer over the API, with a fake provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.test_ai_api import KEY, READ, SECRET, WRITE, FakeProvider
from valtrixo.ai.providers import AIClient, ProviderConfig
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.db.models import AIExplanation, AssetDecision, ModeTrade
from valtrixo.decision import modes as mo

pytestmark = pytest.mark.integration
GOOD = {
    "short": "Saran HOLD karena harga masih di atas garis stop 150.",
    "why": ["Garis stop belum kena."],
    "watch": ["Harga turun lewat 150."],
}
BAD = GOOD | {"short": "Tahan saja, targetnya 210."}


@pytest.fixture
async def env(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[dict[str, Any]]:
    now = datetime.now(UTC)
    fake = FakeProvider()
    fake.reply = GOOD
    settings = Settings(
        API_READ_TOKEN=READ,
        API_WRITE_TOKEN=WRITE,
        API_WS_TICKET_SECRET="s" * 32,
        AI_KEY_ENCRYPTION_SECRET=SECRET,
        DECISION_ENGINE_ENABLED=True,
    )
    app = create_app(settings, sessions)
    app.state.ai_client_factory = lambda: AIClient(
        ProviderConfig(), httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    )
    async with sessions() as s, s.begin():
        s.add(
            AssetDecision(
                market="spot",
                symbol="SOLUSDT",
                kind="holding",
                ref_id=0,
                decision="HOLD",
                since=now,
                price=Decimal("170.5"),
                reasons=["Harga 170.5 di atas garis stop otomatis 150 (-12.0%)."],
                risks=[],
                details={"line": 150.0, "quantity": "77.7"},
                engine_version="1.0",
                data_as_of=now,
            )
        )
        t = ModeTrade(
            mode="spot_hours",
            version=mo.MODES_VERSION,
            market="spot",
            symbol="ETHUSDT",
            side="long",
            state="waiting",
            taken=True,
            signal_at=now - timedelta(hours=1),
            first_at=now,
            price=2800.0,
            atr=50.0,
            value=0.1,
            share=0.1,
            stop_distance=0.1,
            stop=2520.0,
            targets=[3080.0],
            hits=[],
            marks=[],
        )
        s.add(t)
        await s.flush()
        signal = t.id

    def make(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://t",
            headers={"Authorization": f"Bearer {token}"},
        )

    async with make(READ) as r, make(WRITE) as w:
        yield {"r": r, "w": w, "fake": fake, "sessions": sessions, "signal": signal}
    async with sessions() as s, s.begin():
        for table in (AIExplanation, AssetDecision, ModeTrade):
            await s.execute(delete(table))


async def ask(env: dict[str, Any], subject: str) -> httpx.Response:
    res: httpx.Response = await env["w"].post("/api/ai/explain", json={"subject": subject})
    return res


async def rows(env: dict[str, Any]) -> list[AIExplanation]:
    async with env["sessions"]() as s:
        return list((await s.execute(select(AIExplanation).order_by(AIExplanation.id))).scalars())


def sent(env: dict[str, Any], n: int = -1) -> str:
    body = json.loads(env["fake"].requests[n].content)
    return str(body["messages"][0]["content"])


HELD = "held:spot:SOLUSDT:0"


async def test_advice_is_explained_once_and_then_read_back(env: dict[str, Any]) -> None:
    assert (await ask(env, HELD)).status_code == 422  # no key yet
    await env["w"].put("/api/ai/keys/anthropic", json={"api_key": KEY, "model": "claude-sonnet-5-5"})
    first = await ask(env, HELD)
    assert first.status_code == 200, first.text
    got = first.json()
    assert got["short"] == GOOD["short"] and got["watch"] == GOOD["watch"] and not got["cached"]
    assert "garis stop otomatis 150" in sent(env)
    assert "77.7" not in sent(env)  # how much of it is held is nobody's business
    n = len(env["fake"].requests)
    again = (await ask(env, HELD)).json()
    assert again["cached"] and again["short"] == GOOD["short"] and len(env["fake"].requests) == n
    used = (await env["r"].get("/api/ai/settings")).json()["used_today"]
    assert used == 1

    # the advice changed: what was said before no longer counts
    async with env["sessions"]() as s, s.begin():
        d = (await s.execute(select(AssetDecision))).scalar_one()
        d.reasons = ["Harga 151 hampir di garis stop otomatis 150 (-0.7%)."]
    assert not (await ask(env, HELD)).json()["cached"]


async def test_an_invented_number_is_never_shown(env: dict[str, Any]) -> None:
    await env["w"].put("/api/ai/keys/anthropic", json={"api_key": KEY, "model": "claude-sonnet-5-5"})
    env["fake"].reply = BAD
    res = await ask(env, HELD)
    assert res.status_code == 502 and "210" not in res.text and "tidak ditampilkan" in res.text
    assert len(env["fake"].requests) == 2 and "210" in sent(env)  # told why, and tried once more
    found = await rows(env)
    assert [x.status for x in found] == ["rejected", "rejected"] and found[0].answer is None
    assert found[0].error is not None and "210" in found[0].error

    env["fake"].status = 529
    assert (await ask(env, HELD)).status_code == 502
    assert (await rows(env))[-1].status == "error"
    settings = {"active_provider": "anthropic", "language": "id", "daily_request_limit": 3}
    assert (await env["w"].put("/api/ai/settings", json=settings)).status_code == 200
    env["fake"].status, env["fake"].reply = 200, GOOD
    assert (await ask(env, HELD)).status_code == 429  # refused answers cost money too


async def test_a_signal_and_the_whole_situation(env: dict[str, Any]) -> None:
    await env["w"].put("/api/ai/keys/anthropic", json={"api_key": KEY, "model": "claude-sonnet-5-5"})
    env["fake"].reply = {"short": "Mesin menunggu harga entry.", "why": ["Ini PAPER."], "watch": []}
    assert (await ask(env, f"signal:{env['signal']}")).status_code == 200
    assert "BUY ETH" in sent(env) and "TP1 3,080, +10.0% dari entry" in sent(env)
    assert (await ask(env, "today")).status_code == 200
    assert "Yang dipegang: SOL (Spot), saran HOLD" in sent(env)

    assert (await ask(env, "signal:999999")).status_code == 404
    assert (await ask(env, "held:futures:SOLUSDT:0")).status_code == 404
    assert (await ask(env, "held:spot:SOL'--:0")).status_code == 422
    denied = await env["r"].post("/api/ai/explain", json={"subject": "today"})
    assert denied.status_code == 403  # only who may write may spend
