"""Always-on worker process: supervises the market-data engine and scanner, runs queued backtests, turns
closed candles into live signals and paper trades, issues and scores forecasts, and scores AI predictions.

The worker runs independently of the dashboard. Control is database-mediated: the API writes the
desired state (``scanner_state.desired_state``); the worker polls it, starts or stops the engine, and
reports its observed state and a heartbeat back to the same row.

Run: ``python -m valtrixo.worker`` (or the ``valtrixo-worker`` console script).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
from datetime import UTC, datetime
from typing import Any

from valtrixo.ai.providers import AIClient
from valtrixo.ai.service import provider_config, score_pending
from valtrixo.backtest.jobs import BacktestJobs
from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import MINUTE_MS, ms_to_datetime, now_ms
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.session import create_engine, session_factory
from valtrixo.forecast.service import ForecastService
from valtrixo.forecast.store import read_status
from valtrixo.market.binance_rest import BinanceBannedError, BinanceRestClient, BinanceRestrictedLocationError
from valtrixo.market.futures_data import FuturesDataService
from valtrixo.market.onchain import OnchainService
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.paper.live import SignalEngine
from valtrixo.scanner.engine import MarketDataEngine

log = logging.getLogger("valtrixo.worker")


class Supervisor:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = create_engine(settings)
        self.sessions = session_factory(self.db)
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}"
        self.engine: MarketDataEngine | None = None
        self.rest: BinanceRestClient | None = None
        self.observed = "stopped"
        self.started_at_ms: int | None = None
        self.last_error: str | None = None
        self._retry_at_ms = 0
        self._failures = 0
        self._stop = asyncio.Event()
        self._desired = "stopped"
        self.jobs = BacktestJobs(settings, self.sessions)
        self.futures_data = FuturesDataService(settings, self.sessions)  # futures universe, candles, metrics
        self.forecasts = ForecastService(settings, self.sessions)  # issues and scores price forecasts
        self.onchain = OnchainService(settings, self.sessions)  # daily fundamentals
        self._onchain_task: asyncio.Task[None] | None = None
        self.signals = SignalEngine(
            settings, self.sessions, ai_client_factory=lambda: AIClient(provider_config(settings))
        )

    def request_shutdown(self) -> None:
        self._stop.set()

    async def _start_engine(self) -> None:
        s = self.settings
        self.rest = BinanceRestClient(
            s.binance_rest_base_url,
            WeightLimiter(s.weight_budget_per_minute),
            timeout_s=s.binance_request_timeout_seconds,
            max_retries=s.binance_max_retries,
        )
        self.engine = MarketDataEngine(s, self.sessions, self.rest, worker_id=self.worker_id)
        self.observed = "starting"
        await self._heartbeat()
        await self.engine.start()
        self.observed = "running"
        self.started_at_ms = now_ms()
        self.last_error = None
        self._failures = 0

    async def _stop_engine(self) -> None:
        if self.engine is not None:
            await self.engine.stop()
        if self.rest is not None:
            await self.rest.aclose()
        self.engine = None
        self.rest = None
        self.started_at_ms = None
        self.observed = "stopped"

    def _health(self) -> str:
        if self.engine is None:
            return self.observed
        st = self.engine.status()
        if st["ws_connections"] == 0 or st["ws_connected"] < st["ws_connections"]:
            return "degraded"
        last = st["last_closed_event_at"]
        if last is not None and now_ms() - last > 3 * MINUTE_MS:
            return "degraded"
        return "running"

    async def _heartbeat(self) -> None:
        details: dict[str, Any] = self.engine.status() if self.engine is not None else {}
        details["retry_at"] = self._retry_at_ms or None
        details["futures"] = self.futures_data.status()
        details["forecasts"] = self.forecasts.status()
        details["onchain"] = self.onchain.status()
        details["decisions"] = {
            "enabled": self.settings.decision_engine_enabled,
            "evaluation": read_status(self.settings.data_dir, "evaluation"),
        }
        async with self.sessions() as session, session.begin():
            await repo.report_observed_state(
                session,
                observed=self.observed
                if self.observed in ("starting", "error", "stopped")
                else self._health(),
                worker_id=self.worker_id,
                now=ms_to_datetime(now_ms()),
                started_at=ms_to_datetime(self.started_at_ms) if self.started_at_ms else None,
                last_error=self.last_error,
                details=details,
            )

    async def _tick(self) -> None:
        async with self.sessions() as session:
            desired = (await repo.get_scanner_state(session)).desired_state
        self._desired = desired
        if desired == "running" and self.engine is None and now_ms() >= self._retry_at_ms:
            try:
                await self._start_engine()
            except Exception as exc:
                await self._stop_engine()
                self._failures += 1
                self.observed = "error"
                self.last_error = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, BinanceRestrictedLocationError):
                    backoff_s = 15 * 60.0
                elif isinstance(exc, BinanceBannedError):
                    backoff_s = max(exc.retry_after_s, 60.0)
                else:
                    backoff_s = min(600.0, 15.0 * 2 ** (self._failures - 1))
                self._retry_at_ms = now_ms() + int(backoff_s * 1000)
                log.error("worker.start_failed", extra=ctx(error=self.last_error, retry_in_s=backoff_s))
        elif desired == "stopped" and self.engine is not None:
            log.info("worker.stopping_on_request")
            await self._stop_engine()
        elif desired == "stopped":
            self.observed = "stopped"
            self._retry_at_ms = 0

    def _fetch_onchain(self) -> None:
        """Beside the loop: a slow answer from outside must not hold up the signals."""
        if self._onchain_task is not None and not self._onchain_task.done():
            return

        async def work() -> None:
            try:
                await self.onchain.tick()
            except Exception:
                log.exception("worker.onchain_tick_failed")

        self._onchain_task = asyncio.create_task(work())

    async def _score_ai(self) -> None:
        """Forward-score AI predictions against the candles that closed after them."""
        try:
            async with self.sessions() as session, session.begin():
                risk = await trepo.active_risk_settings(session)
                cost = float(risk.fee_rate_pct) / 100 + float(risk.slippage_bps) / 10_000
                n = await score_pending(session, datetime.now(UTC), cost)
            if n:
                log.info("worker.ai_scored", extra=ctx(resolved=n))
        except Exception:
            log.exception("worker.ai_scoring_failed")

    async def run(self) -> None:
        log.info("worker.boot", extra=ctx(worker_id=self.worker_id, env=self.settings.env))
        last_beat = 0.0
        last_ai_score = 0.0
        loop = asyncio.get_running_loop()
        try:
            while not self._stop.is_set():
                try:
                    await self._tick()
                    if self._desired == "running":  # stopping the scanner stops futures data too
                        try:
                            await self.futures_data.tick()  # before signals: a closed bar is fetched first
                        except Exception:
                            log.exception("worker.futures_tick_failed")
                    try:
                        await self.jobs.tick()  # backtests run whether or not the scanner is on
                    except Exception:
                        log.exception("worker.backtest_tick_failed")
                    try:
                        await self.signals.tick()  # live signals and paper trades on each closed 15m candle
                    except Exception:
                        log.exception("worker.signals_tick_failed")
                    if self._desired == "running":
                        self._fetch_onchain()
                        try:
                            await self.forecasts.tick()  # after signals, a few symbols at a time
                        except Exception:
                            log.exception("worker.forecasts_tick_failed")
                    if loop.time() - last_ai_score >= 300:
                        last_ai_score = loop.time()
                        await self._score_ai()
                    if loop.time() - last_beat >= self.settings.scanner_heartbeat_seconds:
                        await self._heartbeat()
                        last_beat = loop.time()
                except Exception as exc:
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    log.exception("worker.tick_failed")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=self.settings.scanner_control_poll_seconds
                    )
        finally:
            await self._stop_engine()
            with contextlib.suppress(Exception):
                await self.futures_data.aclose()
            with contextlib.suppress(Exception):
                await self.forecasts.aclose()
            if self._onchain_task is not None:
                self._onchain_task.cancel()
                await asyncio.gather(self._onchain_task, return_exceptions=True)
            with contextlib.suppress(Exception):
                await self.onchain.aclose()
            with contextlib.suppress(Exception):
                await self._heartbeat()
            await self.db.dispose()
            log.info("worker.exit")


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    sup = Supervisor(settings)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, sup.request_shutdown)
    await sup.run()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
