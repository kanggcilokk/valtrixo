"""What happened to the daily backup, and its encrypted copy in your own Telegram chat.

    python -m valtrixo.ops.backup made --bytes N        # the daily backup was written
    python -m valtrixo.ops.backup copies on|off         # copies to Telegram are switched on or off
    python -m valtrixo.ops.backup ready                 # exit code 0 when Telegram can take a copy
    python -m valtrixo.ops.backup send --day D FILE...  # send the encrypted file, in parts when it is large
    python -m valtrixo.ops.backup failed "why"          # a copy could not be made

Called by ``deploy/vps/backup-copy.sh``, which encrypts: nothing here sees the key or the plain backup.
Yesterday's copy is removed from the chat once today's has arrived; the copy of every Sunday stays.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path
from typing import Any

from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts.layout import MONTHS
from valtrixo.alerts.telegram import TelegramClient, TelegramError
from valtrixo.core.config import Settings, get_settings
from valtrixo.core.timeframes import now_ms
from valtrixo.db.models import AlertSettings
from valtrixo.db.session import create_engine, session_factory
from valtrixo.ops import files

SUNDAY = 6
FORGET = {"copy_error": None}


async def chat_of(settings: Settings) -> tuple[str, str]:
    """(bot token, chat id) from the dashboard's Telegram settings."""
    db = create_engine(settings)
    try:
        async with session_factory(db)() as session:
            cfg = await session.get(AlertSettings, 1)
            if cfg is None or not cfg.telegram_token_encrypted or not cfg.telegram_chat_id:
                raise TelegramError("Telegram belum disambungkan di Pengaturan > Telegram")
            box = KeyBox(settings.ai_key_encryption_secret)
            return box.decrypt("telegram", cfg.telegram_token_encrypted), cfg.telegram_chat_id
    finally:
        await db.dispose()


def size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{max(1, round(n / 1e3))} KB"


async def send(
    settings: Settings, paths: list[Path], day: date, telegram: TelegramClient | None = None
) -> dict[str, Any]:
    """Send today's copy silently, then remove the one before it unless that was a Sunday's."""
    client = telegram or TelegramClient(timeout_s=180.0)
    token, chat = await chat_of(settings)
    total = sum(p.stat().st_size for p in paths)
    ids: list[int] = []
    try:
        for n, path in enumerate(paths, 1):
            part = f", bagian {n} dari {len(paths)}" if len(paths) > 1 else ""
            when = f"{day.day} {MONTHS[day.month - 1]} {day.year}"
            caption = f"🔒 Backup Valtrixo, {when}\n{size(total)}{part}. Terkunci, dibuka pakai kode backup."
            ids.append(await client.send_file(token, chat, path, caption))
    except TelegramError:
        for message in ids:  # half a backup is of no use
            await client.remove(token, chat, message)
        raise
    state = files.read(settings.data_dir, files.BACKUP)
    if not state.get("copy_keep"):
        for message in state.get("copy_messages") or []:
            await client.remove(token, chat, int(message))
    state |= {
        "copy_at": now_ms(),
        "copy_bytes": total,
        "copy_messages": ids,
        "copy_keep": day.weekday() == SUNDAY,
        **FORGET,
    }
    files.write(settings.data_dir, files.BACKUP, state)
    return state


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m valtrixo.ops.backup")
    todo = p.add_subparsers(dest="todo", required=True)
    todo.add_parser("made").add_argument("--bytes", type=int, required=True)
    todo.add_parser("copies").add_argument("switch", choices=("on", "off"))
    todo.add_parser("ready")
    todo.add_parser("failed").add_argument("why")
    sending = todo.add_parser("send")
    sending.add_argument("--day", type=date.fromisoformat, required=True)
    sending.add_argument("paths", nargs="+", type=Path)
    args = p.parse_args(argv)
    settings = get_settings()

    def note(**what: Any) -> None:
        files.write(settings.data_dir, files.BACKUP, files.read(settings.data_dir, files.BACKUP) | what)

    if args.todo == "made":
        note(at=now_ms(), bytes=args.bytes)
    elif args.todo == "copies":
        note(copies=args.switch == "on", **FORGET)
    elif args.todo == "failed":
        note(copy_error=args.why)
    else:
        try:
            if args.todo == "ready":
                asyncio.run(chat_of(settings))
            else:
                asyncio.run(send(settings, args.paths, args.day))
        except (TelegramError, KeyBoxError) as exc:
            if args.todo == "send":
                note(copy_error=str(exc))
            print(exc, file=sys.stderr)
            return 1
        except Exception as exc:  # whatever it is, the guard has to hear that there is no copy
            if args.todo == "ready":
                print(f"database tidak bisa dibaca ({type(exc).__name__})", file=sys.stderr)
                return 1
            note(copy_error=type(exc).__name__)
            raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
