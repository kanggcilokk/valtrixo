"""Every five minutes: is Valtrixo still working? Says so on Telegram when it is not, and again when it is.

    python -m valtrixo.ops.guard

Started by ``valtrixo-guard.timer``, apart from the worker, because a worker that has stopped cannot report
itself. A problem is told after two checks in a row, so a restart or an update says nothing, and it is over
after two good checks. What is wrong and what was told is kept in ``<data_dir>/guard.json``.

A server that is off cannot send anything either. For that, ``HEARTBEAT_URL`` is called after every check: a
service outside this server (healthchecks.io, for example) warns when the calls stop. The call is also left
out while a problem could not be told, so then the service warns too.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc
from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, now_ms
from valtrixo.db.models import AlertSettings, ScannerState, SignalEngineState
from valtrixo.db.session import create_engine, session_factory
from valtrixo.forecast.store import read_status
from valtrixo.ops import files
from valtrixo.portfolio.ledger import WIB

log = logging.getLogger("valtrixo.ops.guard")

CONFIRM = 2  # checks in a row before a problem is told, and before it counts as over
REMIND_MS = DAY_MS
WORKER_QUIET_S = 180.0  # it reports every ten seconds
BAR_LATE_MS = 60 * MINUTE_MS  # a 15m candle is normally handled within three minutes
BACKUP_LATE_MS = 48 * HOUR_MS
DISK_FREE = 1.5e9  # bytes; an update alone needs about one gigabyte
DB_TIMEOUT_S = 20.0
WEEKLY_QUIET_MS = 3 * HOUR_MS
PAUSE_MS = 45 * MINUTE_MS  # an update that takes longer than this has got stuck
API_URL, WEB_URL = "http://127.0.0.1:8000/api/health", "http://127.0.0.1:3000/"
# while one of these lasts no signal can come; the others can wait until you have time
MISSES_SIGNALS = ("database", "worker", "scanner", "signals", "signals_error")
ONCE = ("weekly", "backup_copy")  # told once, without a daily reminder


@dataclass(frozen=True, slots=True)
class Problem:
    text: str
    look: str = ""  # the command that shows more


@dataclass(slots=True)
class Facts:
    """What one check found."""

    database: str | None = None  # the error, when it could not be read
    heartbeat_ms: int | None = None
    desired: str = "running"
    observed: str = "running"
    scanner_error: str | None = None
    deciding: bool = False  # the decision engine is on, so every 15m candle is handled
    bar_closed_ms: int | None = None  # the newest candle the signals were worked out for
    signals_error: str | None = None
    mode_errors: list[str] = field(default_factory=list)
    api: bool = True
    web: bool = True
    disk_free: float | None = None
    backup: Mapping[str, Any] = field(default_factory=dict)
    guarding_since: int | None = None
    weekly_error: str | None = None


def clock(ms: int) -> str:
    return f"{datetime.fromtimestamp(ms / 1000, UTC).astimezone(WIB):%d/%m %H:%M} WIB"


def lasted(ms: int) -> str:
    minutes = max(1, round(ms / MINUTE_MS))
    if minutes < 60:
        return f"{minutes} menit"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} jam" + (f" {rest} menit" if rest else "")
    return f"{round(hours / 24)} hari"


def problems(f: Facts, now: int) -> dict[str, Problem]:
    """What is wrong, by code. Nothing that follows from another problem is listed next to it."""
    out: dict[str, Problem] = {}
    journal = "journalctl -u valtrixo-{} -n 50 --no-pager"
    if f.database is not None:
        out["database"] = Problem(
            "Database tidak bisa dibuka. Sinyal, PAPER, dan dashboard berhenti.",
            "systemctl status postgresql",
        )
    elif f.heartbeat_ms is None or now - f.heartbeat_ms > WORKER_QUIET_S * 1000:
        since = f" sejak {clock(f.heartbeat_ms)}" if f.heartbeat_ms is not None else ""
        out["worker"] = Problem(
            f"Worker mati{since}. Selama mati tidak ada sinyal, PAPER, dan forecast.",
            journal.format("worker"),
        )
    elif f.desired == "running":
        if f.observed == "error":
            out["scanner"] = Problem(
                f"Scanner tidak bisa jalan: {(f.scanner_error or 'tanpa keterangan')[:200]}",
                journal.format("worker"),
            )
        elif f.deciding and f.signals_error is not None:
            out["signals_error"] = Problem(
                f"Perhitungan sinyal gagal: {f.signals_error[:200]}", journal.format("worker")
            )
        elif f.deciding and f.bar_closed_ms is not None and now - f.bar_closed_ms > BAR_LATE_MS:
            out["signals"] = Problem(
                f"Sinyal terakhir dihitung untuk candle {clock(f.bar_closed_ms)}. "
                "Sejak itu tidak ada sinyal baru.",
                journal.format("worker"),
            )
        elif f.mode_errors:
            out["modes"] = Problem(
                f"Mode PAPER gagal dihitung: {'; '.join(f.mode_errors)[:200]}", journal.format("worker")
            )
    # what the dashboard's own trouble means for the signals, unless those have stopped as well
    still = "" if any(c in MISSES_SIGNALS for c in out) else " Sinyal di Telegram tetap jalan."
    if f.database is None and not f.api:
        out["api"] = Problem(f"API tidak menjawab, jadi dashboard kosong.{still}", journal.format("api"))
    if not f.web:
        out["web"] = Problem(f"Dashboard tidak bisa dibuka.{still}", journal.format("web"))
    if f.disk_free is not None and f.disk_free < DISK_FREE:
        out["disk"] = Problem(
            f"Disk VPS hampir penuh, sisa {f.disk_free / 1e9:.1f} GB. Kalau habis, semuanya berhenti.",
            "df -h /",
        )
    last = f.backup.get("at") or f.guarding_since
    if last is not None and now - int(last) > BACKUP_LATE_MS:
        out["backup"] = Problem(
            f"Backup harian terakhir {lasted(now - int(last))} yang lalu."
            if f.backup.get("at")
            else "Belum ada backup harian yang berhasil.",
            "bash /etc/cron.daily/valtrixo-backup",
        )
    elif f.backup.get("copy_error"):
        out["backup_copy"] = Problem(
            f"Salinan backup ke Telegram gagal: {str(f.backup['copy_error'])[:200]}",
            "bash /root/valtrixo/deploy/vps/backup-copy.sh send",
        )
    if f.weekly_error is not None:
        out["weekly"] = Problem(
            f"Hitungan mingguan gagal: {f.weekly_error[:200]}. Hasil minggu lalu tetap dipakai.",
            "journalctl -u valtrixo-train -u valtrixo-evaluate -n 50 --no-pager",
        )
    return out


def follow(known: Mapping[str, Any], found: Mapping[str, Problem], now: int) -> dict[str, Any]:
    """The remembered problems after this check: how long each lasts and how often it was seen or absent."""
    out: dict[str, Any] = {}
    for code, p in found.items():
        old = known.get(code) or {"since": now, "seen": 0, "told": None}
        out[code] = {**old, "seen": old["seen"] + 1, "good": 0, "text": p.text, "look": p.look}
    for code, old in known.items():
        if code in found:
            continue
        # one that was never told and is gone was a hiccup
        if old["told"] is not None:
            good = old.get("good", 0) + 1
            out[code] = old | {"good": good, "until": now if good == 1 else old["until"]}
    return out


def message(state: Mapping[str, Any], now: int) -> tuple[str | None, list[str], list[str]]:
    """The text to send, if any, with the problems it tells about and those it says are over."""
    current = {c: p for c, p in state.items() if not p["good"]}
    fresh = [c for c, p in current.items() if p["told"] is None and p["seen"] >= CONFIRM]
    again = [
        c for c, p in current.items() if p["told"] and c not in ONCE and now - int(p["told"]) >= REMIND_MS
    ]
    over = [c for c, p in state.items() if p["good"] >= CONFIRM]
    parts = []
    if fresh or again:
        # with something new to tell, the rest that still lasts is repeated: one message says it all
        listed = [c for c, p in current.items() if c in fresh or c in again or p["told"]]
        lines = [f"<b>Valtrixo {'bermasalah' if fresh else 'masih bermasalah'}</b>"]
        for c in listed:
            lines.append(f"• {esc(current[c]['text'])}")
            if current[c]["look"]:
                lines.append(f"Cek di VPS: <code>{esc(current[c]['look'])}</code>")
        lines.append("Kamu dikabari lagi begitu normal.")
        parts.append("\n".join(lines))
        fresh = listed
    if over:
        left = any(p["told"] for p in current.values()) or bool(fresh)
        lines = [f"<b>{'Sebagian sudah normal' if left else 'Valtrixo normal lagi'}</b>"]
        for c in over:
            p = state[c]
            lines.append(f"• Selesai setelah {lasted(int(p['until']) - int(p['since']))}: {esc(p['text'])}")
        if any(c in MISSES_SIGNALS for c in over):
            lines.append("Setup yang muncul selama itu mungkin terlewat.")
        parts.append("\n".join(lines))
    return ("\n\n".join(parts) or None), fresh, over


def first_text(outside: bool, copies: bool) -> str:
    return (
        "<b>Penjaga app aktif</b>\n"
        "Valtrixo dicek tiap 5 menit. Kamu dikabari kalau ada yang mati, dan kalau sudah normal lagi.\n"
        f"Kabar kalau VPS-nya sendiri mati: {'aktif' if outside else 'belum diaktifkan'}.\n"
        f"Salinan backup ke Telegram: {'aktif' if copies else 'belum diaktifkan'}."
    )


# --------------------------------------------------------------------------------------------- looking
class Guard:
    def __init__(
        self,
        settings: Settings,
        *,
        telegram: TelegramClient | None = None,
        web: httpx.AsyncClient | None = None,
        now: int | None = None,
    ) -> None:
        self.settings = settings
        self.telegram = telegram or TelegramClient()
        self.web = web
        self.now = now if now is not None else now_ms()
        self.state = files.read(settings.data_dir, files.GUARD)

    async def _read(self, session: AsyncSession, f: Facts) -> None:
        scanner = await session.get(ScannerState, 1)
        if scanner is not None:
            f.desired, f.observed, f.scanner_error = (
                scanner.desired_state,
                scanner.observed_state,
                scanner.last_error,
            )
            f.heartbeat_ms = int(scanner.heartbeat_at.timestamp() * 1000) if scanner.heartbeat_at else None
        engine = await session.get(SignalEngineState, 1)
        if engine is not None:
            f.signals_error = engine.last_error
            if engine.last_bar_open is not None:
                f.bar_closed_ms = int(engine.last_bar_open.timestamp() * 1000) + 15 * MINUTE_MS
            modes = (engine.details or {}).get("modes") or {}
            f.mode_errors = [f"{k}: {v['error']}" for k, v in modes.items() if v.get("error")]
        cfg = await session.get(AlertSettings, 1)
        if cfg is not None:  # kept, still encrypted, for when the database is what is down
            self.state["telegram"] = {
                "token": cfg.telegram_token_encrypted,
                "chat": cfg.telegram_chat_id,
                "enabled": cfg.enabled,
            }

    async def _answers(self, client: httpx.AsyncClient, url: str) -> bool:
        try:
            return (await client.get(url, timeout=10.0)).status_code < 500
        except httpx.HTTPError:
            return False

    async def look(self, client: httpx.AsyncClient) -> Facts:
        s = self.settings
        f = Facts(
            deciding=s.decision_engine_enabled,
            backup=files.read(s.data_dir, files.BACKUP),
            guarding_since=self.state.get("since"),
        )
        db = create_engine(s)
        try:
            async with asyncio.timeout(DB_TIMEOUT_S), session_factory(db)() as session:
                await self._read(session, f)
        except Exception as exc:  # whatever it is, the database cannot be used
            f.database = type(exc).__name__
            log.warning("guard.database_failed", extra=ctx(error=type(exc).__name__))
        finally:
            await db.dispose()
        f.api, f.web = await self._answers(client, API_URL), await self._answers(client, WEB_URL)
        try:
            f.disk_free = float(shutil.disk_usage(s.data_dir).free)
        except OSError:
            f.disk_free = None
        for name in ("training", "evaluation"):
            f.weekly_error = self._weekly(read_status(s.data_dir, name) or {}) or f.weekly_error
        return f

    def _weekly(self, status: Mapping[str, Any]) -> str | None:
        if status.get("state") == "failed":
            return str(status.get("error") or "tanpa keterangan")
        try:
            quiet = self.now - datetime.fromisoformat(str(status["updated_at"])).timestamp() * 1000
        except (KeyError, ValueError):
            return None
        # it reports every few seconds to minutes; killed for its memory use, it cannot say so
        return (
            "berhenti di tengah jalan"
            if status.get("state") == "running" and quiet > WEEKLY_QUIET_MS
            else None
        )

    # ------------------------------------------------------------------------------------------ telling
    async def tell(self, text: str) -> bool:
        to = self.state.get("telegram") or {}
        if not (to.get("enabled") and to.get("token") and to.get("chat")):
            return False
        try:
            token = KeyBox(self.settings.ai_key_encryption_secret).decrypt("telegram", to["token"])
            await self.telegram.send(token, to["chat"], text)
            return True
        except (TelegramError, KeyBoxError) as exc:
            log.warning("guard.telegram_failed", extra=ctx(error=str(exc)))
            return False

    async def beat(self, client: httpx.AsyncClient) -> None:
        """Tell the service outside this server that the check ran."""
        url = self.settings.heartbeat_url
        if not url:
            self.state.pop("outside", None)
            return
        error = None
        try:
            if not url.startswith("https://"):
                raise httpx.UnsupportedProtocol("https only")
            r = await client.get(url, timeout=10.0)
            if r.status_code >= 400:
                error = f"HTTP {r.status_code}"
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            error = type(exc).__name__
        before = self.state.get("outside") or {}
        self.state["outside"] = {"at": self.now if error is None else before.get("at"), "error": error}

    async def run(self) -> dict[str, Any]:
        client = self.web or httpx.AsyncClient()
        try:
            found = problems(await self.look(client), self.now)
            self.state["problems"] = state = follow(self.state.get("problems") or {}, found, self.now)
            if not self.state.get("since"):
                self.state["since"] = self.now
            if not self.state.get("greeted"):
                copies = bool(files.read(self.settings.data_dir, files.BACKUP).get("copies"))
                self.state["greeted"] = await self.tell(first_text(bool(self.settings.heartbeat_url), copies))
            text, about, over = message(state, self.now)
            if text is not None and await self.tell(text):
                for code in about:
                    state[code]["told"] = self.now
                for code in over:
                    del state[code]
            untold = [c for c, p in state.items() if p["told"] is None and p["seen"] >= CONFIRM]
            if untold:
                log.warning("guard.not_told", extra=ctx(problems=untold))
            else:
                await self.beat(client)
        finally:
            if self.web is None:
                await client.aclose()
        self.state["checked_at"] = self.now
        files.write(self.settings.data_dir, files.GUARD, self.state)
        return self.state


def paused(settings: Settings, now_s: float) -> bool:
    """The installer leaves this file while it replaces the app."""
    try:
        return now_s - (Path(settings.data_dir) / "guard.pause").stat().st_mtime < PAUSE_MS / 1000
    except OSError:
        return False


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if paused(settings, time.time()):
        return 0
    state = asyncio.run(Guard(settings).run())
    bad = [c for c, p in state["problems"].items() if not p["good"]]
    print("Semua normal." if not bad else f"Bermasalah: {', '.join(bad)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
