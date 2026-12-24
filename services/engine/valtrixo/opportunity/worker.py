"""The opportunity tracker as a process of its own.

It is apart from the main worker on purpose: an error, a hang or a crash here cannot reach signals, PAPER or
Telegram. It runs only while ``OPPORTUNITIES_ENABLED=true`` and leaves at once otherwise.

Run: ``python -m valtrixo.opportunity.worker`` (on the server: ``deploy/vps/opportunities.sh on``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from typing import Any

from sqlalchemy import text

from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.db.session import create_engine
from valtrixo.opportunity.service import OpportunityTracker

log = logging.getLogger("valtrixo.opportunity.worker")
POLL_S = 30.0
MAX_BACKOFF_S = 900.0
TABLES = ("opportunities", "opportunity_events", "market_regimes", "opportunity_state")


async def migrated(tracker: OpportunityTracker) -> bool:
    """Whether the tables are there: the switch may be on before the migration has run."""
    async with tracker.reading() as session:
        q = text("SELECT count(*) FROM unnest(CAST(:names AS text[])) AS n WHERE to_regclass(n) IS NOT NULL")
        return int((await session.execute(q, {"names": list(TABLES)})).scalar_one()) == len(TABLES)


async def run(settings: Settings, stop: asyncio.Event, tracker: OpportunityTracker | None = None) -> int:
    """Until ``stop``. Returns the exit code of the process."""
    if not settings.opportunities_enabled:
        log.info("opportunity.off")
        return 0
    small: dict[str, Any] = {}
    if settings.database_pooler_mode != "transaction":
        small = {"pool_size": 1, "max_overflow": 1}
    own = tracker or OpportunityTracker(settings, create_engine(settings, **small))
    failures = 0
    try:
        while not stop.is_set():
            wait = POLL_S
            try:
                if not await migrated(own):
                    log.error("opportunity.not_migrated")
                    return 2
                await own.tick()
                failures = 0
            except Exception as exc:
                failures += 1
                wait = min(MAX_BACKOFF_S, POLL_S * 2 ** min(failures, 6))
                log.exception("opportunity.cycle_failed", extra=ctx(error=str(exc)[:300], retry_in_s=wait))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=wait)
    finally:
        with contextlib.suppress(Exception):
            await own.source.aclose()
        await own.db.dispose()
        log.info("opportunity.exit")
    return 0


async def _main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    return await run(settings, stop)


def main() -> None:
    raise SystemExit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
