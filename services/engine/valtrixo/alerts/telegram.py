"""Telegram Bot API client for alerts. The bot token is part of every URL, so errors never echo URLs or
exception text that could contain it."""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

import httpx

API = "https://api.telegram.org"


class TelegramError(RuntimeError):
    pass


@dataclass
class TelegramClient:
    client: httpx.AsyncClient | None = None
    base_url: str = API
    timeout_s: float = 15.0

    async def _call(self, token: str, method: str, payload: dict[str, Any] | None = None) -> Any:
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            r = await client.post(f"{self.base_url}/bot{token}/{method}", json=payload or {})
        except httpx.HTTPError as exc:
            raise TelegramError(f"could not reach Telegram ({type(exc).__name__})") from None
        finally:
            if own:
                await client.aclose()
        try:
            body = r.json()
        except ValueError:
            raise TelegramError(f"Telegram answered HTTP {r.status_code}") from None
        if r.status_code == 401:
            raise TelegramError("the bot token was rejected; copy it again from @BotFather")
        if not body.get("ok"):
            desc = str(body.get("description", f"HTTP {r.status_code}"))[:200]
            if "chat not found" in desc.lower():
                desc += " (send any message to your bot first, then detect the chat again)"
            raise TelegramError(f"Telegram: {desc}")
        return body.get("result")

    async def bot_name(self, token: str) -> str:
        me = await self._call(token, "getMe")
        return str(me.get("username", "")) if isinstance(me, dict) else ""

    async def latest_chat(self, token: str) -> tuple[str, str] | None:
        """(chat id, display name) of the most recent private message sent to the bot."""
        updates = await self._call(token, "getUpdates", {"limit": 50, "allowed_updates": ["message"]})
        for upd in reversed(updates or []):
            chat = (upd.get("message") or {}).get("chat") or {}
            if chat.get("id") is not None:
                name = chat.get("username") or chat.get("first_name") or chat.get("title") or ""
                return str(chat["id"]), str(name)
        return None

    async def send(self, token: str, chat_id: str, text: str) -> None:
        await self._call(
            token,
            "sendMessage",
            {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
        )


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)
