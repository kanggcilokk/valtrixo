"""The guard and the backup copies with a database, a stand-in for Telegram, and the files between them."""

from __future__ import annotations

import os
import time
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.conftest import TEST_DATABASE_URL
from tests.integration.test_ai_api import READ, SECRET
from valtrixo.ai.crypto import KeyBox
from valtrixo.alerts.telegram import TelegramError
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, ms_to_datetime, now_ms
from valtrixo.db.models import AlertSettings, ScannerState, SignalEngineState
from valtrixo.ops import backup, files, guard

pytestmark = pytest.mark.integration
OUTSIDE = "https://hc.test/abc"


class Server:
    """This server as the guard sees it: the database, the two web servers and the service outside."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], data_dir: Path) -> None:
        self.sessions, self.data_dir = sessions, data_dir
        self.telegram = FakeTelegram()
        self.now = now_ms()
        self.beats = 0
        self.dead: set[str] = set()
        self.database = TEST_DATABASE_URL

    def settings(self, **kw: Any) -> Settings:
        base = {
            "DATABASE_URL": self.database,
            "VALTRIXO_DATA_DIR": str(self.data_dir),
            "AI_KEY_ENCRYPTION_SECRET": SECRET,
            "DECISION_ENGINE_ENABLED": True,
            "HEARTBEAT_URL": OUTSIDE,
        }
        return Settings(**(base | kw))

    def answer(self, request: httpx.Request) -> httpx.Response:
        where = str(request.url)
        if where in self.dead:
            raise httpx.ConnectError("refused")
        if where == OUTSIDE:
            self.beats += 1
        return httpx.Response(401 if where == guard.WEB_URL else 200)

    async def alive(self) -> None:
        async with self.sessions() as s, s.begin():
            await s.execute(
                update(ScannerState).values(
                    observed_state="running", heartbeat_at=ms_to_datetime(self.now - 4000)
                )
            )
            await s.execute(
                update(SignalEngineState).values(last_bar_open=ms_to_datetime(self.now - 20 * MINUTE_MS))
            )

    async def check(self, *, alive: bool = True, **kw: Any) -> dict[str, Any]:
        self.now += 5 * MINUTE_MS
        if alive:
            await self.alive()
        web = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        return await guard.Guard(
            self.settings(**kw), telegram=self.telegram.client(), web=web, now=self.now
        ).run()


@pytest.fixture
async def server(sessions: async_sessionmaker[AsyncSession], tmp_path: Path) -> Server:
    async with sessions() as s, s.begin():
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.telegram_token_encrypted = KeyBox(SECRET).encrypt("telegram", TOKEN)
        cfg.telegram_chat_id, cfg.enabled = "42", True
    files.write(tmp_path, files.BACKUP, {"at": now_ms() + 5 * DAY_MS, "copies": False})
    return Server(sessions, tmp_path)


async def test_the_first_check_says_that_it_works(server: Server) -> None:
    state = await server.check()
    (hello,) = server.telegram.texts()
    assert "Penjaga app aktif" in hello and "VPS-nya sendiri mati: aktif" in hello
    assert "Salinan backup ke Telegram: belum diaktifkan" in hello
    assert state["problems"] == {} and server.beats == 1
    await server.check()
    assert len(server.telegram.texts()) == 1 and server.beats == 2


async def test_a_stopped_worker_is_told_and_so_is_its_return(server: Server) -> None:
    await server.check()
    await server.check(alive=False)
    await server.check(alive=False)
    told = server.telegram.texts()[-1]
    assert "Worker mati sejak" in told and "journalctl -u valtrixo-worker" in told
    await server.check()
    await server.check()
    assert "Valtrixo normal lagi" in server.telegram.texts()[-1] and len(server.telegram.texts()) == 3


async def test_a_dead_database_is_told_with_the_remembered_token(server: Server) -> None:
    await server.check()
    server.database = "postgresql+asyncpg://nobody:x@127.0.0.1:1/none"
    await server.check()
    state = await server.check()
    assert "Database tidak bisa dibuka" in server.telegram.texts()[-1]
    stored = (server.data_dir / files.GUARD).read_text()
    assert TOKEN not in stored and state["telegram"]["token"].startswith("v1:")
    assert (server.data_dir / files.GUARD).stat().st_mode & 0o077 == 0


async def test_what_cannot_be_told_stops_the_calls_outside(server: Server) -> None:
    await server.check()
    server.telegram.fail_send = "Bad Gateway"
    server.dead.add(guard.API_URL)
    await server.check()
    beats = server.beats
    await server.check()
    await server.check()
    assert server.beats == beats  # so the service outside warns instead
    server.telegram.fail_send = None
    await server.check()
    assert "API tidak menjawab" in server.telegram.texts()[-1] and server.beats == beats + 1


async def test_a_wrong_address_outside_is_only_noted(server: Server) -> None:
    server.dead.add(OUTSIDE)
    assert (await server.check())["outside"] == {"at": None, "error": "ConnectError"}
    assert (await server.check(HEARTBEAT_URL="hc.test/abc"))["outside"]["error"] == "UnsupportedProtocol"
    assert "outside" not in await server.check(HEARTBEAT_URL="")


async def test_modes_that_fail_and_a_weekly_run_that_was_killed(server: Server) -> None:
    async with server.sessions() as s, s.begin():
        await s.execute(
            update(SignalEngineState).values(details={"modes": {"spot_hours": {"error": "KeyError: x"}}})
        )
    status = server.data_dir / "forecast" / "evaluation.json"
    status.parent.mkdir()
    status.write_text('{"state": "running", "updated_at": "2026-01-01T00:00:00+00:00"}')
    state = await server.check()
    assert set(state["problems"]) == {"modes", "weekly"}
    assert "berhenti di tengah jalan" in state["problems"]["weekly"]["text"]


def test_it_waits_during_an_update_but_not_for_ever(server: Server) -> None:
    settings, flag = server.settings(), server.data_dir / "guard.pause"
    assert not guard.paused(settings, time.time())
    flag.touch()
    assert guard.paused(settings, time.time())
    os.utime(flag, (time.time() - 3600, time.time() - 3600))
    assert not guard.paused(settings, time.time())


async def test_copies_replace_each_other_except_on_sundays(server: Server, tmp_path: Path) -> None:
    one, two = tmp_path / "valtrixo-x.dump.gpg.part00", tmp_path / "valtrixo-x.dump.gpg.part01"
    one.write_bytes(b"locked\x00\xff" * 100)
    two.write_bytes(b"rest")
    tg = server.telegram.client
    sunday = date(2026, 12, 27)
    s = server.settings()
    first = await backup.send(s, [one, two], date(2026, 12, 26), tg())
    assert [f[0] for f in server.telegram.files] == [one.name, two.name]
    assert (
        server.telegram.files[0][1] == one.read_bytes() and "bagian 1 dari 2" in server.telegram.files[0][2]
    )
    assert "26 Des 2026" in server.telegram.files[0][2] and server.telegram.removed == []
    assert first["copies"] is False and first["at"]  # what else is known is kept

    await backup.send(s, [one], sunday, tg())
    assert server.telegram.removed == [1001, 1002]
    await backup.send(s, [one], date(2026, 12, 28), tg())
    assert server.telegram.removed == [1001, 1002]  # Sunday's stays
    await backup.send(s, [one], date(2026, 12, 29), tg())
    assert server.telegram.removed == [1001, 1002, 1004]

    server.telegram.fail_send = "Request Entity Too Large"
    with pytest.raises(TelegramError):
        await backup.send(s, [one], date(2026, 12, 30), tg())
    assert files.read(tmp_path, files.BACKUP)["copy_messages"] == [1005]  # yesterday's is still there


async def test_a_copy_needs_telegram(server: Server) -> None:
    async with server.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(telegram_chat_id=None))
    with pytest.raises(TelegramError, match="belum disambungkan"):
        await backup.chat_of(server.settings())


def test_the_command_line_notes_what_happened(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup, "get_settings", server.settings)
    assert backup.main(["made", "--bytes", "1234"]) == 0 and backup.main(["copies", "on"]) == 0
    assert backup.main(["failed", "terlalu besar"]) == 0
    got = files.read(server.data_dir, files.BACKUP)
    assert got["bytes"] == 1234 and got["copies"] is True and got["copy_error"] == "terlalu besar"


def test_a_copy_that_breaks_is_never_taken_for_sent(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    async def breaks(*_a: Any) -> None:
        raise PermissionError("certificates")

    monkeypatch.setattr(backup, "get_settings", server.settings)
    monkeypatch.setattr(backup, "send", breaks)
    with pytest.raises(PermissionError):
        backup.main(["send", "--day", "2026-12-23", "x.gpg"])
    assert files.read(server.data_dir, files.BACKUP)["copy_error"] == "PermissionError"


async def test_the_page_shows_it_without_secrets(server: Server) -> None:
    app = create_app(server.settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32), server.sessions)
    auth = {"Authorization": f"Bearer {READ}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        assert (await api.get("/api/guard")).status_code == 401
        (server.data_dir / files.BACKUP).write_text("{broken")
        empty = (await api.get("/api/guard", headers=auth)).json()
        assert not empty["active"] and empty["checked_at"] is None and not empty["backup"]["copies"]
        files.write(server.data_dir, files.BACKUP, {"at": server.now - HOUR_MS, "bytes": 5, "copies": True})
        server.now -= 5 * MINUTE_MS
        server.dead.add(guard.WEB_URL)
        await server.check()
        body = (await api.get("/api/guard", headers=auth)).text
        got = (await api.get("/api/guard", headers=auth)).json()
    assert got["active"] and got["outside"] and got["backup"]["bytes"] == 5
    assert [p["code"] for p in got["problems"]] == ["web"] and got["problems"][0]["told"] is False
    assert "hc.test" not in body and "v1:" not in body and '"42"' not in body


async def test_nothing_is_written_to_the_database(server: Server) -> None:
    async def count() -> Any:
        async with server.sessions() as s:
            return (await s.execute(text("SELECT count(*) FROM notification_log"))).scalar_one()

    before = await count()
    await server.check()
    assert await count() == before
