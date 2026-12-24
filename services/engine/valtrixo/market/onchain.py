"""Fundamentals of coins from the Coin Metrics community API: what the market is worth, how many addresses are
used, and what holders paid on average (MVRV).

Free, without a key, for non-commercial use (CC BY-NC 4.0); the page names the source. One value per coin and
day, published in the course of the next day. Only the names of coins are sent: always those of the whole
universe together, so what the owner holds cannot be told from it.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, now_ms
from valtrixo.db import onchain_repo as orepo

log = logging.getLogger(__name__)

BTC = "BTC"
# column in ``coin_days`` -> Coin Metrics' name
METRICS = {
    "price": "ReferenceRateUSD",
    "market_cap": "CapMrktEstUSD",
    "mvrv": "CapMVRVCur",
    "active_addresses": "AdrActCnt",
}
BTC_DAYS = 1500  # what the long-term rule needs of BTC, with room
COIN_DAYS = 430  # a year ago and the month before it
AGAIN_DAYS = 7  # the newest values are sometimes corrected
PER_REQUEST = 40
PAGE_SIZE = 10_000
MAX_PAGES = 60
SPACING_S = 0.7  # ten requests in six seconds are allowed
CHECK_EVERY_MS = 30 * MINUTE_MS
PAUSES_MS = (10 * MINUTE_MS, 30 * MINUTE_MS, HOUR_MS, 3 * HOUR_MS)


class OnchainError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CoinDay:
    asset: str
    day: datetime
    price: float | None = None
    market_cap: float | None = None
    mvrv: float | None = None
    active_addresses: float | None = None


def _number(raw: Any) -> float | None:
    try:
        x = float(raw)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def parse(rows: Sequence[Mapping[str, Any]], metrics: Mapping[str, str] = METRICS) -> list[CoinDay]:
    out = []
    for r in rows:
        try:
            day = datetime.fromisoformat(str(r["time"])[:10]).replace(tzinfo=UTC)
            asset = str(r["asset"]).upper()
        except (KeyError, ValueError) as exc:
            raise OnchainError(f"baris Coin Metrics tidak terbaca: {exc}") from exc
        values = {column: _number(r.get(name)) for column, name in metrics.items()}
        if any(v is not None for v in values.values()):
            out.append(CoinDay(asset, day, **values))
    return out


class CoinMetrics:
    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._own = client is None
        self._client = client or httpx.AsyncClient(
            timeout=30.0, headers={"User-Agent": "valtrixo/0.1 (personal, read-only)"}
        )
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    async def _get(self, params: Mapping[str, str]) -> dict[str, Any]:
        try:
            r = await self._client.get(f"{self._base}/timeseries/asset-metrics", params=params)
        except httpx.HTTPError as exc:
            raise OnchainError(f"Coin Metrics tidak bisa dihubungi ({type(exc).__name__})") from exc
        if r.status_code != 200:
            raise OnchainError(f"Coin Metrics menjawab HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError as exc:
            raise OnchainError("jawaban Coin Metrics bukan JSON") from exc
        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise OnchainError("jawaban Coin Metrics tidak berisi data")
        return body

    async def days(
        self, assets: Sequence[str], start: datetime, metrics: Mapping[str, str] = METRICS
    ) -> list[CoinDay]:
        """Daily values since ``start``. Coins and measures that Coin Metrics does not have are left out."""
        params = {
            "assets": ",".join(a.lower() for a in assets),
            "metrics": ",".join(metrics.values()),
            "frequency": "1d",
            "start_time": f"{start:%Y-%m-%d}",
            "page_size": str(PAGE_SIZE),
            "paging_from": "start",
            "ignore_unsupported_errors": "true",
            "ignore_forbidden_errors": "true",
        }
        rows: list[Mapping[str, Any]] = []
        for _ in range(MAX_PAGES):
            body = await self._get(params)
            rows += body["data"]
            token = body.get("next_page_token")
            if not token:
                return parse(rows, metrics)
            params = params | {"next_page_token": str(token)}
            await self._sleep(SPACING_S)
        raise OnchainError("jawaban Coin Metrics tidak ada habisnya")


class OnchainService:
    """Keeps ``coin_days`` up to date. Runs in the worker and never raises: without new values the rules that
    need them say so themselves."""

    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        client: CoinMetrics | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.client = client or CoinMetrics(settings.coinmetrics_base_url)
        self.clock = clock
        self._next = 0
        self._failures = 0
        self._error: str | None = None
        self._newest: datetime | None = None

    async def aclose(self) -> None:
        await self.client.aclose()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.onchain_enabled,
            "newest": self._newest.isoformat() if self._newest else None,
            "error": self._error,
        }

    async def tick(self) -> int:
        """Rows stored. Asks only when a finished day can be missing."""
        now = self.clock()
        if not self.settings.onchain_enabled or now < self._next:
            return 0
        self._next = now + CHECK_EVERY_MS
        try:
            stored = await self._update(datetime.fromtimestamp(now // DAY_MS * DAY_MS / 1000, UTC))
        except OnchainError as exc:
            self._error = str(exc)
            self._next = now + PAUSES_MS[min(self._failures, len(PAUSES_MS) - 1)]
            self._failures += 1
            log.warning("onchain.failed", extra=ctx(error=self._error, attempt=self._failures))
            return 0
        self._failures, self._error = 0, None
        return stored

    async def _update(self, today: datetime) -> int:
        async with self.sessions() as session:
            coins = await orepo.wanted(session)
            newest = await orepo.newest(session)
            asked = await orepo.asked(session)
        self._newest = newest.get(BTC)
        yesterday = today - timedelta(days=1)
        old = sorted(a for a in coins if a in asked)
        new = sorted(set(coins) - set(old) - {BTC})
        jobs: list[tuple[list[str], datetime]] = []
        if BTC not in newest:
            jobs.append(([BTC], today - timedelta(days=BTC_DAYS)))
        elif newest[BTC] < yesterday:
            behind = min(newest[BTC], today - timedelta(days=1))
            jobs += [(part, behind - timedelta(days=AGAIN_DAYS)) for part in _parts([BTC, *_not(old, BTC)])]
        jobs += [(part, today - timedelta(days=COIN_DAYS)) for part in _parts(new)]
        stored = 0
        for assets, start in jobs:
            days = [d for d in await self.client.days(assets, start) if d.asset in assets and d.day < today]
            async with self.sessions() as session, session.begin():
                stored += await orepo.store(session, days)
                await orepo.mark_asked(session, assets, today)
                newest_now = await orepo.newest(session, [BTC])
            self._newest = newest_now.get(BTC, self._newest)
            await asyncio.sleep(0)
        if stored:
            log.info("onchain.stored", extra=ctx(rows=stored, newest=str(self._newest)))
        return stored


def _not(assets: Sequence[str], gone: str) -> list[str]:
    return [a for a in assets if a != gone]


def _parts(assets: Sequence[str]) -> list[list[str]]:
    return [list(assets[i : i + PER_REQUEST]) for i in range(0, len(assets), PER_REQUEST)]


__all__ = ["BTC", "METRICS", "CoinDay", "CoinMetrics", "OnchainError", "OnchainService", "parse"]
