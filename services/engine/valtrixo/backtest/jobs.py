"""Backtest jobs: the API queues a row in ``backtest_runs``; the worker claims it and runs it here.

The calculation runs in a thread so the worker's market-data loop keeps going. One job runs at a time.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.backtest.archive import BinanceArchive
from valtrixo.backtest.engine import BacktestResult
from valtrixo.backtest.metrics import equity_points
from valtrixo.backtest.runner import BacktestRequest, execute
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.db import backtest_repo as brepo

log = logging.getLogger("valtrixo.backtest.jobs")


def json_safe(value: Any) -> Any:
    """Replace NaN and infinities (not valid in JSON or JSONB) with None, recursively."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [json_safe(v) for v in value]
    return value


def split_output(out: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], BacktestResult]:
    """(metrics, report, result) from a runner output."""
    result: BacktestResult = out["result"]
    metrics = json_safe(out["metrics"])
    report = json_safe({k: v for k, v in out.items() if k not in ("result", "metrics", "data_fingerprint")})
    report["config"] = json_safe(result.config.to_dict())
    return metrics, report, result


def _now() -> datetime:
    return datetime.now(UTC)


class BacktestJobs:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        archive_factory: Callable[[], BinanceArchive] | None = None,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.archive_factory = archive_factory or (
            lambda: BinanceArchive(settings.binance_archive_base_url, settings.data_dir)
        )
        self.task: asyncio.Task[None] | None = None
        self._booted = False

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def tick(self) -> None:
        if not self._booted:
            async with self.sessions() as session, session.begin():
                n = await brepo.fail_interrupted(session, _now())
            if n:
                log.warning("backtest.interrupted_runs_failed", extra=ctx(count=n))
            self._booted = True
        if self.busy:
            return
        async with self.sessions() as session, session.begin():
            row = await brepo.claim_next(session, _now())
            if row is None:
                return
            run_id, params = row.id, dict(row.parameters)
        self.task = asyncio.create_task(self._run(run_id, params), name=f"backtest-{run_id}")

    async def _progress(self, run_id: int, text: str) -> None:
        async with self.sessions() as session, session.begin():
            await brepo.set_progress(session, run_id, text)

    async def _run(self, run_id: int, params: dict[str, Any]) -> None:
        loop = asyncio.get_running_loop()
        log.info("backtest.start", extra=ctx(run_id=run_id, mode=params.get("mode")))

        def progress(text: str) -> None:
            asyncio.run_coroutine_threadsafe(self._progress(run_id, text), loop)

        def work() -> dict[str, Any]:
            req = BacktestRequest.from_dict(params)
            with self.archive_factory() as archive:
                return execute(req, archive, progress=progress)

        try:
            out = await asyncio.to_thread(work)
            metrics, report, result = split_output(out)
            async with self.sessions() as session, session.begin():
                await brepo.complete_run(
                    session,
                    run_id,
                    metrics=metrics,
                    report=report,
                    equity_curve=equity_points(result),
                    trades=result.trades,
                    fingerprint=out["data_fingerprint"],
                    now=_now(),
                )
            log.info("backtest.done", extra=ctx(run_id=run_id, trades=len(result.trades)))
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
            log.exception("backtest.failed", extra=ctx(run_id=run_id))
            async with self.sessions() as session, session.begin():
                await brepo.fail_run(session, run_id, message, _now())

    async def wait(self) -> None:
        if self.task is not None:
            await self.task
