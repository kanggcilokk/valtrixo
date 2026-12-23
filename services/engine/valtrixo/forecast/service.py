"""Issues forecasts on schedule and scores them when their horizon ends. Runs inside the worker's loop.

- Spot forecasts read Spot candles for the scanning universe and the coins the owner holds; futures forecasts
  read futures candles for the futures universe. Neither stands in for the other.
- A forecast is only issued shortly after its reference time and only when every timeframe it reads is up to
  date. A worker that was down leaves a hole in the record; it never writes a forecast after the fact.
- Outcomes come from the hourly candle that closes at the target time. A coin that has left the universe is
  still scored: its price is fetched, so losers that drop out do not disappear from the results.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import forecast_repo as fcrepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import Asset
from valtrixo.forecast import baseline as bl
from valtrixo.market.binance_futures import FuturesClient, FuturesError
from valtrixo.portfolio.prices import BinancePriceSource, PriceUnavailableError, UnknownSymbolError
from valtrixo.signals.bars import Bars

log = logging.getLogger(__name__)

MARKETS = ("spot", "futures")
BTC = "BTCUSDT"
START_DELAY_MS = MINUTE_MS  # lets the hour's candles arrive and be checked against Binance
SYMBOLS_PER_TICK = 8  # keeps one pass of the worker's loop short
SCORE_BATCH = 1500
SCORE_DELAY_MS = 2 * MINUTE_MS
FETCH_AFTER_MS = 15 * MINUTE_MS  # a missing outcome candle is asked from Binance after this
FETCHES_PER_TICK = 5
GIVE_UP_MS = 2 * DAY_MS
RETRY_MS = 10 * MINUTE_MS
LIMITS = {Timeframe.H1: bl.HISTORY_BARS, Timeframe.H4: 250, Timeframe.D1: 400}


class CloseSource(Protocol):
    async def close(self, market: str, symbol: str, at_ms: int) -> Decimal | None:
        """The price at ``at_ms`` (a candle close); None when the exchange has no candle there."""


class ClosesUnavailableError(Exception):
    """The exchange could not be asked right now."""


class BinanceCloses:
    """Outcome prices for coins whose candles are no longer collected. Public endpoints only."""

    def __init__(self, settings: Settings) -> None:
        self._spot = BinancePriceSource(settings)
        self._futures = FuturesClient(settings.binance_futures_base_url)

    async def close(self, market: str, symbol: str, at_ms: int) -> Decimal | None:
        try:
            if market == "spot":
                return await self._spot.at(symbol, ms_to_datetime(at_ms - MINUTE_MS))
            opened = at_ms - HOUR_MS
            rows = await self._futures.candles(symbol, Timeframe.H1, opened, opened, 1, now_ms())
            return rows[0].close if rows and rows[0].is_closed else None
        except UnknownSymbolError:
            return None
        except (PriceUnavailableError, FuturesError) as exc:
            raise ClosesUnavailableError(str(exc)) from exc

    async def aclose(self) -> None:
        await self._spot.aclose()


@dataclass
class _Round:
    """One market's work at one reference time."""

    reference: int
    waiting: list[str]
    issued: int = 0
    skipped: dict[str, str] = field(default_factory=dict)


class ForecastService:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        *,
        closes: CloseSource | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clock = clock
        self._own_closes = BinanceCloses(settings) if closes is None else None
        self.closes: CloseSource = closes or self._own_closes  # type: ignore[assignment]
        self._models: dict[tuple[str, str, str], int] = {}
        self._rounds: dict[str, _Round] = {}
        self._btc: dict[str, tuple[int, Bars]] = {}
        self._retry: dict[tuple[str, str, int], int] = {}
        self.last_error: str | None = None

    async def aclose(self) -> None:
        if self._own_closes is not None:
            await self._own_closes.aclose()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.forecast_enabled,
            "last_error": self.last_error,
            "rounds": {
                m: {
                    "reference_at": r.reference,
                    "issued": r.issued,
                    "waiting": len(r.waiting),
                    "skipped": r.skipped,
                }
                for m, r in self._rounds.items()
            },
        }

    async def tick(self) -> None:
        if not self.settings.forecast_enabled:
            return
        try:
            if not self._models:
                await self._register()
            for market in MARKETS:
                await self.issue(market)
            await self.score_due()
            self.last_error = None
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise

    async def _register(self) -> None:
        rows = [
            {
                "key": key,
                "version": bl.VERSION,
                "market": market,
                "horizon": h.value,
                "status": "baseline",
                "params": {
                    "half_life_hours": h.spec.half_life_hours,
                    "every_hours": h.spec.every_hours,
                    "round_trip_cost": bl.ROUND_TRIP_COST[market],
                    "vol_share": bl.VOL_SHARE,
                    **({"pull": bl.MOMENTUM_PULL} if key == "momentum" else {}),
                },
                "features": ["hourly_returns"],
            }
            for key in bl.BASELINES
            for market in MARKETS
            for h in bl.Horizon
        ]
        async with self.sessions() as session, session.begin():
            self._models = await fcrepo.ensure_models(session, rows)

    # -------------------------------------------------------------------------------------- issuing
    async def _universe(self, session: AsyncSession, market: str) -> list[str]:
        if market == "futures":
            return [c.symbol for c in await frepo.universe(session)] if self.settings.futures_enabled else []
        # ranked pairs and held coins alike: both are streamed and stored
        q = select(Asset.symbol).where(Asset.in_universe.is_(True))
        return list(
            (await session.execute(q.order_by(Asset.universe_rank.nulls_last(), Asset.symbol))).scalars()
        )

    async def _frames(
        self, session: AsyncSession, market: str, symbol: str, reference: int
    ) -> dict[Timeframe, Bars]:
        out = {}
        for tf, limit in LIMITS.items():
            end = tf.last_closed_open_time(reference)
            if market == "futures":
                candles = await frepo.closed_candles(session, symbol, tf, limit=limit, end_ms=end)
            else:
                candles = await repo.get_closed_candles(session, symbol, tf, limit=limit, end_ms=end)
            out[tf] = Bars.from_candles(tf, candles)
        return out

    @staticmethod
    def _late(frames: dict[Timeframe, Bars], reference: int) -> str | None:
        for tf, b in frames.items():
            if not len(b):
                return f"candle {tf.value} belum ada"
            if int(b.open_time[-1]) != tf.last_closed_open_time(reference):
                return f"candle {tf.value} telat"
        return None

    async def _btc_daily(self, session: AsyncSession, market: str, reference: int) -> Bars:
        cached = self._btc.get(market)
        if cached is not None and cached[0] == reference:
            return cached[1]
        frames = await self._frames(session, market, BTC, reference)
        daily = frames[Timeframe.D1]
        if self._late({Timeframe.D1: daily}, reference) is None:
            self._btc[market] = (reference, daily)
        return daily

    async def issue(self, market: str) -> int:
        """Forecast up to ``SYMBOLS_PER_TICK`` symbols of the current hour; returns forecasts stored."""
        now = self.clock()
        reference = now - now % HOUR_MS
        if now - reference < START_DELAY_MS:
            return 0
        horizons = bl.due_horizons(reference, now)
        if not horizons:
            return 0
        async with self.sessions() as session, session.begin():
            work = self._rounds.get(market)
            if work is None or work.reference != reference:
                ids = [i for (_k, m, _h), i in self._models.items() if m == market]
                done = await fcrepo.issued_symbols(session, ids, reference)
                symbols = await self._universe(session, market)
                work = _Round(reference, [s for s in symbols if s not in done])
                self._rounds[market] = work
            if not work.waiting:
                return 0
            batch, rest = work.waiting[:SYMBOLS_PER_TICK], work.waiting[SYMBOLS_PER_TICK:]
            metrics = await frepo.latest_metrics(session, batch) if market == "futures" else {}
            btc = await self._btc_daily(session, market, reference)
            rows: list[dict[str, Any]] = []
            later: list[str] = []
            for sym in batch:
                frames = await self._frames(session, market, sym, reference)
                late = self._late(frames, reference)
                if late:
                    later.append(sym)  # tried again until the horizons are no longer due
                    work.skipped[sym] = late
                    continue
                m = metrics.get(sym)
                fresh = m is not None and m.captured_at >= ms_to_datetime(reference - HOUR_MS)
                funding = float(m.funding_rate) if m and fresh and m.funding_rate is not None else None
                try:
                    context = bl.build_context(
                        frames, reference, btc_d1=btc if sym != BTC else None, funding_rate=funding
                    )
                except bl.NotEnoughHistoryError as exc:
                    work.skipped[sym] = str(exc)
                    continue
                work.skipped.pop(sym, None)
                rows += self._rows(market, sym, frames, context, horizons, reference, now)
            stored = await fcrepo.insert_forecasts(session, rows)
            work.waiting = rest + later
            work.issued += stored
        if stored and not work.waiting:
            log.info(
                "forecast.issued",
                extra=ctx(market=market, forecasts=work.issued, skipped=len(work.skipped)),
            )
        return stored

    def _rows(
        self,
        market: str,
        symbol: str,
        frames: dict[Timeframe, Bars],
        context: bl.Context,
        horizons: list[bl.Horizon],
        reference: int,
        now: int,
    ) -> list[dict[str, Any]]:
        price = Decimal(repr(float(frames[Timeframe.H1].close[-1])))
        rows = []
        for h in horizons:
            target = reference + h.spec.hours * HOUR_MS
            replaced = reference + h.spec.every_hours * HOUR_MS + h.spec.max_delay_ms
            for key in bl.BASELINES:
                q = bl.forecast(key, context, h, market)
                rows.append(
                    {
                        "model_id": self._models[(key, market, h.value)],
                        "symbol": symbol,
                        "reference_at": ms_to_datetime(reference),
                        "target_at": ms_to_datetime(target),
                        "valid_until": ms_to_datetime(min(target, replaced)),
                        "issued_at": ms_to_datetime(now),
                        "reference_price": price,
                        "q10": q.q10,
                        "q50": q.q50,
                        "q90": q.q90,
                        "direction": q.direction.value,
                        "uncertainty": bl.uncertainty(context, h).value,
                        "regime": context.regime.value if context.regime else None,
                        "evidence": context.evidence if key == "random_walk" else None,
                    }
                )
        return rows

    # -------------------------------------------------------------------------------------- scoring
    async def score_due(self) -> int:
        """Fill in what happened for forecasts whose horizon has ended; returns forecasts closed."""
        now = self.clock()
        async with self.sessions() as session:
            due = await fcrepo.due_for_scoring(session, ms_to_datetime(now - SCORE_DELAY_MS), SCORE_BATCH)
            groups: dict[tuple[str, datetime], list[fcrepo.OpenForecast]] = {}
            for f in due:
                groups.setdefault((f.market, f.target_at), []).append(f)
            prices: dict[tuple[str, str, datetime], Decimal] = {}
            for (market, target), group in groups.items():
                opened = ms_to_datetime(int(target.timestamp() * 1000) - HOUR_MS)
                symbols = sorted({f.symbol for f in group})
                found = await fcrepo.hourly_closes(session, market, symbols, opened)
                prices |= {(market, sym, target): close for sym, close in found.items()}
        gone = await self._fetch_missing(due, prices, now)
        closed = 0
        async with self.sessions() as session, session.begin():
            for f in due:
                key = (f.market, f.symbol, f.target_at)
                price = prices.get(key)
                if price is not None and price > 0:
                    actual = math.log(float(price) / float(f.reference_price))
                    s = bl.score(f.q10, f.q50, f.q90, f.direction, actual)
                    values: dict[str, Any] = {
                        "status": "scored",
                        "actual_price": price,
                        "actual_return": actual,
                        "in_range": s.in_range,
                        "direction_correct": s.direction_correct,
                        "pinball": s.pinball,
                    }
                elif key in gone:
                    values = {"status": "no_data"}
                else:
                    continue
                await fcrepo.save_outcome(session, f.id, values | {"scored_at": ms_to_datetime(now)})
                closed += 1
        if closed:
            log.info("forecast.scored", extra=ctx(closed=closed))
        return closed

    async def _fetch_missing(
        self,
        due: list[fcrepo.OpenForecast],
        prices: dict[tuple[str, str, datetime], Decimal],
        now: int,
    ) -> set[tuple[str, str, datetime]]:
        """Ask Binance for outcome prices that are not stored. Returns those it does not have either."""
        gone: set[tuple[str, str, datetime]] = set()
        asked = 0
        for market, symbol, target in dict.fromkeys((f.market, f.symbol, f.target_at) for f in due):
            if (market, symbol, target) in prices:
                continue
            at = int(target.timestamp() * 1000)
            if now - at < FETCH_AFTER_MS or self._retry.get((market, symbol, at), 0) > now:
                continue
            if asked >= FETCHES_PER_TICK:
                break
            asked += 1
            try:
                close = await self.closes.close(market, symbol, at)
            except ClosesUnavailableError as exc:
                self._retry[(market, symbol, at)] = now + RETRY_MS
                log.warning("forecast.outcome_unavailable", extra=ctx(symbol=symbol, error=str(exc)))
                continue
            if close is not None:
                prices[(market, symbol, target)] = close
                self._retry.pop((market, symbol, at), None)
            elif now - at >= GIVE_UP_MS:
                gone.add((market, symbol, target))
                self._retry.pop((market, symbol, at), None)
            else:
                self._retry[(market, symbol, at)] = now + HOUR_MS
        return gone
