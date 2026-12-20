"""A stand-in for the Telegram Bot API, served through httpx.MockTransport."""

from __future__ import annotations

import json
from typing import Any

import httpx

from valtrixo.alerts.telegram import TelegramClient

TOKEN = "123456789:fake-token-for-tests-only"  # shaped like a bot token, deliberately not a real one


class FakeTelegram:
    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.sent: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.fail_send: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path  # /bot<token>/<method>
        token, method = path.removeprefix("/bot").rsplit("/", 1)
        if token != self.token:
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})
        body = json.loads(request.content or b"{}")
        if method == "getMe":
            return httpx.Response(
                200, json={"ok": True, "result": {"id": 1, "username": "valtrixo_test_bot"}}
            )
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": self.updates})
        if method == "sendMessage":
            if self.fail_send:
                return httpx.Response(400, json={"ok": False, "description": self.fail_send})
            self.sent.append(body)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.sent)}})
        return httpx.Response(404, json={"ok": False, "description": "Not Found"})

    def client(self) -> TelegramClient:
        return TelegramClient(httpx.AsyncClient(transport=httpx.MockTransport(self.handler)), "http://tg")

    def texts(self) -> list[str]:
        return [m["text"] for m in self.sent]
