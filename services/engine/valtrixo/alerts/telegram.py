"""Telegram Bot API client for alerts. The bot token is part of every URL, so errors never echo URLs or
exception text that could contain it."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from valtrixo.alerts.layout import clip, esc, plain

__all__ = ["TelegramClient", "TelegramError", "esc"]
API = "https://api.telegram.org"


class TelegramError(RuntimeError):
    pass


@dataclass
class TelegramClient:
    client: httpx.AsyncClient | None = None
    base_url: str = API
    timeout_s: float = 15.0

    async def _call(
        self, token: str, method: str, payload: dict[str, Any] | None = None, file: Path | None = None
    ) -> Any:
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            url = f"{self.base_url}/bot{token}/{method}"
            if file is None:
                r = await client.post(url, json=payload or {})
            else:
                body = await asyncio.to_thread(file.read_bytes)  # at most 45 MB
                r = await client.post(
                    url,
                    data=payload or {},
                    files={"document": (file.name, body, "application/octet-stream")},
                    timeout=self.timeout_s,
                )
        except httpx.HTTPError as exc:
            raise TelegramError(f"Telegram tidak bisa dihubungi ({type(exc).__name__})") from None
        finally:
            if own:
                await client.aclose()
        try:
            body = r.json()
        except ValueError:
            raise TelegramError(f"Telegram membalas HTTP {r.status_code}") from None
        if r.status_code == 401:
            raise TelegramError("token bot ditolak; salin ulang dari @BotFather")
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
        """Send a message in Telegram's HTML; without its markup when Telegram cannot read that, because what
        it says matters more than how it looks."""
        rest = {"chat_id": chat_id, "disable_web_page_preview": True}
        try:
            await self._call(token, "sendMessage", rest | {"text": clip(text), "parse_mode": "HTML"})
        except TelegramError as exc:
            if "can't parse entities" not in str(exc):
                raise
            await self._call(token, "sendMessage", rest | {"text": clip(plain(text))})

    async def send_file(self, token: str, chat_id: str, path: Path, caption: str) -> int:
        """Send a file without a sound; returns the message's id."""
        got = await self._call(
            token,
            "sendDocument",
            {"chat_id": chat_id, "caption": caption[:1000], "disable_notification": "true"},
            path,
        )
        return int(got["message_id"])

    async def remove(self, token: str, chat_id: str, message_id: int) -> bool:
        """Delete one of the bot's own messages. Telegram allows that for two days; False when it refused."""
        try:
            await self._call(token, "deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        except TelegramError:
            return False
        return True
