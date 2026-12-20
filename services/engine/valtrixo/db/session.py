"""Async database engine and session factory."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from valtrixo.core.config import Settings


def create_engine(settings: Settings, **overrides: Any) -> AsyncEngine:
    connect_args: dict[str, Any] = {"server_settings": {"timezone": "UTC", "application_name": "valtrixo"}}
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if settings.database_pooler_mode == "transaction":
        # PgBouncer/Supavisor transaction mode cannot keep prepared statements across transactions.
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_cache_size"] = 0
        kwargs["poolclass"] = NullPool
    else:
        kwargs["pool_size"] = settings.database_pool_size
        kwargs["max_overflow"] = settings.database_pool_size
    kwargs.update(overrides)
    return create_async_engine(settings.database_url, connect_args=connect_args, **kwargs)


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
