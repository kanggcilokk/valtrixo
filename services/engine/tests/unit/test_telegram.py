from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.fake_telegram import TOKEN, FakeTelegram
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc


async def test_send_detect_and_errors_never_echo_the_token() -> None:
    fake = FakeTelegram()
    tg = fake.client()
    assert await tg.bot_name(TOKEN) == "valtrixo_test_bot"
    assert await tg.latest_chat(TOKEN) is None
    fake.updates = [
        {"update_id": 1, "message": {"chat": {"id": 111, "first_name": "Old"}}},
        {"update_id": 2, "message": {"chat": {"id": 222, "username": "kang"}}},
    ]
    assert await tg.latest_chat(TOKEN) == ("222", "kang")
    await tg.send(TOKEN, "222", "<b>BUY</b> " + "x" * 5000)
    msg = fake.sent[-1]
    assert msg["chat_id"] == "222" and msg["parse_mode"] == "HTML" and len(msg["text"]) == 4000

    with pytest.raises(TelegramError) as bad:
        await tg.bot_name("999:wrong-token-wrong-token-wrong")
    assert "ditolak" in str(bad.value) and "wrong-token" not in str(bad.value)

    fake.fail_send = "Bad Request: chat not found"
    with pytest.raises(TelegramError, match="send any message to your bot first"):
        await tg.send(TOKEN, "333", "hi")

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed for {request.url}")

    down = TelegramClient(httpx.AsyncClient(transport=httpx.MockTransport(boom)), "http://tg")
    with pytest.raises(TelegramError) as err:
        await down.send(TOKEN, "1", "hi")
    assert TOKEN not in str(err.value) and "ConnectError" in str(err.value)


async def test_a_message_telegram_cannot_read_is_sent_without_its_markup() -> None:
    sent: list[dict[str, Any]] = []

    def picky(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if "parse_mode" in body:
            why = "Bad Request: can't parse entities: Unsupported start tag"
            return httpx.Response(400, json={"ok": False, "description": why})
        return httpx.Response(200, json={"ok": True, "result": {}})

    tg = TelegramClient(httpx.AsyncClient(transport=httpx.MockTransport(picky)), "http://tg")
    await tg.send(TOKEN, "1", "<b>JUAL</b> A &amp; B")
    assert [m["text"] for m in sent] == ["<b>JUAL</b> A &amp; B", "JUAL A & B"]


def test_escape() -> None:
    assert esc("<b>A&B</b>") == "&lt;b&gt;A&amp;B&lt;/b&gt;"
