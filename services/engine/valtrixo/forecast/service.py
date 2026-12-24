"""Issues forecasts on schedule and scores them when their horizon ends. Runs inside the worker's loop.

- Spot forecasts read Spot candles for the scanning universe and the coins the owner holds; futures forecasts
  read futures candles for the futures universe. Neither stands in for the other.
- A forecast is only issued shortly after its reference time and only when every timeframe it reads is up to
  date. A worker that was down leaves a hole in the record; it never writes a forecast after the fact.
- Trained models (``forecast.train``) forecast next to the baselines from the same candles. An ``active`` one
  is in charge of its horizon; a ``candidate`` is only recorded for comparison. A model that is too old, or
  whose file is missing or was changed, is not used.
- The models that say higher or lower (``forecast.side``) are recorded next to them, proven or not. Their rows
  carry the random walk's range, because a direction has no range of its own.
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
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np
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
from valtrixo.forecast import features as ft
from valtrixo.forecast.store import ModelFileError, ModelStore, read_status
from valtrixo.market.binance_futures import FuturesClient, FuturesError
from valtrixo.portfolio.prices import BinancePriceSource, PriceUnavailableError, UnknownSymbolError
from valtrixo.signals.bars import Bars

if TYPE_CHECKING:
    from valtrixo.forecast.model import QuantileModel
    from valtrixo.forecast.side import SideModel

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
MODEL_MAX_AGE_MS = 30 * DAY_MS  # retrained weekly; one this old has missed too much
FUNDING_LOOKBACK_MS = 9 * DAY_MS
MAX_REASONS = 4
LIMITS = {Timeframe.H1: bl.HISTORY_BARS, Timeframe.H4: 250, Timeframe.D1: 400}


class CloseSource(Protocol):
    async def close(self, market: str, symbol: str, at_ms: int) -> Decimal | None:
        """The price at ``at_ms`` (a candle close); None when the exchange has no candle there."""


class FundingSource(Protocol):
    async def funding(self, symbol: str, start_ms: int, end_ms: int) -> ft.Funding:
        """Settled funding rates; raises FundingUnavailableError when the exchange cannot be asked."""


class ClosesUnavailableError(Exception):
    """The exchange could not be asked right now."""


class FundingUnavailableError(Exception):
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

    async def funding(self, symbol: str, start_ms: int, end_ms: int) -> ft.Funding:
        try:
            rows = await self._futures.funding_history(symbol, start_ms, end_ms)
        except FuturesError as exc:
            raise FundingUnavailableError(str(exc)) from exc
        return ft.Funding(
            np.array([f.time for f in rows], dtype=np.int64),
            np.array([f.rate for f in rows], dtype=np.float64),
        )

    async def aclose(self) -> None:
        await self._spot.aclose()


@dataclass(frozen=True, slots=True)
class _Trained:
    id: int
    horizon: bl.Horizon
    active: bool
    directional: bool
    model: QuantileModel


@dataclass(frozen=True, slots=True)
class _Side:
    id: int
    horizon: bl.Horizon
    model: SideModel


@dataclass(frozen=True, slots=True)
class _Made:
    """What one model made of one coin."""

    id: int
    horizon: bl.Horizon
    quantiles: bl.Quantiles | None  # None: the random walk's
    evidence: list[dict[str, float | str]] | None
    chance_up: float | None = None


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
        funding: FundingSource | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clock = clock
        own = BinanceCloses(settings) if closes is None or funding is None else None
        self._own_closes = own
        self.closes: CloseSource = closes or own  # type: ignore[assignment]
        self.funding: FundingSource = funding or own  # type: ignore[assignment]
        self.store = ModelStore(settings.data_dir)
        self._trained: dict[str, list[_Trained]] = {m: [] for m in MARKETS}
        self._sides: dict[str, list[_Side]] = {m: [] for m in MARKETS}
        self._loaded: dict[int, QuantileModel] = {}
        self._loaded_sides: dict[int, SideModel] = {}
        self._funding: dict[str, tuple[int, ft.Funding]] = {}
        self._model_problems: dict[str, list[str]] = {}
        self._models: dict[tuple[str, str, str], int] = {}
        self._rounds: dict[str, _Round] = {}
        self._btc: dict[str, tuple[int, dict[Timeframe, Bars]]] = {}
        self._retry: dict[tuple[str, str, int], int] = {}
        self.last_error: str | None = None

    async def aclose(self) -> None:
        if self._own_closes is not None:
            await self._own_closes.aclose()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.forecast_enabled,
            "last_error": self.last_error,
            "models": {
                "enabled": self.settings.forecast_model_enabled,
                "error": "; ".join(p for ps in self._model_problems.values() for p in ps) or None,
                "active": sum(t.active for trained in self._trained.values() for t in trained),
                "training": read_status(self.settings.data_dir),
            },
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

    async def _load_models(self, session: AsyncSession, market: str, now: int) -> None:
        """Pick up the models in use. A model that cannot be loaded is left out and reported; the baselines
        go on without it."""
        problems: list[str] = []
        trained: list[_Trained] = []
        sides: list[_Side] = []
        since = ms_to_datetime(now - MODEL_MAX_AGE_MS)
        if self.settings.forecast_model_enabled:
            rows = await fcrepo.trained_models(session, bl.TRAINED, since)
            for m in rows:
                if m.market != market:
                    continue
                if tuple(m.features) != ft.names(market):
                    problems.append(f"{market} {m.horizon}: model dilatih dengan fitur versi lain")
                    continue
                if m.id not in self._loaded:
                    try:
                        self._loaded[m.id], _extra = self.store.load(m.params["file"], m.params["sha256"])
                    except (ModelFileError, KeyError, ValueError) as exc:
                        problems.append(f"{market} {m.horizon}: {exc}")
                        continue
                checked = m.validation or {}
                directional = m.status == "active" and bool(checked.get("direction_passed"))
                trained.append(
                    _Trained(
                        m.id, bl.Horizon(m.horizon), m.status == "active", directional, self._loaded[m.id]
                    )
                )
            for m in await fcrepo.trained_models(session, bl.SIDE, since):
                if m.market != market:
                    continue
                if tuple(m.features) != ft.names(market):
                    problems.append(f"{market} {m.horizon}: model arah dilatih dengan fitur versi lain")
                    continue
                if m.id not in self._loaded_sides:
                    try:
                        file, sha = m.params["file"], m.params["sha256"]
                        self._loaded_sides[m.id] = self.store.load_side(file, sha)
                    except (ModelFileError, KeyError, ValueError) as exc:
                        problems.append(f"{market} {m.horizon} arah: {exc}")
                        continue
                sides.append(_Side(m.id, bl.Horizon(m.horizon), self._loaded_sides[m.id]))
        self._trained[market] = trained
        self._sides[market] = sides
        keep = {t.id for ts in self._sides.values() for t in ts}
        self._loaded_sides = {i: model for i, model in self._loaded_sides.items() if i in keep}
        in_use = {t.id for ts in self._trained.values() for t in ts}
        self._loaded = {i: model for i, model in self._loaded.items() if i in in_use}
        self._model_problems[market] = problems
        if problems:
            log.warning("forecast.model_not_used", extra=ctx(market=market, problems=problems))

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

    async def _btc_frames(self, session: AsyncSession, market: str, reference: int) -> dict[Timeframe, Bars]:
        cached = self._btc.get(market)
        if cached is not None and cached[0] == reference:
            return cached[1]
        frames = await self._frames(session, market, BTC, reference)
        if self._late(frames, reference) is None:
            self._btc[market] = (reference, frames)
        return frames

    async def _settled(self, symbol: str, reference: int) -> ft.Funding:
        """Funding settlements of the last days, asked at most once per hour and coin."""
        cached = self._funding.get(symbol)
        if cached is None or cached[0] != reference:
            found = await self.funding.funding(symbol, reference - FUNDING_LOOKBACK_MS, reference)
            cached = self._funding[symbol] = (reference, found)
        return cached[1]

    async def _model_rows(
        self,
        market: str,
        symbol: str,
        frames: dict[Timeframe, Bars],
        btc: dict[Timeframe, Bars],
        horizons: list[bl.Horizon],
        reference: int,
    ) -> list[_Made]:
        """Forecasts of the trained models that are due. Empty when their inputs are missing."""
        due = [t for t in self._trained[market] if t.horizon in horizons]
        sides = [t for t in self._sides[market] if t.horizon in horizons]
        if not (due or sides) or self._late(btc, reference) is not None:
            return []
        funding = None
        if market == "futures":
            try:
                funding = await self._settled(symbol, reference)
            except FundingUnavailableError as exc:
                log.warning("forecast.funding_unavailable", extra=ctx(symbol=symbol, error=str(exc)))
                return []
        rows = ft.build(
            market,
            frames[Timeframe.H1],
            frames[Timeframe.D1],
            btc[Timeframe.H1],
            btc[Timeframe.D1],
            np.array([reference], dtype=np.int64),
            funding=funding,
        )
        if len(rows.refs) == 0:
            return []
        out: list[_Made] = []
        for t in due:
            sigma = rows.sigma[t.horizon]
            q10, q50, q90 = t.model.predict(rows.x, sigma, directional=t.directional)[0].tolist()
            direction = bl.direction_of(q50, market, float(sigma[0]))
            reasons = _reasons(t.model, rows.x, ft.names(market)) if t.directional else None
            quantiles = bl.Quantiles(bl.TRAINED, q10, q50, q90, direction)
            out.append(_Made(t.id, t.horizon, quantiles, reasons))
        for s in sides:
            chance = float(s.model.predict(rows.x)[0])
            out.append(_Made(s.id, s.horizon, None, _reasons(s.model, rows.x, ft.names(market)), chance))
        return out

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
                await self._load_models(session, market, now)
            if not work.waiting:
                return 0
            batch, rest = work.waiting[:SYMBOLS_PER_TICK], work.waiting[SYMBOLS_PER_TICK:]
            metrics = await frepo.latest_metrics(session, batch) if market == "futures" else {}
            btc = await self._btc_frames(session, market, reference)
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
                        frames,
                        reference,
                        btc_d1=btc[Timeframe.D1] if sym != BTC else None,
                        funding_rate=funding,
                    )
                except bl.NotEnoughHistoryError as exc:
                    work.skipped[sym] = str(exc)
                    continue
                work.skipped.pop(sym, None)
                extra = await self._model_rows(market, sym, frames, btc, horizons, reference)
                rows += self._rows(market, sym, frames, context, horizons, reference, now, extra)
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
        trained: list[_Made],
    ) -> list[dict[str, Any]]:
        price = Decimal(repr(float(frames[Timeframe.H1].close[-1])))
        rows = []
        for h in horizons:
            target = reference + h.spec.hours * HOUR_MS
            replaced = reference + h.spec.every_hours * HOUR_MS + h.spec.max_delay_ms
            baselines = {key: bl.forecast(key, context, h, market) for key in bl.BASELINES}
            issued = [
                _Made(
                    self._models[(key, market, h.value)],
                    h,
                    q,
                    context.evidence if key == "random_walk" else None,
                )
                for key, q in baselines.items()
            ]
            for made in issued + [t for t in trained if t.horizon is h]:
                q = made.quantiles or baselines["random_walk"]
                direction = q.direction
                if made.chance_up is not None:
                    direction = bl.Direction.BULLISH if made.chance_up > 0.5 else bl.Direction.BEARISH
                rows.append(
                    {
                        "model_id": made.id,
                        "symbol": symbol,
                        "reference_at": ms_to_datetime(reference),
                        "target_at": ms_to_datetime(target),
                        "valid_until": ms_to_datetime(min(target, replaced)),
                        "issued_at": ms_to_datetime(now),
                        "reference_price": price,
                        "q10": q.q10,
                        "q50": q.q50,
                        "q90": q.q90,
                        "direction": direction.value,
                        "uncertainty": bl.uncertainty(context, h).value,
                        "regime": context.regime.value if context.regime else None,
                        "evidence": made.evidence,
                        "chance_up": made.chance_up,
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


def _reasons(
    model: QuantileModel | SideModel, x: ft.F32, features: tuple[str, ...]
) -> list[dict[str, float | str]]:
    """What moved the model, by group of inputs, strongest first. ``value`` is the push: on the median in
    units of the coin's volatility, or on the chance of ending higher in log odds."""
    pushed = dict(zip(features, model.contributions(x)[0].tolist(), strict=True))
    groups = {g: sum(pushed.get(f, 0.0) for f in members) for g, members in ft.GROUPS.items()}
    strongest = sorted(groups.items(), key=lambda kv: -abs(kv[1]))[:MAX_REASONS]
    return [
        {"code": f"model_{g}", "lean": "up" if v > 0 else "down", "value": round(v, 4)}
        for g, v in strongest
        if abs(v) >= 0.01
    ]
