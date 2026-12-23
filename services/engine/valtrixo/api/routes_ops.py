"""What the guard found last, and the state of the backups. Read from the files in the data folder."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from valtrixo.api.deps import ReadRole, SettingsDep
from valtrixo.core.timeframes import MINUTE_MS, ms_to_datetime, now_ms
from valtrixo.ops import files

router = APIRouter(tags=["system"])
QUIET_MS = 15 * MINUTE_MS  # three checks missed


class GuardProblemOut(BaseModel):
    code: str
    text: str
    since: datetime
    told: bool


class BackupOut(BaseModel):
    at: datetime | None = None
    bytes: int | None = None
    copies: bool = Field(default=False, description="An encrypted copy goes to Telegram every day")
    copy_at: datetime | None = None
    copy_error: str | None = None


class GuardOut(BaseModel):
    active: bool = Field(description="It checked within the last 15 minutes")
    checked_at: datetime | None = None
    problems: list[GuardProblemOut] = []
    outside: bool = Field(default=False, description="A service outside this server watches it too")
    outside_error: str | None = None
    backup: BackupOut = BackupOut()


def _at(ms: Any) -> datetime | None:
    return ms_to_datetime(int(ms)).astimezone(UTC) if ms else None


@router.get("/api/guard", response_model=GuardOut)
async def guard(settings: SettingsDep, _: ReadRole) -> GuardOut:
    """Never holds the address that is called, the chat or the token: those stay on the server."""
    found, backup = files.read(settings.data_dir, files.GUARD), files.read(settings.data_dir, files.BACKUP)
    checked, outside = int(found.get("checked_at") or 0), found.get("outside")
    return GuardOut(
        active=now_ms() - checked < QUIET_MS,
        checked_at=_at(checked),
        problems=[
            GuardProblemOut(
                code=c, text=p["text"], since=ms_to_datetime(int(p["since"])), told=p["told"] is not None
            )
            for c, p in (found.get("problems") or {}).items()
            if not p.get("good")
        ],
        outside=outside is not None,
        outside_error=(outside or {}).get("error"),
        backup=BackupOut(
            at=_at(backup.get("at")),
            bytes=backup.get("bytes"),
            copies=bool(backup.get("copies")),
            copy_at=_at(backup.get("copy_at")),
            copy_error=backup.get("copy_error"),
        ),
    )
