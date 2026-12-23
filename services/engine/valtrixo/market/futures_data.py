"""USDT-M futures market data, independent of Spot.

- Universe: the most liquid trading perpetuals against USDT by 24h quote volume, with a spread and age filter.
- Candles: closed 15m, 1h, 4h and 1d candles for the universe, BTCUSDT (the market filter) and contracts with
  an open position in the journal, backfilled when a contract joins and gap-filled on every tick. Each tick
  spends a bounded request weight, so it never holds up the rest of the worker for long.
- Metrics: every few minutes, mark and index price, basis, last funding rate and open interest.

Public endpoints only. Futures signals read what this stores and nothing from Spot.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

import httpx
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.models import Candle
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db.models import FuturesSymbol
from valtrixo.market.binance_futures import (
    Contract,
    FuturesClient,
    FuturesError,
    FuturesTicker,
    klines_weight,
)
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.market.validation import Severity, validate_candle

log = logging.getLogger(__name__)

FUT_TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
REGIME_SYMBOL = "BTCUSDT"  # the market filter some strategies use; always kept in candles
TICK_WEIGHT = 120  # request weight one tick may spend on candles
CONCURRENCY = 8
KLINES_MAX = 1000
FAILURE_PAUSE_MS = 60_000
RESTRICTED_PAUSE_MS = 15 * MINUTE_MS
PRUNE_EVERY_MS = 6 * HOUR_MS
CANDLE_RETENTION_DAYS = {"15m": 60, "1h": 400}  # 4h and 1d are kept
METRICS_RETENTION_DAYS = 30
BPS = Decimal(10_000)


class FuturesExclusion(StrEnum):
    MANUAL = "manual_exclusion"
    STABLECOIN = "stablecoin_pair"
    NO_TICKER = "no_ticker"
    LOW_LIQUIDITY = "insufficient_liquidity"
    NO_BOOK = "no_order_book"
    WIDE_SPREAD = "spread_too_wide"
    TOO_NEW = "insufficient_history"
    BELOW_RANK = "below_rank_cutoff"


@dataclass(frozen=True, slots=True)
class FuturesUniverseParams:
    size: int
    min_quote_volume: Decimal
    max_spread_bps: Decimal
    min_history_days: int
    excluded_base_assets: frozenset[str]
    excluded_symbols: frozenset[str]

    @classmethod
    def from_settings(cls, s: Settings) -> FuturesUniverseParams:
        return cls(
            size=s.futures_universe_size,
            min_quote_volume=Decimal(str(s.futures_min_quote_volume)),
            max_spread_bps=Decimal(str(s.futures_max_spread_bps)),
            min_history_days=s.futures_min_history_days,
            excluded_base_assets=frozenset(s.universe_excluded_base_assets),
            excluded_symbols=frozenset(s.universe_excluded_symbols),
        )


@dataclass(frozen=True, slots=True)
class Ranked:
    contract: Contract
    ticker: FuturesTicker
    spread_bps: Decimal

    @property
    def symbol(self) -> str:
        return self.contract.symbol


def select_futures_universe(
    contracts: Mapping[str, Contract],
    tickers: Mapping[str, FuturesTicker],
    books: Mapping[str, tuple[Decimal, Decimal]],
    params: FuturesUniverseParams,
    now: int,
) -> tuple[list[Ranked], dict[str, FuturesExclusion]]:
    """Rank eligible contracts by 24h quote volume; returns the top ``size`` and why each other contract was
    left out."""
    excluded: dict[str, FuturesExclusion] = {}
    eligible: list[Ranked] = []
    for sym, c in contracts.items():
        if sym in params.excluded_symbols:
            excluded[sym] = FuturesExclusion.MANUAL
            continue
        if c.base_asset in params.excluded_base_assets:
            excluded[sym] = FuturesExclusion.STABLECOIN
            continue
        t = tickers.get(sym)
        if t is None:
            excluded[sym] = FuturesExclusion.NO_TICKER
            continue
        if t.quote_volume < params.min_quote_volume:
            excluded[sym] = FuturesExclusion.LOW_LIQUIDITY
            continue
        book = books.get(sym)
        if book is None or book[0] <= 0 or book[1] < book[0]:
            excluded[sym] = FuturesExclusion.NO_BOOK
            continue
        bid, ask = book
        spread = (ask - bid) / ((ask + bid) / 2) * BPS
        if spread > params.max_spread_bps:
            excluded[sym] = FuturesExclusion.WIDE_SPREAD
            continue
        if c.onboard_ms is not None and now - c.onboard_ms < params.min_history_days * DAY_MS:
            excluded[sym] = FuturesExclusion.TOO_NEW
            continue
        eligible.append(Ranked(c, t, spread.quantize(Decimal("0.0001"))))
    eligible.sort(key=lambda r: (-r.ticker.quote_volume, r.symbol))
    for r in eligible[params.size :]:
        excluded[r.symbol] = FuturesExclusion.BELOW_RANK
    return eligible[: params.size], excluded


@dataclass(frozen=True, slots=True)
class _Fetch:
    symbol: str
    timeframe: Timeframe
    start: int
    end: int
    count: int
    backfill: bool

    @property
    def weight(self) -> int:
        return klines_weight(self.count)


def plan_fetches(
    symbols: list[str], latest: Mapping[Timeframe, Mapping[str, int]], now: int, backfill: int
) -> list[_Fetch]:
    """Requests needed to bring every symbol and timeframe up to its newest closed candle: new closes and gaps
    first (newest timeframe first), backfills after."""
    out: list[_Fetch] = []
    for tf in FUT_TFS:
        last_closed = tf.last_closed_open_time(now)
        for sym in symbols:
            have = latest.get(tf, {}).get(sym)
            if have is not None and have >= last_closed:
                continue
            start = last_closed - (backfill - 1) * tf.milliseconds if have is None else have + tf.milliseconds
            count = (last_closed - start) // tf.milliseconds + 1
            if count > KLINES_MAX:
                start, count = last_closed - (KLINES_MAX - 1) * tf.milliseconds, KLINES_MAX
            out.append(_Fetch(sym, tf, start, last_closed, int(count), have is None))
    out.sort(key=lambda f: (f.backfill, FUT_TFS.index(f.timeframe), f.symbol))
    return out


class FuturesDataService:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        *,
        client: FuturesClient | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clock = clock
        self._http: httpx.AsyncClient | None = None
        if client is None:
            self._http = httpx.AsyncClient(timeout=settings.binance_request_timeout_seconds)
            client = FuturesClient(
                settings.binance_futures_base_url,
                client=self._http,
                limiter=WeightLimiter(settings.futures_weight_budget_per_minute),
            )
        self.client = client
        self.params = FuturesUniverseParams.from_settings(settings)
        never = -(10**15)
        self._universe_at = never
        self._metrics_at = never
        self._pruned_at = never
        self._paused_until = 0
        self.last_error: str | None = None
        self.last_error_at: int | None = None
        self.candles_at: int | None = None
        self.pending_fetches = 0

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.futures_enabled,
            "last_error": self.last_error,
            "last_error_at": self.last_error_at,
            "paused_until": self._paused_until or None,
            "universe_at": self._universe_at if self._universe_at > 0 else None,
            "metrics_at": self._metrics_at if self._metrics_at > 0 else None,
            "candles_at": self.candles_at,
            "pending_fetches": self.pending_fetches,
        }

    async def tick(self) -> None:
        if not self.settings.futures_enabled:
            return
        now = self.clock()
        if now < self._paused_until:
            return
        try:
            if now - self._universe_at >= self.settings.futures_universe_refresh_minutes * MINUTE_MS:
                await self.refresh_universe(now)
            await self.sync_candles(now)
            if now - self._metrics_at >= self.settings.futures_metrics_interval_seconds * 1000:
                await self.collect_metrics(now)
            if now - self._pruned_at >= PRUNE_EVERY_MS:
                await self.prune(now)
            self.last_error = None
        except FuturesError as exc:
            self.last_error, self.last_error_at = str(exc), now
            pause = RESTRICTED_PAUSE_MS if "451" in str(exc) else FAILURE_PAUSE_MS
            self._paused_until = now + pause
            log.warning("futures.data_failed", extra=ctx(error=str(exc), pause_s=pause // 1000))

    # -------------------------------------------------------------------------------------- universe
    async def refresh_universe(self, now: int) -> list[str]:
        contracts = await self.client.contracts()
        if not contracts:
            raise FuturesError("Binance Futures returned no contracts")
        tickers = await self.client.tickers_24h()
        books = await self.client.book_tickers()
        selected, excluded = select_futures_universe(contracts, tickers, books, self.params, now)
        rank = {r.symbol: (i + 1, r) for i, r in enumerate(selected)}
        stamp = ms_to_datetime(now)
        rows = []
        for sym, c in contracts.items():
            t = tickers.get(sym)
            r = rank.get(sym)
            book = books.get(sym)
            spread = None
            if book is not None and book[0] > 0 and book[1] >= book[0]:
                spread = ((book[1] - book[0]) / ((book[1] + book[0]) / 2) * BPS).quantize(Decimal("0.0001"))
            rows.append(
                {
                    "symbol": sym,
                    "step_size": c.step_size,
                    "min_qty": c.min_qty,
                    "min_notional": c.min_notional,
                    "tick_size": c.tick_size,
                    "updated_at": stamp,
                    "base_asset": c.base_asset or None,
                    "onboard_at": ms_to_datetime(c.onboard_ms) if c.onboard_ms else None,
                    "in_universe": r is not None,
                    "universe_rank": r[0] if r else None,
                    "exclusion_reason": None if r else str(excluded.get(sym, FuturesExclusion.BELOW_RANK)),
                    "last_price": t.last_price if t else None,
                    "price_change_pct": t.change_pct if t else None,
                    "quote_volume_24h": t.quote_volume if t else None,
                    "spread_bps": spread,
                    "universe_updated_at": stamp,
                }
            )
        async with self.sessions() as session, session.begin():
            stmt = pg_insert(FuturesSymbol).values(rows)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["symbol"], set_={k: stmt.excluded[k] for k in rows[0] if k != "symbol"}
                )
            )
            await session.execute(
                update(FuturesSymbol)
                .where(FuturesSymbol.symbol.not_in(list(contracts)))
                .values(in_universe=False, universe_rank=None, exclusion_reason="delisted")
            )
        self._universe_at = now
        log.info("futures.universe", extra=ctx(selected=len(selected), contracts=len(contracts)))
        return [r.symbol for r in selected]

    # --------------------------------------------------------------------------------------- candles
    async def _symbols(self, session: AsyncSession) -> list[str]:
        symbols = [r.symbol for r in await frepo.universe(session)]
        if symbols:
            traded = set(await mrepo.running_symbols(session, "futures"))  # PAPER trades of the modes
            still = [c for c in await frepo.contract_symbols(session) if c in traded]
            extra = [REGIME_SYMBOL, *await frepo.position_symbols(session), *still]
            symbols += [s for s in dict.fromkeys(extra) if s not in symbols]
        return symbols

    async def sync_candles(self, now: int) -> int:
        """Fetch new closes, gaps and backfills within this tick's weight; returns candles stored."""
        async with self.sessions() as session:
            symbols = await self._symbols(session)
            latest = {tf: await frepo.latest_open_times(session, symbols, tf) for tf in FUT_TFS}
        plan = plan_fetches(symbols, latest, now, self.settings.futures_backfill_candles)
        chosen: list[_Fetch] = []
        spent = 0
        for f in plan:
            if chosen and spent + f.weight > TICK_WEIGHT:
                break
            chosen.append(f)
            spent += f.weight
        self.pending_fetches = len(plan) - len(chosen)
        if not chosen:
            return 0
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(f: _Fetch) -> list[Candle]:
            async with gate:
                got = await self.client.candles(f.symbol, f.timeframe, f.start, f.end, f.count, now)
            return [
                c
                for c in got
                if c.is_closed and not any(i.severity is Severity.ERROR for i in validate_candle(c, now))
            ]

        results = await asyncio.gather(*(one(f) for f in chosen), return_exceptions=True)
        candles: list[Candle] = []
        failure: BaseException | None = None
        for f, res in zip(chosen, results, strict=True):
            if isinstance(res, BaseException):
                failure = failure or res
                log.warning(
                    "futures.candles_failed", extra=ctx(symbol=f.symbol, tf=f.timeframe.value, error=str(res))
                )
            else:
                candles.extend(res)
        if candles:
            async with self.sessions() as session, session.begin():
                await frepo.upsert_candles(session, candles)
            self.candles_at = now
        if failure is not None and not candles:
            raise failure if isinstance(failure, FuturesError) else FuturesError(str(failure))
        return len(candles)

    # --------------------------------------------------------------------------------------- metrics
    async def collect_metrics(self, now: int) -> int:
        async with self.sessions() as session:
            symbols = [r.symbol for r in await frepo.universe(session)]
        if not symbols:
            self._metrics_at = now
            return 0
        premium = await self.client.premium_index()
        gate = asyncio.Semaphore(CONCURRENCY)

        async def oi(sym: str) -> Decimal | None:
            async with gate:
                return await self.client.open_interest(sym)

        interest = await asyncio.gather(*(oi(s) for s in symbols), return_exceptions=True)
        captured = ms_to_datetime(now - now % 1000)
        rows = []
        for sym, o in zip(symbols, interest, strict=True):
            p = premium.get(sym)
            if p is None or p.mark_price <= 0:
                continue
            mark = Decimal(str(p.mark_price))
            index = Decimal(str(p.index_price)) if p.index_price else None
            amount = o if isinstance(o, Decimal) else None
            rows.append(
                {
                    "symbol": sym,
                    "captured_at": captured,
                    "mark_price": mark,
                    "index_price": index,
                    "basis_bps": ((mark - index) / index * BPS).quantize(Decimal("0.01")) if index else None,
                    "funding_rate": Decimal(str(p.funding_rate)),
                    "next_funding_at": ms_to_datetime(p.next_funding_ms) if p.next_funding_ms else None,
                    "open_interest": amount,
                    "open_interest_usdt": (amount * mark).quantize(Decimal("0.01"))
                    if amount is not None
                    else None,
                }
            )
        async with self.sessions() as session, session.begin():
            await frepo.insert_metrics(session, rows)
        self._metrics_at = now
        return len(rows)

    async def prune(self, now: int) -> int:
        async with self.sessions() as session, session.begin():
            gone = await frepo.prune(
                session, ms_to_datetime(now), CANDLE_RETENTION_DAYS, METRICS_RETENTION_DAYS
            )
        self._pruned_at = now
        return gone
