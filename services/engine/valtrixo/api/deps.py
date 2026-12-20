"""FastAPI dependencies: settings, DB sessions and role checks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.api.security import Role, reads_are_open, role_for_token, writes_are_open
from valtrixo.core.config import Settings

bearer = HTTPBearer(auto_error=False)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessions: async_sessionmaker[AsyncSession] = request.app.state.sessions
    async with sessions() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def require_read(settings: SettingsDep, creds: Credentials) -> Role:
    role = role_for_token(creds.credentials if creds else None, settings)
    if role is not None:
        return role
    if reads_are_open(settings):
        return Role.READ
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "missing or invalid bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_admin(settings: SettingsDep, creds: Credentials) -> Role:
    if not settings.api_admin_token:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "admin token is not configured on the server"
        )
    role = role_for_token(creds.credentials if creds else None, settings)
    if role is Role.ADMIN:
        return role
    if role is Role.READ:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "missing or invalid bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_write(settings: SettingsDep, creds: Credentials) -> Role:
    role = role_for_token(creds.credentials if creds else None, settings)
    if role in (Role.WRITE, Role.ADMIN):
        return role
    if role is None and writes_are_open(settings):
        return Role.WRITE
    if role is Role.READ:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "write role required")
    if not (settings.api_write_token or settings.api_admin_token):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "writes are disabled: set API_WRITE_TOKEN")
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "missing or invalid bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


ReadRole = Annotated[Role, Depends(require_read)]
WriteRole = Annotated[Role, Depends(require_write)]
AdminRole = Annotated[Role, Depends(require_admin)]
