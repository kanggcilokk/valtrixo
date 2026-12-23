"""Training history: which coins count when, delisted ones included, and downloads that resume."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from tests.unit.test_archive import FakeArchive
from valtrixo.backtest.archive import ArchiveFile, BinanceArchive
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.forecast import history as hs
from valtrixo.market.binance_futures import FuturesClient
from valtrixo.market.binance_rest import BinanceRestClient
from valtrixo.market.rate_limit import WeightLimiter
from valtrixo.signals.bars import Bars


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


def daily(start: str, end: str, volume: float, *, seed: int = 0, move: float = 0.03) -> Bars:
    t = np.arange(at(start), at(end), DAY_MS, dtype=np.int64)
    close = 10 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, move, len(t))))
    return Bars(Timeframe.D1, t, close, close * 1.01, close * 0.99, close, volume / close)


def test_names_without_stablecoins_dated_contracts_and_leveraged_tokens() -> None:
    names = ["BTCUSDT", "BTCUPUSDT", "BTCDOWNUSDT", "JUPUSDT", "SYRUPUSDT", "USDCUSDT", "ETHBTC", "USDT"]
    names += ["ETHUSDT", "ETHBULLUSDT", "BTCUSDT_260327", "1000PEPEUSDT"]
    assert hs.tradable(names, ["usdc"]) == ["1000PEPEUSDT", "BTCUSDT", "ETHUSDT", "JUPUSDT", "SYRUPUSDT"]


def test_membership_follows_the_volumes_of_the_time() -> None:
    """The coin that died is in the training data for the months it was popular; today's star is not there
    before it was one."""
    star = daily("2024-01-01", "2025-07-01", 5e6, seed=1)
    star = Bars(
        star.timeframe,
        star.open_time,
        star.open,
        star.high,
        star.low,
        star.close,
        np.where(star.open_time >= at("2025-05-10"), star.volume * 100, star.volume),
    )
    coins = {
        "OLDUSDT": daily("2024-01-01", "2025-07-01", 9e7, seed=2),
        "DEADUSDT": daily("2024-01-01", "2025-04-12", 8e7, seed=3),
        "STARUSDT": star,
        "NEWUSDT": daily("2025-01-15", "2025-07-01", 9e8, seed=4),
        "PEGUSDT": daily("2024-01-01", "2025-07-01", 9e9, seed=5, move=0.0001),
        "THINUSDT": daily("2024-01-01", "2025-07-01", 1e5, seed=6),
    }
    spans = hs.memberships(coins, at("2025-02-10"), at("2025-07-01"), size=2, min_volume=1e6, min_days=120)
    assert spans["OLDUSDT"][0][0] == at("2025-02-10")
    assert spans["DEADUSDT"] == [(at("2025-02-10"), at("2025-05-01"))]  # April was its last month
    assert spans["NEWUSDT"] == [(at("2025-06-01"), at("2025-07-01"))]  # old enough only then
    # second in May because DEAD is gone; its own surge of 10 May counts from June, when NEW joins it
    assert spans["STARUSDT"] == [(at("2025-05-01"), at("2025-07-01"))]
    assert "PEGUSDT" not in spans and "THINUSDT" not in spans
    refs = np.array([at("2025-04-30"), at("2025-05-01")])
    assert hs.in_spans(refs, spans["DEADUSDT"]).tolist() == [True, False]


def test_membership_does_not_look_ahead() -> None:
    coins = {f"C{i}USDT": daily("2024-01-01", "2025-07-01", 1e7 * (i + 1), seed=i) for i in range(6)}
    args = {"size": 3, "min_volume": 1e6, "min_days": 100}
    before = hs.memberships(coins, at("2025-01-01"), at("2025-04-01"), **args)

    def spoil(b: Bars) -> Bars:
        v = np.where(b.open_time >= at("2025-03-01"), b.volume[::-1] * 50, b.volume)
        return Bars(b.timeframe, b.open_time, b.open, b.high, b.low, b.close, v)

    assert (
        hs.memberships({s: spoil(b) for s, b in coins.items()}, at("2025-01-01"), at("2025-04-01"), **args)
        == before
    )


def test_the_largest_coins_are_those_of_each_month() -> None:
    """A coin counts as large only in the months after it traded most, also when it was large before."""
    coins = {f"C{i}USDT": daily("2024-01-01", "2025-07-01", 1e7 * (i + 1), seed=i) for i in range(4)}
    b = coins["C0USDT"]
    surge = np.where((b.open_time >= at("2025-02-01")) & (b.open_time < at("2025-03-01")), 100, 1)
    coins["C0USDT"] = Bars(b.timeframe, b.open_time, b.open, b.high, b.low, b.close, b.volume * surge)
    a, z = at("2025-01-10"), at("2025-06-01")
    found = hs.places(coins, a, z, size=4, min_volume=1e6, min_days=100)
    assert [p for _a, _b, p in found["C0USDT"]] == [4, 4, 1, 4, 4]  # January to May
    assert [p for _a, _b, p in found["C3USDT"]] == [1, 1, 2, 1, 1]
    assert hs.largest(found, 1) == {
        "C3USDT": [(a, at("2025-03-01")), (at("2025-04-01"), z)],
        "C0USDT": [(at("2025-03-01"), at("2025-04-01"))],
    }
    assert hs.largest(found, 4) == {s: [(a, z)] for s in coins}
    assert hs.largest(found, 4) == hs.memberships(coins, a, z, size=4, min_volume=1e6, min_days=100)


def test_rows_are_checked() -> None:
    def row(i: int, **bad: Any) -> list[Any]:
        t = i * HOUR_MS
        r = [t, "10", "11", "9", "10.5", "3", t + HOUR_MS - 1, "0", 1, "0", "0", "0"]
        for k, v in bad.items():
            r[int(k[1:])] = v
        return r

    rows = [row(0), row(1, c2="9.5"), row(2, c4="0"), row(3, c0=3 * HOUR_MS + 5), row(4), row(5), row(4)]
    got = hs.parse_rows(Timeframe.H1, rows, 6 * HOUR_MS - 1)  # the sixth hour has not closed yet
    assert (got.open_time // HOUR_MS).tolist() == [0, 4]


# ------------------------------------------------------------------------------- downloads and the cache
def price(symbol: str, t: int) -> float:
    return 20 + sum(symbol.encode()) % 7 + float(np.sin(t / DAY_MS))


def kline(symbol: str, t: int, step: int) -> list[Any]:
    p = price(symbol, t)
    return [t, str(p), str(p * 1.02), str(p * 0.98), str(p * 1.001), "5", t + step - 1, "1", 1, "1", "1", "0"]


STEPS = {"1h": HOUR_MS, "1d": DAY_MS}


class FakeExchange:
    """Spot and futures REST endpoints and the archive bucket's listing."""

    def __init__(self, listed_from: dict[str, int]) -> None:
        self.listed_from = listed_from
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.answers: list[int] = []  # status codes to give first
        self.keys: list[str] = []
        self.contracts: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, dict(request.url.params)
        self.calls.append((path, q))
        if self.answers:
            return httpx.Response(self.answers.pop(0), json={"code": -1, "msg": "no"})
        if path.endswith("/klines"):
            step, limit = STEPS[q["interval"]], int(q["limit"])
            first = max(int(q["startTime"]), self.listed_from.get(q["symbol"], 0))
            times = range(-(-first // step) * step, int(q["endTime"]) + 1, step)[:limit]
            return httpx.Response(200, json=[kline(q["symbol"], t, step) for t in times])
        if path.endswith("/fundingRate"):
            every = 8 * HOUR_MS
            first = -(-int(q["startTime"]) // every) * every
            times = range(first, int(q["endTime"]) + 1, every)[: int(q["limit"])]
            return httpx.Response(200, json=[{"fundingTime": t, "fundingRate": "0.0001"} for t in times])
        if path.endswith("/exchangeInfo"):
            return httpx.Response(200, json={"symbols": self.contracts})
        return httpx.Response(404)

    def bucket(self, request: httpx.Request) -> httpx.Response:
        """Two entries per page, like S3 with a small page size."""
        q = request.url.params
        prefix, marker = q["prefix"], q["marker"]
        found: list[tuple[str, bool]] = []
        for key in sorted(self.keys):
            if key.startswith(prefix):
                head, slash, _rest = key[len(prefix) :].partition("/")
                entry = (prefix + head + slash, bool(slash))
                if entry not in found:
                    found.append(entry)
        left = [e for e in found if e[0] > marker]
        body = "".join(
            f"<CommonPrefixes><Prefix>{n}</Prefix></CommonPrefixes>"
            if folder
            else f"<Contents><Key>{n}</Key></Contents>"
            for n, folder in left[:2]
        )
        more = len(left) > 2
        tail = f"<NextMarker>{left[1][0]}</NextMarker>" if more else ""
        return httpx.Response(
            200,
            text='<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>{tail}{body}</ListBucketResult>",
        )


@pytest.fixture
def exchange() -> FakeExchange:
    return FakeExchange({})


@pytest.fixture
def archive_files() -> FakeArchive:
    return FakeArchive()


Factory = Callable[..., hs.History]


@pytest.fixture
def history(exchange: FakeExchange, archive_files: FakeArchive, tmp_path: Path) -> Factory:
    async def no_wait(_s: float) -> None:
        return None

    def make(**kw: Any) -> hs.History:
        settings = Settings(_env_file=None, VALTRIXO_DATA_DIR=str(tmp_path))  # type: ignore[call-arg]
        api = httpx.MockTransport(exchange.handler)
        return hs.History(
            settings,
            spot=BinanceRestClient("https://spot.test", WeightLimiter(10**6), transport=api, sleep=no_wait),
            futures=FuturesClient("https://fut.test", client=httpx.AsyncClient(transport=api)),
            archive=BinanceArchive(
                "https://a.test", tmp_path, httpx.Client(transport=httpx.MockTransport(archive_files.handler))
            ),
            listing=hs.ArchiveListing(
                "https://s3.test/bucket", httpx.Client(transport=httpx.MockTransport(exchange.bucket))
            ),
            sleep=no_wait,
            **kw,
        )

    return make


@pytest.mark.parametrize("market", ["spot", "futures"])
async def test_a_second_run_downloads_only_what_is_new(
    history: Factory, exchange: FakeExchange, market: str
) -> None:
    start, end = at("2025-01-01"), at("2025-04-01")
    exchange.listed_from["AAAUSDT"] = at("2025-01-20")
    first = await history().bars(market, "AAAUSDT", Timeframe.H1, start, end, False)
    assert len(first) == (end - at("2025-01-20")) // HOUR_MS
    assert np.all(np.diff(first.open_time) == HOUR_MS)
    pages = len(exchange.calls)
    assert pages >= 2

    exchange.calls.clear()
    again = await history().bars(market, "AAAUSDT", Timeframe.H1, start, end, False)
    assert not exchange.calls
    np.testing.assert_array_equal(again.close, first.close)

    later = end + 7 * DAY_MS
    more = await history().bars(market, "AAAUSDT", Timeframe.H1, start + 30 * DAY_MS, later, False)
    assert len(exchange.calls) == 1
    assert int(exchange.calls[0][1]["startTime"]) == end
    assert more.open_time[0] == start + 30 * DAY_MS and more.open_time[-1] == later - HOUR_MS
    assert np.all(np.diff(more.open_time) == HOUR_MS)


async def test_daily_candles_of_earlier_years_stay_in_the_cache(
    history: Factory, exchange: FakeExchange, archive_files: FakeArchive
) -> None:
    """The weeks mode reads daily candles from 2018, the weekly training only the last years. Neither may make
    the other download everything again."""
    old, start, end = at("2020-01-01"), at("2025-01-01"), at("2025-04-01")
    week = 7 * DAY_MS
    await history().bars("spot", "AAAUSDT", Timeframe.D1, old, end, False)
    exchange.calls.clear()
    short = await history().bars("spot", "AAAUSDT", Timeframe.D1, start, end + week, False)
    assert short.open_time[0] == start and len(exchange.calls) == 1  # one page with the new week
    exchange.calls.clear()
    full = await history().bars("spot", "AAAUSDT", Timeframe.D1, old, end + week, False)
    assert full.open_time[0] == old and full.open_time[-1] == end + week - DAY_MS and not exchange.calls
    assert np.all(np.diff(full.open_time) == DAY_MS)

    for month in ("2024-12", "2025-01", "2025-02", "2025-03"):
        f = ArchiveFile("GONEUSDT", "1d", "monthly", month)
        publish(archive_files, exchange, f, month_csv("GONEUSDT", month, DAY_MS))
    early = at("2024-12-01")
    await history().bars("spot", "GONEUSDT", Timeframe.D1, early, end, True)
    late = await history().bars("spot", "GONEUSDT", Timeframe.D1, start, end + week, True)
    assert late.open_time[0] == start
    archive_files.requests.clear()
    whole = await history().bars("spot", "GONEUSDT", Timeframe.D1, early, end + week, True)
    assert whole.open_time[0] == early and len(whole) == 121 and not archive_files.requests


async def test_a_history_kept_apart_leaves_the_weekly_one_alone(
    history: Factory, exchange: FakeExchange, tmp_path: Path
) -> None:
    old, start, end = at("2024-01-01"), at("2025-01-01"), at("2025-04-01")
    weekly = history()
    await weekly.bars("spot", "AAAUSDT", Timeframe.D1, old, end, False)
    await weekly.bars("spot", "AAAUSDT", Timeframe.H1, start, end, False)
    before = {p: p.read_bytes() for p in (tmp_path / "forecast" / "history").rglob("*.npz")}
    exchange.calls.clear()

    apart = history(folder=tmp_path / "forecast" / "older")
    days = await apart.bars("spot", "AAAUSDT", Timeframe.D1, old + 30 * DAY_MS, start, False)
    assert not exchange.calls  # the weekly history has these days
    assert days.open_time[0] == old + 30 * DAY_MS and days.open_time[-1] == start - DAY_MS
    hours = await apart.bars("spot", "AAAUSDT", Timeframe.H1, old, start, False)
    assert exchange.calls and hours.open_time[0] == old and hours.open_time[-1] == start - HOUR_MS
    assert {p: p.read_bytes() for p in before} == before
    assert (tmp_path / "forecast" / "older" / "history" / "spot" / "1h" / "AAAUSDT.npz").exists()


async def test_futures_requests_wait_out_a_rate_limit_but_not_a_refused_location(
    history: Factory, exchange: FakeExchange
) -> None:
    span = at("2025-01-01"), at("2025-01-05")
    exchange.answers = [429, 503]
    bars = await history().bars("futures", "AAAUSDT", Timeframe.H1, *span, False)
    assert len(bars) == 96
    exchange.answers = [451]
    with pytest.raises(hs.RestrictedError):
        await history().bars("futures", "BBBUSDT", Timeframe.H1, *span, False)
    exchange.answers = [451]
    with pytest.raises(hs.RestrictedError):
        await history().bars("spot", "BBBUSDT", Timeframe.H1, *span, False)


def publish(files: FakeArchive, exchange: FakeExchange, f: ArchiveFile, text: str) -> None:
    files.add(f, text)
    exchange.keys += [f.rel_path, f.rel_path + ".CHECKSUM"]


def month_csv(symbol: str, month: str, step: int, until: int | None = None) -> str:
    start = at(f"{month}-01")
    year, m = int(month[:4]), int(month[5:])
    end = until or at(f"{year + m // 12}-{m % 12 + 1:02d}-01")
    return "\n".join(",".join(str(v) for v in kline(symbol, t, step)) for t in range(start, end, step)) + "\n"


async def test_a_delisted_coin_comes_from_the_archive(
    history: Factory, exchange: FakeExchange, archive_files: FakeArchive
) -> None:
    died = at("2025-02-11")
    for month, until in (("2024-12", None), ("2025-01", None), ("2025-02", died)):
        f = ArchiveFile("DEADUSDT", "1d", "monthly", month)
        publish(archive_files, exchange, f, month_csv("DEADUSDT", month, DAY_MS, until))
    for other in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"):  # more names than one listing page
        exchange.keys.append(ArchiveFile(other, "1d", "monthly", "2025-01").rel_path)
    h = history()
    assert h.listing.symbols("spot") == ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "DEADUSDT"]
    assert [f.period for f in h.listing.files("spot", "DEADUSDT", "1d")] == ["2024-12", "2025-01", "2025-02"]

    start, end = at("2025-01-01"), at("2025-06-01")
    bars = await h.bars("spot", "DEADUSDT", Timeframe.D1, start, end, True)
    assert bars.open_time[0] == start and bars.open_time[-1] == died - DAY_MS
    assert not any(p.endswith("2024-12.zip") for p in archive_files.requests)
    # it ended long ago, so it is never looked up again
    archive_files.requests.clear()
    exchange.keys.clear()
    later = await h.bars("spot", "DEADUSDT", Timeframe.D1, start, end + 90 * DAY_MS, True)
    assert not archive_files.requests
    np.testing.assert_array_equal(later.open_time, bars.open_time)


async def test_funding_history(history: Factory, exchange: FakeExchange) -> None:
    start, end = at("2024-01-01"), at("2025-02-01")
    got = await history().funding("AAAUSDT", start, end, False)
    assert len(got.time) == (end - start) // (8 * HOUR_MS)  # more than one page of 1000
    assert len(exchange.calls) == 2
    exchange.calls.clear()
    more = await history().funding("AAAUSDT", start, end + DAY_MS, False)
    assert len(more.time) == len(got.time) + 3 and len(exchange.calls) == 1


async def test_collect_names_the_delisted_and_says_when_they_are_unknown(
    history: Factory, exchange: FakeExchange, archive_files: FakeArchive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hs, "STABLE_MOVE", 0.0)
    exchange.contracts = [
        {"symbol": s, "quoteAsset": "USDT", "contractType": kind, "status": status}
        for s, kind, status in (
            ("AAAUSDT", "PERPETUAL", "TRADING"),
            ("XAUUSDT", "TRADIFI_PERPETUAL", "TRADING"),
            ("GONEUSDT", "PERPETUAL", "SETTLING"),
        )
    ]
    for month in ("2025-01", "2025-02", "2025-03"):
        for symbol in ("GONEUSDT", "XAUUSDT"):
            f = ArchiveFile(symbol, "1d", "monthly", month, "futures")
            publish(archive_files, exchange, f, month_csv(symbol, month, DAY_MS))
    h = history()
    h.settings.futures_min_quote_volume = 0
    start, end = at("2025-03-01"), at("2025-06-01")
    found = await h.collect("futures", start, end, at("2025-01-01"))
    assert set(found.spans) == {"AAAUSDT", "GONEUSDT"}  # the gold contract is not a coin that died
    assert found.delisted == ["GONEUSDT"] and found.delisted_known and not found.skipped
    assert found.spans["GONEUSDT"] == [(start, at("2025-05-01"))]

    exchange.keys.clear()
    blind = await h.collect("futures", start, end, at("2025-01-01"))
    assert not blind.delisted_known


def test_a_damaged_cache_file_is_downloaded_again(tmp_path: Path) -> None:
    cache = hs.HistoryCache(tmp_path)
    b = daily("2025-01-01", "2025-02-01", 1e6)
    cache.put_bars("spot", "AAAUSDT", b, 0, 1)
    got = cache.bars("spot", "AAAUSDT", Timeframe.D1)
    assert got is not None and len(got[0]) == 31
    path = tmp_path / "spot" / "1d" / "AAAUSDT.npz"
    path.write_bytes(path.read_bytes()[:200])
    assert cache.bars("spot", "AAAUSDT", Timeframe.D1) is None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("open_time.npy", b"not an array")
    path.write_bytes(buffer.getvalue())
    assert cache.bars("spot", "AAAUSDT", Timeframe.D1) is None
    with pytest.raises(ValueError, match="unexpected symbol"):
        cache.read("spot", "../../etc", "1d")
