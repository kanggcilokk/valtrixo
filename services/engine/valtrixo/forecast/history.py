"""Years of hourly and daily candles for training, including coins that no longer trade.

Which coins count is decided month by month from the volumes of that time, like the live universe does. Taking
today's top 50 back in time would keep only the coins that did well and make every result look better than it
was. Pairs still trading come from Binance's public API; delisted ones from its public archive.

Everything is cached under ``<data_dir>/forecast/history``, so a weekly run only downloads the new week. The
request budget is kept low because the scanner uses the same address.
"""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from valtrixo.backtest.archive import ArchiveError, ArchiveFile, BinanceArchive
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, Timeframe, ms_to_datetime
from valtrixo.forecast.features import I64, Funding
from valtrixo.market.binance_futures import FuturesClient, FuturesError
from valtrixo.market.binance_rest import (
    BinanceBannedError,
    BinanceError,
    BinanceRequestError,
    BinanceRestClient,
    BinanceRestrictedLocationError,
)
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.signals.bars import Bars

log = logging.getLogger("valtrixo.forecast.history")

BTC = "BTCUSDT"
QUOTE = "USDT"
SPOT_WEIGHT_PER_MINUTE = 1200  # of 6000 per address; the worker keeps to its own share
FUTURES_WEIGHT_PER_MINUTE = 900  # of 2400
FUNDING_CALLS_PER_MINUTE = 60  # Binance allows 500 per 5 minutes on this endpoint
SPOT_PAGE, FUTURES_PAGE = 1000, 499  # the most candles per unit of request weight
FUNDING_PAGE = 1000
RATE_LIMIT_WAIT_S = 65.0
ATTEMPTS = 5
ARCHIVE_THREADS = 6
RANK_DAYS = 30  # coins are ranked by their volume over this many days before a month starts
STABLE_MOVE = 0.002  # a coin whose daily moves are smaller than this is pegged to something
FINAL_AFTER_MS = 75 * DAY_MS  # an archive series that ended this long ago will not grow
MAX_FAILED_SHARE = 0.1


class HistoryError(RuntimeError):
    """History could not be collected well enough to train on."""


class RestrictedError(HistoryError):
    pass


# ---------------------------------------------------------------------------------------------- cache
class HistoryCache:
    """One file per market, symbol and series. ``asked_from`` and ``asked_to`` say what was requested, so
    that hours before a listing are not requested again every week."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, market: str, symbol: str, series: str) -> Path:
        if not re.fullmatch(r"[^/\\.\s]{2,40}", symbol):
            raise ValueError(f"unexpected symbol {symbol!r}")
        return self.root / market / series / f"{symbol}.npz"

    def read(self, market: str, symbol: str, series: str) -> tuple[dict[str, Any], int, int] | None:
        path = self._path(market, symbol, series)
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as z:
                data = {k: z[k] for k in z.files}
            return data, int(data.pop("asked_from")), int(data.pop("asked_to"))
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile, zlib.error):
            log.warning("history.cache_unreadable", extra=ctx(symbol=symbol, series=series))
            return None

    def write(
        self, market: str, symbol: str, series: str, data: dict[str, Any], asked_from: int, asked_to: int
    ) -> None:
        path = self._path(market, symbol, series)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part.npz")
        np.savez_compressed(tmp, **data, asked_from=asked_from, asked_to=asked_to)
        tmp.replace(path)

    def bars(self, market: str, symbol: str, tf: Timeframe) -> tuple[Bars, int, int] | None:
        got = self.read(market, symbol, tf.value)
        if got is None:
            return None
        d, asked_from, asked_to = got
        cols = (d[k].astype(np.float64) for k in ("open", "high", "low", "close", "volume"))
        return Bars(tf, d["open_time"], *cols), asked_from, asked_to

    def put_bars(self, market: str, symbol: str, bars: Bars, asked_from: int, asked_to: int) -> None:
        data = {
            "open_time": bars.open_time,
            "open": bars.open,
            "high": bars.high,
            "low": bars.low,
            "close": bars.close,
            "volume": bars.volume.astype(np.float32),
        }
        self.write(market, symbol, bars.timeframe.value, data, asked_from, asked_to)


def empty_bars(tf: Timeframe) -> Bars:
    none = np.array([], dtype=np.float64)
    return Bars(tf, np.array([], dtype=np.int64), none, none, none, none, none)


def parse_rows(tf: Timeframe, rows: Iterable[list[Any]], end_ms: int) -> Bars:
    """Candles as Binance sends them, checked like the archive's: aligned, complete and consistent. Only
    candles that had closed at ``end_ms`` are kept."""
    ms = tf.milliseconds
    found: dict[int, tuple[float, float, float, float, float]] = {}
    for r in rows:
        opened, closed = int(r[0]), int(r[6])
        o, h, lo, c, v = (float(x) for x in r[1:6])
        if (
            opened % ms == 0
            and closed == opened + ms - 1
            and closed < end_ms
            and min(o, h, lo, c) > 0
            and v >= 0
            and lo <= min(o, c)
            and h >= max(o, c)
        ):
            found[opened] = (o, h, lo, c, v)
    if not found:
        return empty_bars(tf)
    times = sorted(found)
    a = np.array([found[t] for t in times], dtype=np.float64)
    return Bars(tf, np.array(times, dtype=np.int64), a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4])


def join(old: Bars, new: Bars, keep_from: int) -> Bars:
    """Old and new candles together, the new ones winning, without those opened before ``keep_from``."""
    times = np.concatenate([new.open_time, old.open_time])
    unique, first = np.unique(times, return_index=True)
    keep = unique >= keep_from
    cols = (
        np.concatenate([getattr(new, k), getattr(old, k)])[first][keep]
        for k in ("open", "high", "low", "close", "volume")
    )
    return Bars(old.timeframe, unique[keep], *cols)


# ------------------------------------------------------------------------------------ which coins count
LEVERAGED = re.compile(r"(.+)(UP|DOWN|BULL|BEAR)")


def tradable(symbols: Iterable[str], excluded_bases: Iterable[str]) -> list[str]:
    """USDT pairs without stablecoins, dated contracts and leveraged tokens (BTCUP, but not JUP)."""
    pairs = {s for s in symbols if s.endswith(QUOTE) and "_" not in s and len(s) > len(QUOTE)}
    bases = {s.removesuffix(QUOTE) for s in pairs}
    excluded = {b.upper() for b in excluded_bases}
    out = []
    for base in sorted(bases):
        m = LEVERAGED.fullmatch(base)
        if base in excluded or (m is not None and m.group(1) in bases):
            continue
        out.append(base + QUOTE)
    return out


def month_starts(start: int, end: int) -> list[int]:
    """First moment of every month that overlaps [start, end), in ms."""
    d = ms_to_datetime(start).date().replace(day=1)
    out = []
    while (at := int(datetime(d.year, d.month, 1, tzinfo=UTC).timestamp() * 1000)) < end:
        out.append(at)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


Span = tuple[int, int]


Place = tuple[int, int, int]  # from, until, and the coin's place by volume in that month (1 = most traded)


def places(
    daily: dict[str, Bars], start: int, end: int, *, size: int, min_volume: float, min_days: int
) -> dict[str, list[Place]]:
    """Every month's most liquid ``size`` coins with their place, judged at the start of the month from the
    days before it. A coin that is delisted later stays in for the months it was popular."""
    out: dict[str, list[Place]] = {}
    months = month_starts(start, end)
    for i, month in enumerate(months):
        until = months[i + 1] if i + 1 < len(months) else end
        ranked: list[tuple[float, str]] = []
        for symbol, b in daily.items():
            n = int(np.searchsorted(b.open_time, month))
            if n < max(min_days, RANK_DAYS) or b.open_time[n - 1] < month - 2 * DAY_MS:
                continue  # too young, or no longer trading at the time
            close, volume = b.close[n - RANK_DAYS : n], b.volume[n - RANK_DAYS : n]
            traded = float(np.mean(close * volume))
            if traded < min_volume or float(np.std(np.diff(np.log(close)))) < STABLE_MOVE:
                continue
            ranked.append((traded, symbol))
        for place, (_v, symbol) in enumerate(sorted(ranked, reverse=True)[:size], start=1):
            out.setdefault(symbol, []).append((max(month, start), until, place))
    return out


def largest(found: dict[str, list[Place]], size: int) -> dict[str, list[Span]]:
    """The periods in which each coin was among the ``size`` most traded."""
    out: dict[str, list[Span]] = {}
    for symbol, rows in found.items():
        spans: list[Span] = []
        for a, b, place in rows:
            if place > size:
                continue
            if spans and spans[-1][1] == a:
                spans[-1] = (spans[-1][0], b)
            else:
                spans.append((a, b))
        if spans:
            out[symbol] = spans
    return out


def memberships(
    daily: dict[str, Bars], start: int, end: int, *, size: int, min_volume: float, min_days: int
) -> dict[str, list[Span]]:
    """The periods in which each coin belonged to the most liquid ``size``."""
    found = places(daily, start, end, size=size, min_volume=min_volume, min_days=min_days)
    return largest(found, size)


# --------------------------------------------------------------------------------------------- archive
class ArchiveListing:
    """What the archive holds. Its bucket lists names, including those of delisted pairs."""

    def __init__(self, url: str, client: httpx.Client | None = None) -> None:
        self.url = url.rstrip("/")
        self._client = client or httpx.Client(timeout=30.0)
        self._own = client is None

    def close(self) -> None:
        if self._own:
            self._client.close()

    def _pages(self, prefix: str) -> list[ET.Element]:
        pages: list[ET.Element] = []
        marker = ""
        while True:
            r = self._client.get(self.url, params={"delimiter": "/", "prefix": prefix, "marker": marker})
            r.raise_for_status()
            if b"<!DOCTYPE" in r.content or b"<!ENTITY" in r.content:
                raise ArchiveError("unexpected answer from the archive listing")
            root = ET.fromstring(r.content)  # noqa: S314 - no DTD, checked above
            for el in root.iter():
                el.tag = el.tag.rpartition("}")[2]
            pages.append(root)
            following = root.findtext("NextMarker") or ""
            if root.findtext("IsTruncated") != "true" or not following or following == marker:
                return pages
            marker = following

    @staticmethod
    def _folder(market: str, kind: str) -> str:
        place = "futures/um" if market == "futures" else "spot"
        return f"data/{place}/monthly/{kind}/"

    def symbols(self, market: str) -> list[str]:
        folder = self._folder(market, "klines")
        return [
            (el.text or "").removeprefix(folder).strip("/")
            for page in self._pages(folder)
            for el in page.iterfind("CommonPrefixes/Prefix")
        ]

    def files(self, market: str, symbol: str, interval: str) -> list[ArchiveFile]:
        """Published monthly files of one series, oldest first."""
        kind = "fundingRate" if interval == "fundingRate" else "klines"
        folder = self._folder(market, kind) + f"{symbol}/"
        if kind == "klines":
            folder += f"{interval}/"
        out = []
        for page in self._pages(folder):
            for el in page.iterfind("Contents/Key"):
                m = re.search(r"-(\d{4}-\d{2})\.zip$", el.text or "")
                if m:
                    out.append(ArchiveFile(symbol, interval, "monthly", m.group(1), market))
        return sorted(out, key=lambda f: f.period)


# --------------------------------------------------------------------------------------------- history
@dataclass
class Collected:
    market: str
    start: int
    end: int
    spans: dict[str, list[Span]]
    delisted: list[str] = field(default_factory=list)  # of the coins that counted
    delisted_known: bool = True  # False: the archive's list was unavailable, results lean to survivors
    skipped: dict[str, str] = field(default_factory=dict)
    places: dict[str, list[Place]] = field(default_factory=dict)  # of the same coins, month by month


Progress = Callable[[str], None]


class History:
    """Downloads and caches what training needs for one market."""

    def __init__(
        self,
        settings: Settings,
        *,
        spot: BinanceRestClient | None = None,
        futures: FuturesClient | None = None,
        archive: BinanceArchive | None = None,
        listing: ArchiveListing | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        progress: Progress = lambda _t: None,
        folder: Path | None = None,
    ) -> None:
        """``folder`` keeps this history and its archive files apart from the weekly one, whose cache holds a
        single stretch of hours per coin. What that one happens to have is read, never written."""
        self.settings = settings
        weekly = Path(settings.data_dir) / "forecast"
        self.cache = HistoryCache((folder or weekly) / "history")
        self.weekly = HistoryCache(weekly / "history") if folder is not None else None
        self.spot = spot or BinanceRestClient(
            settings.binance_rest_base_url,
            WeightLimiter(SPOT_WEIGHT_PER_MINUTE),
            timeout_s=settings.binance_request_timeout_seconds,
            max_retries=settings.binance_max_retries,
        )
        self.futures = futures or FuturesClient(
            settings.binance_futures_base_url,
            client=httpx.AsyncClient(timeout=20.0),
            limiter=WeightLimiter(FUTURES_WEIGHT_PER_MINUTE),
        )
        self.archive = archive or BinanceArchive(
            settings.binance_archive_base_url, folder or settings.data_dir
        )
        self.listing = listing or ArchiveListing(settings.binance_archive_listing_url)
        self._funding_calls = WeightLimiter(FUNDING_CALLS_PER_MINUTE)
        self._sleep = sleep
        self.progress = progress

    async def aclose(self) -> None:
        await self.spot.aclose()
        if self.futures.client is not None:
            await self.futures.client.aclose()
        self.archive.close()
        self.listing.close()

    # ----------------------------------------------------------------------------------- one series
    async def _patiently[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Futures requests with a pause after a rate limit or a hiccup (the Spot client does this itself)."""
        for attempt in range(ATTEMPTS):
            try:
                return await call()
            except FuturesError as exc:
                text = str(exc)
                if "451" in text:
                    raise RestrictedError(text) from exc
                if "HTTP 4" in text and "429" not in text and "418" not in text:
                    raise
                if attempt == ATTEMPTS - 1:
                    raise
                await self._sleep(RATE_LIMIT_WAIT_S if "rate limit" in text else 2.0 * 2**attempt)
        raise AssertionError("unreachable")

    async def _page(self, market: str, symbol: str, tf: Timeframe, cursor: int, end: int) -> list[list[Any]]:
        if market == "futures":
            return await self._patiently(
                lambda: self.futures.kline_rows(symbol, tf, cursor, end, FUTURES_PAGE)
            )
        try:
            return await self.spot.kline_rows(symbol, tf, start_ms=cursor, end_ms=end, limit=SPOT_PAGE)
        except (BinanceRestrictedLocationError, BinanceBannedError) as exc:
            raise RestrictedError(str(exc)) from exc

    async def _live_bars(self, market: str, symbol: str, tf: Timeframe, start: int, end: int) -> Bars:
        """Candles of a trading pair with open time in [start, end), from the cache and the API. Daily candles
        from before ``start`` stay in the cache: the test of the long-term mode goes back further."""
        have = self.cache.bars(market, symbol, tf)
        old, asked_from, asked_to = have if have is not None else (empty_bars(tf), end, end)
        if have is None or asked_from > start:
            old, asked_from, cursor = empty_bars(tf), start, start
        elif asked_to >= end:
            return join(old.until(end - 1), empty_bars(tf), start)
        else:
            cursor = int(old.open_time[-1]) + tf.milliseconds if len(old) else asked_to
        page = FUTURES_PAGE if market == "futures" else SPOT_PAGE
        first = min(asked_from, start) if tf is Timeframe.D1 else start
        bars = join(old, empty_bars(tf), first)
        while cursor < end:
            batch = await self._page(market, symbol, tf, cursor, end - 1)
            bars = join(bars, parse_rows(tf, batch, end), first)  # page by page: text rows take much memory
            if len(batch) < page:
                break
            following = int(batch[-1][0]) + tf.milliseconds
            if following <= cursor:
                break
            cursor = following
        self.cache.put_bars(market, symbol, bars, first, end)
        return join(bars, empty_bars(tf), start)

    def _archived(self, market: str, symbol: str, interval: str, start: int, end: int) -> list[ArchiveFile]:
        first, last = ms_to_datetime(start).strftime("%Y-%m"), ms_to_datetime(end - 1).strftime("%Y-%m")
        return [f for f in self.listing.files(market, symbol, interval) if first <= f.period <= last]

    def _dead_bars(self, market: str, symbol: str, tf: Timeframe, start: int, end: int) -> Bars:
        """Candles of a delisted pair, from the archive's monthly files."""
        have = self.cache.bars(market, symbol, tf)
        if have is not None and have[1] <= start:
            old, _from, asked_to = have
            last = int(old.open_time[-1]) if len(old) else 0
            if asked_to >= end or asked_to - last > FINAL_AFTER_MS:
                return join(old.until(end - 1), empty_bars(tf), start)
        first = min(have[1], start) if have is not None and tf is Timeframe.D1 else start
        files = self._archived(market, symbol, tf.value, first, end)
        days = ms_to_datetime(first).date(), ms_to_datetime(end - 1).date()
        bars = empty_bars(tf)
        if files:
            bars, _report = self.archive.load(symbol, tf, *days, market=market, files=files)
        self.cache.put_bars(market, symbol, bars, first, end)
        return join(bars.until(end - 1), empty_bars(tf), start)

    async def bars(self, market: str, symbol: str, tf: Timeframe, start: int, end: int, dead: bool) -> Bars:
        if self.weekly is not None:
            have = await asyncio.to_thread(self.weekly.bars, market, symbol, tf)
            if have is not None and have[1] <= start and have[2] >= end:
                return join(have[0].until(end - 1), empty_bars(tf), start)
        if dead:
            return await asyncio.to_thread(self._dead_bars, market, symbol, tf, start, end)
        return await self._live_bars(market, symbol, tf, start, end)

    async def funding(self, symbol: str, start: int, end: int, dead: bool) -> Funding:
        """Settled funding rates in [start, end)."""
        have = self.cache.read("futures", symbol, "funding")
        times, rates = np.array([], dtype=np.int64), np.array([], dtype=np.float64)
        cursor = start
        if have is not None and have[1] <= start:
            data, _from, asked_to = have
            times, rates = data["time"], data["rate"]
            last = int(times[-1]) if len(times) else 0
            if asked_to >= end or (dead and asked_to - last > FINAL_AFTER_MS):
                keep = times < end
                return Funding(times[keep], rates[keep])
            cursor = last + 1 if len(times) else start
        if dead:
            files = await asyncio.to_thread(self._archived, "futures", symbol, "fundingRate", start, end)
            days = ms_to_datetime(start).date(), ms_to_datetime(end - 1).date()
            if files:
                times, rates, _report = await asyncio.to_thread(
                    lambda: self.archive.load_funding(symbol, *days, files=files)
                )
        else:
            found = dict(zip(times.tolist(), rates.tolist(), strict=True))
            while cursor < end:
                await self._funding_calls.acquire(1)
                batch = await self._patiently(
                    lambda at=cursor: self.futures.funding_history(symbol, at, end - 1)  # type: ignore[misc]
                )
                found |= {f.time: f.rate for f in batch}
                if len(batch) < FUNDING_PAGE:
                    break
                cursor = batch[-1].time + 1
            times = np.array(sorted(found), dtype=np.int64)
            rates = np.array([found[t] for t in times.tolist()], dtype=np.float64)
        keep = (times >= start) & (times < end)
        times, rates = times[keep], rates[keep]
        self.cache.write("futures", symbol, "funding", {"time": times, "rate": rates}, start, end)
        return Funding(times, rates)

    # ----------------------------------------------------------------------------------- the market
    async def _names(self, market: str) -> tuple[list[str], list[str], bool]:
        """(trading, delisted, whether the delisted ones are known)."""
        excluded = self.settings.universe_excluded_base_assets
        never: set[str] = set(self.settings.universe_excluded_symbols)
        if market == "futures":
            listed = await self._patiently(self.futures.listed)
            live = {s for s, (kind, status) in listed.items() if (kind, status) == ("PERPETUAL", "TRADING")}
            never |= {s for s, (kind, _status) in listed.items() if kind != "PERPETUAL"}
        else:
            try:
                infos, _limit = await self.spot.exchange_info()
            except BinanceRestrictedLocationError as exc:
                raise RestrictedError(str(exc)) from exc
            live = {s.symbol for s in infos if s.status == "TRADING" and s.is_spot_trading_allowed}
        known = True
        archived: list[str] = []
        try:
            archived = await asyncio.to_thread(self.listing.symbols, market)
        except (httpx.HTTPError, ET.ParseError, ArchiveError) as exc:
            log.warning("history.archive_listing_failed", extra=ctx(error=f"{type(exc).__name__}: {exc}"))
        if not archived:
            known = False
        names = [s for s in tradable({*live, *archived}, excluded) if s not in never]
        return [s for s in names if s in live], [s for s in names if s not in live], known

    async def each(
        self, label: str, symbols: list[str], work: Callable[[str], Awaitable[None]], width: int
    ) -> dict[str, str]:
        """Run ``work`` for every symbol, a few at a time. Returns the ones that failed."""
        failed: dict[str, str] = {}
        gate = asyncio.Semaphore(width)
        done = 0

        async def one(symbol: str) -> None:
            nonlocal done
            async with gate:
                try:
                    await work(symbol)
                except RestrictedError:
                    raise
                except (
                    BinanceRequestError,
                    BinanceError,
                    FuturesError,
                    ArchiveError,
                    httpx.HTTPError,
                    ET.ParseError,
                ) as exc:
                    failed[symbol] = f"{type(exc).__name__}: {exc}"[:200]
                done += 1
                if done % 10 == 0 or done == len(symbols):
                    self.progress(f"{label} {done}/{len(symbols)}")

        try:
            async with asyncio.TaskGroup() as group:
                for s in symbols:
                    group.create_task(one(s))
        except ExceptionGroup as many:
            raise many.exceptions[0] from None
        return failed

    async def collect(self, market: str, start: int, end: int, daily_from: int) -> Collected:
        """Decide which coins counted when, from daily candles of every pair since ``daily_from``."""
        self.progress("daftar koin")
        live, dead, known = await self._names(market)
        daily: dict[str, Bars] = {}

        async def load(symbol: str) -> None:
            bars = await self.bars(market, symbol, Timeframe.D1, daily_from, end, symbol in gone)
            if len(bars):
                daily[symbol] = bars

        gone = set(dead)
        failed = await self.each("candle harian", live, load, 4)
        if len(failed) > MAX_FAILED_SHARE * len(live):
            raise HistoryError(
                f"{len(failed)} dari {len(live)} koin gagal diunduh: {next(iter(failed.values()))}"
            )
        failed_dead = await self.each("candle harian koin delisting", dead, load, ARCHIVE_THREADS)
        if dead and len(failed_dead) > MAX_FAILED_SHARE * len(dead):
            known = False
        s = self.settings
        spot = market == "spot"
        ranked = places(
            daily,
            start,
            end,
            size=s.universe_size if spot else s.futures_universe_size,
            min_volume=s.universe_min_quote_volume if spot else s.futures_min_quote_volume,
            min_days=s.universe_min_history_days if spot else s.futures_min_history_days,
        )
        spans = largest(ranked, len(daily))
        return Collected(
            market, start, end, spans, sorted(gone & set(spans)), known, failed | failed_dead, ranked
        )


def in_spans(refs: I64, spans: list[Span]) -> np.ndarray[Any, np.dtype[np.bool_]]:
    mask = np.zeros(len(refs), dtype=bool)
    for a, b in spans:
        mask |= (refs >= a) & (refs < b)
    return mask


__all__ = [
    "BTC",
    "ArchiveListing",
    "Collected",
    "History",
    "HistoryCache",
    "HistoryError",
    "RestrictedError",
    "in_spans",
    "join",
    "largest",
    "memberships",
    "parse_rows",
    "places",
    "tradable",
]
