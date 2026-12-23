"""A stand-in for the Telegram Bot API, served through httpx.MockTransport."""

from __future__ import annotations

import email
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
        self.files: list[tuple[str, bytes, str]] = []  # name, content, caption
        self.removed: list[int] = []
        self._ids = 1000

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path  # /bot<token>/<method>
        token, method = path.removeprefix("/bot").rsplit("/", 1)
        if token != self.token:
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})
        if method == "sendDocument":
            return self._document(request)
        body = json.loads(request.content or b"{}")
        if method == "deleteMessage":
            self.removed.append(body["message_id"])
            return httpx.Response(200, json={"ok": True, "result": True})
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

    def _document(self, request: httpx.Request) -> httpx.Response:
        if self.fail_send:
            return httpx.Response(400, json={"ok": False, "description": self.fail_send})
        head = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
        fields: dict[str, tuple[str | None, bytes]] = {}
        for part in email.message_from_bytes(head + request.content).get_payload():
            name = part.get_param("name", header="content-disposition")
            fields[name] = (part.get_filename(), part.get_payload(decode=True))
        assert fields["disable_notification"][1] == b"true"
        name, content = fields["document"]
        self.files.append((str(name), content, fields["caption"][1].decode()))
        self._ids += 1
        return httpx.Response(200, json={"ok": True, "result": {"message_id": self._ids}})

    def client(self) -> TelegramClient:
        return TelegramClient(httpx.AsyncClient(transport=httpx.MockTransport(self.handler)), "http://tg")

    def texts(self) -> list[str]:
        return [m["text"] for m in self.sent]
