"""Market-data engine and scanner (Phase 1).

Pipeline:
  Binance WS 1m klines -> queue -> validation -> CandleAggregator -> closed/forming buffers -> PostgreSQL
                                      ^ gaps filled from REST          | aggregated higher-TF candles are
                                                                        v replaced by native REST klines
  Scan loop (each minute): tickers + book tickers + per-timeframe freshness -> scanner_runs, market_snapshots

The engine never places orders: it only reads public market data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import repositories as repo
from valtrixo.market.aggregator import CandleAggregator, IngestResult
from valtrixo.market.binance_rest import BinanceError, BinanceRestClient
from valtrixo.market.binance_ws import KlineStreamManager
from valtrixo.market.universe import UniverseParams, UniverseSelection, build_universe
from valtrixo.market.validation import Gap, Severity, validate_candle, validate_series
from valtrixo.scanner.health import DataStatus, TimeframeStatus, overall_status, timeframe_status

log = logging.getLogger(__name__)

ScanHook = Callable[[int, list[str]], Awaitable[None]]  # (scanner_run_id, symbols) — Phase 2 signal engine


@dataclass(slots=True)
class EngineCounters:
    ws_events: int = 0
    closed_1m: int = 0
    aggregated_closed: int = 0
    duplicates: int = 0
    rejected: int = 0
    gaps_detected: int = 0
    gap_minutes_filled: int = 0
    gap_minutes_unavailable: int = 0
    reconciled: int = 0
    reconcile_mismatches: int = 0
    candles_written: int = 0
    scans: int = 0
    last_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__slots__}


@dataclass(order=True, slots=True)
class _ReconcileItem:
    due_ms: int
    symbol: str = field(compare=False)
    timeframe: Timeframe = field(compare=False)
    open_time: int = field(compare=False)
    attempts: int = field(default=0, compare=False)


class MarketDataEngine:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        rest: BinanceRestClient,
        *,
        worker_id: str,
        clock_ms: Callable[[], int] = now_ms,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.rest = rest
        self.worker_id = worker_id
        self.clock_ms = clock_ms
        self._sleep = sleep
        self.timeframes = list(settings.timeframes)
        self.aggregator = CandleAggregator(self.timeframes)
        self.counters = EngineCounters()
        self.scan_hooks: list[ScanHook] = []

        self.symbols: list[str] = []
        self.ready: set[str] = set()
        self.asset_ids: dict[str, int] = {}
        self.listing: dict[str, int | None] = {}
        self.selection: UniverseSelection | None = None

        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100_000)
        self._pending_closed: dict[tuple[str, Timeframe, int], Candle] = {}
        self._pending_forming: dict[tuple[str, Timeframe], tuple[Candle, bool]] = {}
        self._aggregated: dict[tuple[str, Timeframe, int], Candle] = {}
        self._reconcile: list[_ReconcileItem] = []
        self._reconcile_keys: set[tuple[str, Timeframe, int]] = set()
        self._lock = asyncio.Lock()
        self._rest_sem = asyncio.Semaphore(settings.rest_concurrency)
        self._tasks: list[asyncio.Task[None]] = []
        self.ws: KlineStreamManager | None = None
        self.started_at_ms: int | None = None
        self.last_closed_event_ms: int | None = None

    # ================================================================= lifecycle
    async def start(self) -> None:
        await self.bootstrap()
        self.start_background_loops()

    async def bootstrap(self) -> None:
        """Select the universe, open the WebSocket streams, backfill and seed every symbol."""
        self.started_at_ms = self.clock_ms()
        selection = await self.refresh_universe()
        self.ws = KlineStreamManager(
            self.settings.binance_ws_base_url,
            Timeframe.M1,
            self._on_ws_event,
            self._on_ws_reconnect,
            max_streams=self.settings.ws_max_streams_per_connection,
            stale_s=self.settings.ws_stale_seconds,
            rotate_s=self.settings.ws_rotate_hours * 3600,
        )
        await self.ws.set_symbols(selection.symbols)
        self._tasks.append(asyncio.create_task(self._consume_loop(), name="engine:consume"))
        await self.prepare_symbols(selection.symbols)
        log.info(
            "engine.bootstrapped",
            extra=ctx(symbols=len(self.symbols), timeframes=[t.value for t in self.timeframes]),
        )

    def start_background_loops(self) -> None:
        self._tasks += [
            asyncio.create_task(self._flush_loop(), name="engine:flush"),
            asyncio.create_task(self._reconcile_loop(), name="engine:reconcile"),
            asyncio.create_task(self._scan_loop(), name="engine:scan"),
            asyncio.create_task(self._universe_loop(), name="engine:universe"),
            asyncio.create_task(self._retention_loop(), name="engine:retention"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        if self.ws is not None:
            await self.ws.stop()
        with contextlib.suppress(Exception):
            await self.flush()
        log.info("engine.stopped")

    def status(self) -> dict[str, Any]:
        ws_stats = self.ws.stats() if self.ws else []
        return {
            "symbols": len(self.symbols),
            "ready_symbols": len(self.ready),
            "timeframes": [t.value for t in self.timeframes],
            "ws_connections": len(ws_stats),
            "ws_connected": sum(1 for s in ws_stats if s.connected),
            "ws_reconnects": sum(s.reconnects for s in ws_stats),
            "ws_last_error": next((s.last_error for s in ws_stats if s.last_error), None),
            "queue_depth": self._queue.qsize(),
            "reconcile_backlog": len(self._reconcile),
            "last_closed_event_at": self.last_closed_event_ms,
            "weight_used_1m": self.rest.limiter.used,
            "weight_budget_1m": self.rest.limiter.budget,
            "counters": self.counters.as_dict(),
        }

    # ================================================================= universe
    def _universe_params(self, held: frozenset[str] = frozenset()) -> UniverseParams:
        s = self.settings
        return UniverseParams(
            quote_asset=s.universe_quote_asset,
            size=s.universe_size,
            min_quote_volume=Decimal(str(s.universe_min_quote_volume)),
            max_spread_bps=Decimal(str(s.universe_max_spread_bps)),
            min_history_days=s.universe_min_history_days,
            excluded_base_assets=frozenset(s.universe_excluded_base_assets),
            excluded_symbols=frozenset(s.universe_excluded_symbols),
            held_symbols=held,
        )

    async def refresh_universe(self) -> UniverseSelection:
        async with self.sessions() as session:
            self.listing.update(await repo.listing_cache(session))
            paper = await mrepo.running_symbols(session, "spot")  # followed until the PAPER trade ends
            held = frozenset([*await prepo.held_symbols(session), *paper])
        selection = await build_universe(
            self.rest, self._universe_params(held), self.listing, self.clock_ms()
        )
        if selection.weight_limit_per_minute:
            self.rest.limiter.set_budget(
                int(selection.weight_limit_per_minute * self.settings.binance_weight_budget_fraction)
            )
        async with self.sessions() as session, session.begin():
            self.asset_ids = await repo.upsert_assets(session, selection.market_symbols)
            await repo.apply_universe(session, selection, self.listing)
        self.selection = selection
        return selection

    async def apply_universe_change(self, selection: UniverseSelection) -> None:
        new = selection.symbols
        removed = set(self.symbols) - set(new)
        added = [s for s in new if s not in self.ready]
        async with self._lock:
            for sym in removed:
                self.ready.discard(sym)
                self.aggregator.drop_symbol(sym)
        if self.ws is not None:
            await self.ws.set_symbols(new)
        if added:
            await self.prepare_symbols(added)
        self.symbols = list(new)
        if removed or added:
            log.info("universe.changed", extra=ctx(added=added, removed=sorted(removed)))

    # ================================================================= backfill + seeding
    async def prepare_symbols(self, symbols: Iterable[str]) -> None:
        """Backfill every timeframe from REST, then seed the aggregator so live candles can be applied."""
        symbols = list(symbols)
        for sym in symbols:
            if sym not in self.symbols:
                self.symbols.append(sym)

        limit = asyncio.Semaphore(self.settings.rest_concurrency * 2)

        async def one(sym: str) -> None:
            try:
                async with limit:
                    await self._backfill_symbol(sym)
                    await self._seed_symbol(sym)
            except BinanceError as exc:
                self.counters.last_error = f"backfill {sym}: {exc}"
                log.error("engine.backfill_failed", extra=ctx(symbol=sym, error=str(exc)))

        await asyncio.gather(*(one(s) for s in symbols))

    async def _backfill_symbol(self, symbol: str) -> None:
        now = self.clock_ms()
        existing: dict[Timeframe, int | None] = {}
        async with self.sessions() as session:
            for tf in self.timeframes:
                latest = await repo.get_closed_candles(session, symbol, tf, limit=1)
                existing[tf] = latest[-1].open_time if latest else None
        for tf in self.timeframes:
            end = tf.last_closed_open_time(now)
            start = end - (self.settings.backfill_candles - 1) * tf.milliseconds
            have = existing[tf]
            if have is not None and have >= start:
                start = have + tf.milliseconds
            if start > end:
                continue
            async with self._rest_sem:
                candles = await self.rest.klines_range(symbol, tf, start, end)
            report = validate_series(candles, symbol, tf, now)
            errors = [i for i in report.issues if i.severity is Severity.ERROR]
            if errors or report.gaps:
                log.warning(
                    "engine.backfill_issues",
                    extra=ctx(
                        symbol=symbol,
                        tf=tf.value,
                        errors=len(errors),
                        gaps=len(report.gaps),
                        missing=sum(g.missing_count for g in report.gaps),
                    ),
                )
            async with self.sessions() as session, session.begin():
                self.counters.candles_written += await repo.upsert_closed_candles(
                    session, report.valid, self.asset_ids
                )

    async def _seed_symbol(self, symbol: str) -> None:
        async with self.sessions() as session:
            latest = await repo.get_closed_candles(session, symbol, Timeframe.M1, limit=1)
            if not latest:
                log.warning("engine.seed_skipped_no_data", extra=ctx(symbol=symbol))
                return
            last = latest[-1].open_time
            # Pieces of timeframe t are only needed after the latest boundary of the next larger timeframe
            # (the aggregator tiles each current bucket with the largest closed candles first).
            history: list[Candle] = []
            for i, tf in enumerate(self.timeframes[:-1]):
                start = self.timeframes[i + 1].bucket_start(last)
                history += await repo.get_closed_candles(
                    session, symbol, tf, start_ms=start, end_ms=last, limit=1000
                )
        async with self._lock:
            partial = self.aggregator.seed(symbol, last, history)
            self.ready.add(symbol)
        if partial:
            log.info("engine.seed_partial", extra=ctx(symbol=symbol, timeframes=[t.value for t in partial]))

    # ================================================================= live ingestion
    async def _on_ws_event(self, data: dict[str, Any]) -> None:
        self.counters.ws_events += 1
        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            self.counters.rejected += 1
            log.error("engine.queue_full")

    async def _on_ws_reconnect(self, symbols: tuple[str, ...], disconnected_at: int) -> None:
        # Missed candles are detected and filled when the next event for each symbol arrives.
        log.info(
            "engine.ws_reconnected",
            extra=ctx(symbols=len(symbols), down_ms=self.clock_ms() - disconnected_at),
        )

    async def _consume_loop(self) -> None:
        while True:
            data = await self._queue.get()
            try:
                await self.handle_event(data)
            except Exception as exc:
                self.counters.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("engine.event_failed")

    async def handle_event(self, data: dict[str, Any]) -> None:
        try:
            c = Candle.from_ws_kline(data)
        except (KeyError, ValueError, ArithmeticError) as exc:
            self.counters.rejected += 1
            log.warning("engine.bad_event", extra=ctx(error=str(exc)))
            return
        if c.timeframe is not Timeframe.M1 or c.symbol not in self.ready:
            return
        if not self._accept(c):
            return
        async with self._lock:
            await self._ingest(c)

    def _accept(self, c: Candle) -> bool:
        problems = validate_candle(c, self.clock_ms())
        if problems:
            self.counters.rejected += 1
            log.warning(
                "engine.candle_rejected",
                extra=ctx(symbol=c.symbol, open_time=c.open_time, issues=[p.code.value for p in problems]),
            )
            return False
        return True

    async def _ingest(self, c: Candle) -> None:
        result = self.aggregator.ingest(c)
        if result.gap is not None:
            self.counters.gaps_detected += 1
            await self._fill_gap(c.symbol, result.gap)
            result = self.aggregator.ingest(c)
            if result.gap is not None:  # should not happen after accept_gap; never loop
                log.error("engine.gap_unresolved", extra=ctx(symbol=c.symbol))
                return
        self._apply(c.symbol, result)

    def _apply(self, symbol: str, r: IngestResult) -> None:
        if r.duplicate:
            self.counters.duplicates += 1
            return
        for c in r.closed:
            self._pending_closed[c.key] = c
            if c.timeframe is Timeframe.M1:
                self.counters.closed_1m += 1
                self.last_closed_event_ms = self.clock_ms()
            else:
                self.counters.aggregated_closed += 1
                if self.settings.reconcile_aggregated:
                    self._aggregated[c.key] = c
                    self._schedule_reconcile(c.symbol, c.timeframe, c.open_time)
        for f in r.forming:
            self._pending_forming[(f.symbol, f.timeframe)] = (
                f,
                f.timeframe is not Timeframe.M1 and self.aggregator.is_partial(f.symbol, f.timeframe),
            )
        for tf, open_time in r.needs_native:
            self._schedule_reconcile(symbol, tf, open_time)

    async def _fill_gap(self, symbol: str, gap: Gap) -> None:
        """Fetch missing closed 1m candles over REST and feed them in order; accept true exchange gaps."""
        filled: list[Candle] = []
        for attempt in range(3):
            try:
                async with self._rest_sem:
                    fetched = await self.rest.klines_range(
                        symbol, Timeframe.M1, gap.first_missing, gap.last_missing
                    )
            except BinanceError as exc:
                log.error("engine.gap_fill_failed", extra=ctx(symbol=symbol, error=str(exc)))
                fetched = []
            filled = [c for c in fetched if self._accept(c)]
            covered = {c.open_time for c in filled}
            # The newest minute may not be final on REST yet; retry briefly before declaring it missing.
            if gap.last_missing in covered or self.clock_ms() - gap.last_missing > 3 * MINUTE_MS:
                break
            if attempt < 2:
                await self._sleep(1.0 + attempt)
        for c in sorted(filled, key=lambda x: x.open_time):
            r = self.aggregator.ingest(c)
            if r.gap is not None:
                self._accept_exchange_gap(symbol, r.gap)
                r = self.aggregator.ingest(c)
            self._apply(symbol, r)
            if not r.duplicate:
                self.counters.gap_minutes_filled += 1
        last = self.aggregator.last_closed_1m(symbol)
        if last is not None and last < gap.last_missing:
            self._accept_exchange_gap(
                symbol, Gap(last + MINUTE_MS, gap.last_missing, (gap.last_missing - last) // MINUTE_MS)
            )
        log.info("engine.gap_filled", extra=ctx(symbol=symbol, missing=gap.missing_count, filled=len(filled)))

    def _accept_exchange_gap(self, symbol: str, gap: Gap) -> None:
        self.counters.gap_minutes_unavailable += gap.missing_count
        log.warning(
            "engine.exchange_gap",
            extra=ctx(
                symbol=symbol, first=gap.first_missing, last=gap.last_missing, minutes=gap.missing_count
            ),
        )
        for tf, open_time in self.aggregator.accept_gap(symbol, gap):
            self._schedule_reconcile(symbol, tf, open_time)

    # ================================================================= reconciliation
    def _schedule_reconcile(
        self, symbol: str, tf: Timeframe, open_time: int, delay_s: float | None = None
    ) -> None:
        key = (symbol, tf, open_time)
        if key in self._reconcile_keys:
            return
        delay = self.settings.reconcile_delay_seconds if delay_s is None else delay_s
        self._reconcile_keys.add(key)
        self._reconcile.append(_ReconcileItem(self.clock_ms() + int(delay * 1000), symbol, tf, open_time))
        self._reconcile.sort()

    async def process_reconciliations(self, *, force: bool = False) -> int:
        """Fetch native klines for due items. Returns how many were processed."""
        now = self.clock_ms()
        due = [i for i in self._reconcile if force or i.due_ms <= now]
        if not due:
            return 0
        due_ids = {id(i) for i in due}
        self._reconcile = [i for i in self._reconcile if id(i) not in due_ids]
        await asyncio.gather(*(self._reconcile_one(i) for i in due))
        return len(due)

    async def _reconcile_one(self, item: _ReconcileItem) -> None:
        key = (item.symbol, item.timeframe, item.open_time)
        try:
            async with self._rest_sem:
                got = await self.rest.klines(item.symbol, item.timeframe, start_ms=item.open_time, limit=1)
        except BinanceError as exc:
            got = []
            log.warning("engine.reconcile_error", extra=ctx(symbol=item.symbol, error=str(exc)))
        native = got[0] if got and got[0].open_time == item.open_time else None
        if native is None or not native.is_closed or not self._accept(native):
            if item.attempts < 5:
                item.attempts += 1
                item.due_ms = self.clock_ms() + 2000 * item.attempts
                self._reconcile.append(item)
                self._reconcile.sort()
            else:
                self._reconcile_keys.discard(key)
                self._aggregated.pop(key, None)
                log.error("engine.reconcile_gave_up", extra=ctx(symbol=item.symbol, tf=item.timeframe.value))
            return
        self._reconcile_keys.discard(key)
        aggregated = self._aggregated.pop(key, None)
        self.counters.reconciled += 1
        if aggregated is not None and not aggregated.same_values(native):
            self.counters.reconcile_mismatches += 1
            log.warning(
                "data.reconcile_mismatch",
                extra=ctx(
                    symbol=item.symbol,
                    tf=item.timeframe.value,
                    open_time=item.open_time,
                    aggregated=[str(aggregated.close), str(aggregated.volume), aggregated.trades],
                    native=[str(native.close), str(native.volume), native.trades],
                ),
            )
        self._pending_closed[native.key] = native.with_source(CandleSource.REST)

    # ================================================================= persistence
    async def flush(self, *, forming: bool = True) -> None:
        if self._pending_closed:
            batch = list(self._pending_closed.values())
            self._pending_closed.clear()
            try:
                async with self.sessions() as session, session.begin():
                    self.counters.candles_written += await repo.upsert_closed_candles(
                        session, batch, self.asset_ids
                    )
            except Exception:
                for c in batch:  # keep for the next attempt; newer values win
                    self._pending_closed.setdefault(c.key, c)
                raise
        if forming and self._pending_forming:
            rows = list(self._pending_forming.values())
            self._pending_forming.clear()
            async with self.sessions() as session, session.begin():
                await repo.upsert_forming(session, rows, self.asset_ids, ms_to_datetime(self.clock_ms()))

    async def _flush_loop(self) -> None:
        ticks = 0
        every = max(1, int(self.settings.forming_flush_seconds))
        while True:
            await self._sleep(1.0)
            ticks += 1
            try:
                await self.flush(forming=ticks % every == 0)
            except Exception as exc:
                self.counters.last_error = f"flush: {exc}"
                log.exception("engine.flush_failed")

    async def _reconcile_loop(self) -> None:
        while True:
            await self._sleep(1.0)
            try:
                await self.process_reconciliations()
            except Exception:
                log.exception("engine.reconcile_loop_failed")

    # ================================================================= scanner
    async def run_scan_once(self) -> int:
        """One scanner pass: snapshot every universe asset with liquidity, spread and data freshness."""
        now = self.clock_ms()
        now_dt = ms_to_datetime(now)
        symbols = list(self.symbols)
        async with self.sessions() as session, session.begin():
            run_id = await repo.create_scanner_run(session, self.worker_id, symbols, now_dt)

        error: str | None = None
        tickers: dict[str, Any] = {}
        books: dict[str, Any] = {}
        try:
            tickers = {t.symbol: t for t in await self.rest.tickers_24h()}
            books = {b.symbol: b for b in await self.rest.book_tickers()}
        except BinanceError as exc:
            error = f"ticker fetch failed: {exc}"
            log.error("scanner.ticker_failed", extra=ctx(error=str(exc)))

        grace = int(self.settings.stale_grace_seconds * 1000)
        rows: list[dict[str, Any]] = []
        ok = degraded = 0
        async with self.sessions() as session:
            latest = {tf: await repo.latest_closed_open_times(session, tf) for tf in self.timeframes}
        ranked = self.selection.ranked_symbols if self.selection else symbols
        ranks = {s: i for i, s in enumerate(ranked, start=1)}
        for sym in symbols:
            aid = self.asset_ids.get(sym)
            if aid is None:
                continue
            statuses: dict[Timeframe, TimeframeStatus] = {}
            health: dict[str, Any] = {}
            for tf in self.timeframes:
                last = latest[tf].get(aid)
                st = timeframe_status(last, tf, now, self.settings.stale_factor, grace)
                statuses[tf] = st
                health[tf.value] = {
                    "status": st.value,
                    "last_closed_open_time": last,
                    "forming_partial": tf is not Timeframe.M1 and self.aggregator.is_partial(sym, tf),
                }
            t = tickers.get(sym)
            b = books.get(sym)
            status = overall_status(statuses, t is not None)
            if status is DataStatus.OK:
                ok += 1
            else:
                degraded += 1
            rows.append(
                {
                    "scanner_run_id": run_id,
                    "asset_id": aid,
                    "captured_at": now_dt,
                    "last_price": t.last_price if t else None,
                    "price_change_pct_24h": t.price_change_percent if t else None,
                    "high_24h": t.high_price if t else None,
                    "low_24h": t.low_price if t else None,
                    "volume_24h": t.volume if t else None,
                    "quote_volume_24h": t.quote_volume if t else None,
                    "bid_price": b.bid_price if b else None,
                    "ask_price": b.ask_price if b else None,
                    "spread_bps": b.spread_bps if b else None,
                    "universe_rank": ranks.get(sym),
                    "data_status": status.value,
                    "timeframe_health": health,
                }
            )
        async with self.sessions() as session, session.begin():
            await repo.insert_snapshots(session, rows)
            await repo.finish_scanner_run(
                session,
                run_id,
                status="completed" if error is None else "partial",
                now=ms_to_datetime(self.clock_ms()),
                scanned=len(rows),
                ok=ok,
                degraded=degraded,
                error=error,
                details={"engine": self.status()["counters"]},
            )
        self.counters.scans += 1
        for hook in self.scan_hooks:
            try:
                await hook(run_id, symbols)
            except Exception:
                log.exception("scanner.hook_failed")
        log.info("scanner.run", extra=ctx(run_id=run_id, scanned=len(rows), ok=ok, degraded=degraded))
        return run_id

    async def _scan_loop(self) -> None:
        interval_ms = self.settings.scanner_interval_minutes * MINUTE_MS
        offset_ms = 5_000  # run shortly after the boundary so the closing 1m candle is stored first
        while True:
            now = self.clock_ms()
            next_run = (now // interval_ms + 1) * interval_ms + offset_ms
            await self._sleep(max(0.5, (next_run - now) / 1000))
            try:
                await self.flush(forming=False)
                await self.run_scan_once()
            except Exception as exc:
                self.counters.last_error = f"scan: {exc}"
                log.exception("scanner.run_failed")

    async def _universe_loop(self) -> None:
        while True:
            await self._sleep(self.settings.universe_refresh_minutes * 60)
            try:
                selection = await self.refresh_universe()
                await self.apply_universe_change(selection)
            except Exception as exc:
                self.counters.last_error = f"universe: {exc}"
                log.exception("universe.refresh_failed")

    async def _retention_loop(self) -> None:
        await self._sleep(60)  # first pass shortly after start, then every 6 hours
        while True:
            try:
                async with self.sessions() as session, session.begin():
                    deleted = await repo.apply_retention(
                        session,
                        self.settings.retention_days,
                        ms_to_datetime(self.clock_ms()),
                        snapshot_days=self.settings.snapshot_retention_days,
                        run_days=self.settings.scanner_run_retention_days,
                    )
                log.info("retention.applied", extra=ctx(**deleted))
            except Exception:
                log.exception("retention.failed")
            await self._sleep(6 * 3600)
