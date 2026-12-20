"""Archive loader against a fake data.binance.vision (httpx.MockTransport)."""

import hashlib
import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from valtrixo.backtest.archive import (
    ArchiveError,
    ArchiveFile,
    BinanceArchive,
    ChecksumMismatchError,
    files_for,
    fingerprint,
    parse_kline_csv,
)
from valtrixo.core.timeframes import Timeframe

M15 = 15 * 60_000
HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,"
    "taker_buy_volume,taker_buy_quote_volume,ignore"
)


def ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp() * 1000)


def csv_rows(start_ms: int, n: int, *, micro: bool = False, skip: frozenset[int] = frozenset()) -> str:
    lines = []
    for i in range(n):
        if i in skip:
            continue
        ot = start_ms + i * M15
        ct = ot + M15 - 1
        if micro:
            ot, ct = ot * 1000, ct * 1000 + 999
        p = 100 + i * 0.1
        lines.append(f"{ot},{p},{p + 1},{p - 1},{p + 0.5},10,{ct},1000,5,4,400,0")
    return "\n".join(lines) + "\n"


def zipped(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name.replace(".zip", ".csv"), text)
    return buf.getvalue()


class FakeArchive:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.bad_checksum: set[str] = set()

    def add(self, f: ArchiveFile, text: str) -> None:
        self.files["/" + f.rel_path] = zipped(f.name, text)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path.endswith(".CHECKSUM"):
            body = self.files.get(path[: -len(".CHECKSUM")])
            if body is None:
                return httpx.Response(404)
            digest = (
                "0" * 64
                if path[: -len(".CHECKSUM")] in self.bad_checksum
                else hashlib.sha256(body).hexdigest()
            )
            return httpx.Response(200, text=f"{digest}  {path.rsplit('/', 1)[-1][:-9]}\n")
        body = self.files.get(path)
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)


@pytest.fixture
def fake(tmp_path: Path) -> tuple[FakeArchive, BinanceArchive]:
    f = FakeArchive()
    client = httpx.Client(transport=httpx.MockTransport(f.handler))
    return f, BinanceArchive("https://data.binance.vision", tmp_path, client=client)


def test_files_for_uses_monthly_then_daily() -> None:
    files = files_for("BTCUSDT", "15m", date(2024, 10, 15), date(2024, 12, 31), today=date(2024, 12, 4))
    kinds = [(f.kind, f.period) for f in files]
    assert kinds[0] == ("monthly", "2024-10")
    assert ("daily", "2024-11-01") in kinds and ("daily", "2024-12-03") in kinds
    assert ("daily", "2024-12-04") not in kinds  # today is not published yet
    assert files[0].rel_path == "data/spot/monthly/klines/BTCUSDT/15m/BTCUSDT-15m-2024-10.zip"


def test_parse_handles_header_and_no_header() -> None:
    body = csv_rows(ms(date(2024, 1, 1)), 2)
    assert len(parse_kline_csv(body)) == 2
    assert len(parse_kline_csv(HEADER + "\n" + body)) == 2


def test_load_verifies_normalises_and_reports_gaps(fake: tuple[FakeArchive, BinanceArchive]) -> None:
    srv, archive = fake
    jan = ArchiveFile("ETHUSDT", "15m", "monthly", "2024-12")
    feb = ArchiveFile("ETHUSDT", "15m", "monthly", "2025-01")
    srv.add(jan, HEADER + "\n" + csv_rows(ms(date(2024, 12, 1)), 31 * 96))
    srv.add(feb, csv_rows(ms(date(2025, 1, 1)), 31 * 96, micro=True, skip=frozenset({10, 11, 12})))
    bars, report = archive.load(
        "ETHUSDT", Timeframe.M15, date(2024, 12, 1), date(2025, 1, 31), today=date(2025, 6, 1)
    )
    assert report.files_used == 2 and report.files_missing == []
    assert len(bars) == 62 * 96 - 3
    assert bars.open_time[31 * 96] == ms(date(2025, 1, 1))  # microseconds converted to ms
    assert report.missing_bars == 3 and report.gaps == [
        (ms(date(2025, 1, 1)) + 10 * M15, ms(date(2025, 1, 1)) + 12 * M15)
    ]
    assert report.rows_rejected == 0
    # Second load comes from the verified cache without any network request.
    before = len(srv.requests)
    archive.load("ETHUSDT", Timeframe.M15, date(2024, 12, 1), date(2025, 1, 31), today=date(2025, 6, 1))
    assert len(srv.requests) == before
    assert len(fingerprint([report])) == 64


def test_checksum_mismatch_is_an_error(fake: tuple[FakeArchive, BinanceArchive]) -> None:
    srv, archive = fake
    f = ArchiveFile("BTCUSDT", "15m", "monthly", "2024-03")
    srv.add(f, csv_rows(ms(date(2024, 3, 1)), 10))
    srv.bad_checksum.add("/" + f.rel_path)
    with pytest.raises(ChecksumMismatchError):
        archive.fetch(f)


def test_missing_files_and_bad_rows_are_reported(fake: tuple[FakeArchive, BinanceArchive]) -> None:
    srv, archive = fake
    f = ArchiveFile("SOLUSDT", "15m", "monthly", "2024-05")
    good = csv_rows(ms(date(2024, 5, 1)), 3)
    t = ms(date(2024, 5, 1)) + 7  # misaligned open time
    bad = f"{t},1,2,0.5,1.5,1,{t + M15 - 1},0,0,0,0,0\n"
    srv.add(f, good + bad + "x,y\n")
    bars, report = archive.load(
        "SOLUSDT", Timeframe.M15, date(2024, 4, 1), date(2024, 5, 31), today=date(2025, 1, 1)
    )
    assert report.files_missing == ["SOLUSDT-15m-2024-04.zip"]
    assert len(bars) == 3 and report.rows_rejected == 2


def test_restricted_location_raises(tmp_path: Path) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(451)))
    with pytest.raises(ArchiveError, match="451"):
        BinanceArchive("https://data.binance.vision", tmp_path, client=client).fetch(
            ArchiveFile("BTCUSDT", "15m", "monthly", "2024-01")
        )
