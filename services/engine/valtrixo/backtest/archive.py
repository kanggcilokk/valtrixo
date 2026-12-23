"""Historical Spot klines from Binance's public archive (data.binance.vision).

* Monthly files for complete months, daily files for the most recent month or two (monthly files are
  published a few days after a month ends).
* Every zip is checked against its published SHA-256 ``.CHECKSUM`` before use; a mismatch is an error,
  never silently accepted.
* Spot timestamps are microseconds from 2025-01-01 and milliseconds before; both are normalised to ms.
* Files may or may not start with a header row; both are handled.
* Files are cached on disk under ``<data_dir>/archive`` (not in the database) with a ``.sha256`` sidecar.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.bars import Bars

log = logging.getLogger("valtrixo.archive")

MICROSECOND_THRESHOLD = 10**14  # ms timestamps stay below this until the year 5138


class ArchiveError(RuntimeError):
    pass


class ChecksumMismatchError(ArchiveError):
    pass


@dataclass(frozen=True)
class ArchiveFile:
    symbol: str
    interval: str  # "15m", or "fundingRate" for funding files
    kind: str  # "monthly" | "daily"
    period: str  # "2024-01" or "2024-01-31"
    market: str = "spot"  # "spot" or "futures" (USDT-M)

    @property
    def name(self) -> str:
        return f"{self.symbol}-{self.interval}-{self.period}.zip"

    @property
    def rel_path(self) -> str:
        if self.market == "futures":
            if self.interval == "fundingRate":
                return f"data/futures/um/{self.kind}/fundingRate/{self.symbol}/{self.name}"
            return f"data/futures/um/{self.kind}/klines/{self.symbol}/{self.interval}/{self.name}"
        return f"data/spot/{self.kind}/klines/{self.symbol}/{self.interval}/{self.name}"


@dataclass
class LoadReport:
    symbol: str
    interval: str
    files_used: int = 0
    files_missing: list[str] = field(default_factory=list)
    rows: int = 0
    rows_rejected: int = 0
    duplicates: int = 0
    missing_bars: int = 0
    gaps: list[tuple[int, int]] = field(default_factory=list)  # (first missing open, last missing open)
    checksums: list[str] = field(default_factory=list)


def month_starts(start: date, end: date) -> Iterator[date]:
    d = date(start.year, start.month, 1)
    while d <= end:
        yield d
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def files_for(
    symbol: str, interval: str, start: date, end: date, today: date, market: str = "spot"
) -> list[ArchiveFile]:
    """Files covering [start, end] (inclusive days). Days from ``today`` on are not published yet."""
    last_day = min(end, today - timedelta(days=1))
    recent_cutoff = date(today.year, today.month, 1) - timedelta(days=1)  # end of last month
    recent_cutoff = date(recent_cutoff.year, recent_cutoff.month, 1)  # start of last month
    out: list[ArchiveFile] = []
    for m in month_starts(start, last_day):
        if m < recent_cutoff:
            out.append(ArchiveFile(symbol, interval, "monthly", m.strftime("%Y-%m"), market))
            continue
        d = max(m, start)
        while d <= last_day and d.month == m.month:
            out.append(ArchiveFile(symbol, interval, "daily", d.isoformat(), market))
            d += timedelta(days=1)
    return out


def _is_number(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


def parse_kline_csv(text: str) -> list[list[str]]:
    rows = [r for r in csv.reader(io.StringIO(text)) if r]
    if rows and not _is_number(rows[0][0]):
        rows = rows[1:]  # header
    return rows


def _to_ms(ts: int) -> int:
    return ts // 1000 if ts >= MICROSECOND_THRESHOLD else ts


class BinanceArchive:
    def __init__(
        self,
        base_url: str,
        data_dir: str | Path,
        client: httpx.Client | None = None,
        *,
        offline: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.offline = offline  # use verified cached files only, never the network
        self.root = Path(data_dir) / "archive"
        self._client = client or httpx.Client(timeout=60.0, follow_redirects=True)
        self._own_client = client is None

    def close(self) -> None:
        if self._own_client:
            self._client.close()

    def __enter__(self) -> BinanceArchive:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get(self, url: str) -> bytes | None:
        r = self._client.get(url)
        if r.status_code == 404:
            return None
        if r.status_code == 451:
            raise ArchiveError("data.binance.vision refused this location (HTTP 451)")
        r.raise_for_status()
        return r.content

    def fetch(self, f: ArchiveFile, *, offline: bool | None = None) -> tuple[Path, str] | None:
        """Path and SHA-256 of a verified local copy, downloading it if needed. None if not published."""
        path = self.root / f.rel_path
        sidecar = path.with_suffix(".zip.sha256")
        if path.exists() and sidecar.exists():
            expected = sidecar.read_text().strip()
            if hashlib.sha256(path.read_bytes()).hexdigest() == expected:
                return path, expected
            log.warning("archive.cache_corrupt", extra={"file": str(path)})
        if self.offline if offline is None else offline:
            return None
        url = f"{self.base_url}/{f.rel_path}"
        checksum_raw = self._get(url + ".CHECKSUM")
        if checksum_raw is None:
            return None
        expected = checksum_raw.decode().split()[0].strip().lower()
        content = self._get(url)
        if content is None:
            return None
        actual = hashlib.sha256(content).hexdigest()
        if actual != expected:
            raise ChecksumMismatchError(f"{f.name}: SHA-256 {actual} does not match published {expected}")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".zip.part")
        tmp.write_bytes(content)
        tmp.replace(path)
        sidecar.write_text(expected)
        return path, expected

    def load(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: date,
        end: date,
        *,
        today: date | None = None,
        offline: bool | None = None,
        market: str = "spot",
        files: list[ArchiveFile] | None = None,
    ) -> tuple[Bars, LoadReport]:
        """Closed candles with open time in [start 00:00, end 23:59:59] UTC, validated and gap-reported.
        ``files`` replaces the files expected for the period, when it is known which ones exist."""
        today = today or datetime.now(UTC).date()
        interval = timeframe.value
        report = LoadReport(symbol, interval)
        by_open: dict[int, tuple[float, float, float, float, float]] = {}
        ms = timeframe.milliseconds
        for f in files if files is not None else files_for(symbol, interval, start, end, today, market):
            got = self.fetch(f, offline=offline)
            if got is None:
                report.files_missing.append(f.name)
                continue
            path, sha = got
            report.files_used += 1
            report.checksums.append(sha)
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if n.endswith(".csv")]
                if len(names) != 1:
                    raise ArchiveError(f"{f.name}: expected one CSV, found {len(names)}")
                text = z.read(names[0]).decode()
            for row in parse_kline_csv(text):
                report.rows += 1
                try:
                    ot, ct = _to_ms(int(row[0])), _to_ms(int(row[6]))
                    o, h, lo, c, v = (float(x) for x in row[1:6])
                except (ValueError, IndexError):
                    report.rows_rejected += 1
                    continue
                valid = (
                    ot % ms == 0
                    and ct == ot + ms - 1
                    and min(o, h, lo, c) > 0
                    and v >= 0
                    and lo <= min(o, c)
                    and h >= max(o, c)
                )
                if not valid:
                    report.rows_rejected += 1
                    continue
                if ot in by_open:
                    report.duplicates += 1
                by_open[ot] = (o, h, lo, c, v)

        lo_ms = int(datetime(start.year, start.month, start.day, tzinfo=UTC).timestamp() * 1000)
        hi_ms = int(datetime(end.year, end.month, end.day, tzinfo=UTC).timestamp() * 1000) + 86_400_000
        keys = sorted(k for k in by_open if lo_ms <= k < hi_ms)
        arr = np.array([by_open[k] for k in keys], dtype=np.float64).reshape(-1, 5)
        open_time = np.array(keys, dtype=np.int64)
        if len(open_time) > 1:
            steps = np.diff(open_time)
            for i in np.flatnonzero(steps != ms):
                first, last = int(open_time[i] + ms), int(open_time[i + 1] - ms)
                report.gaps.append((first, last))
                report.missing_bars += (last - first) // ms + 1
        bars = Bars(timeframe, open_time, arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4])
        return bars, report

    def load_funding(
        self,
        symbol: str,
        start: date,
        end: date,
        *,
        today: date | None = None,
        offline: bool | None = None,
        files: list[ArchiveFile] | None = None,
    ) -> tuple[np.ndarray, np.ndarray, LoadReport]:
        """USDT-M funding settlements (times in ms, rates) from the monthly fundingRate files. The current
        month is not published until it ends; the report lists missing months."""
        today = today or datetime.now(UTC).date()
        report = LoadReport(symbol, "fundingRate")
        last_day = min(end, today - timedelta(days=1))
        found: dict[int, float] = {}
        months = [
            ArchiveFile(symbol, "fundingRate", "monthly", m.strftime("%Y-%m"), "futures")
            for m in month_starts(start, last_day)
        ]
        for f in files if files is not None else months:
            got = self.fetch(f, offline=offline)
            if got is None:
                report.files_missing.append(f.name)
                continue
            path, sha = got
            report.files_used += 1
            report.checksums.append(sha)
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if n.endswith(".csv")]
                if len(names) != 1:
                    raise ArchiveError(f"{f.name}: expected one CSV, found {len(names)}")
                text = z.read(names[0]).decode()
            for row in parse_kline_csv(text):  # calc_time, funding_interval_hours, last_funding_rate
                report.rows += 1
                try:
                    found[_to_ms(int(row[0]))] = float(row[-1])
                except (ValueError, IndexError):
                    report.rows_rejected += 1
        times = np.array(sorted(found), dtype=np.int64)
        rates = np.array([found[t] for t in times.tolist()], dtype=np.float64)
        return times, rates, report


def fingerprint(reports: list[LoadReport]) -> str:
    """Hash of every verified file used, so a result can be tied to the exact data it came from."""
    h = hashlib.sha256()
    for r in sorted(reports, key=lambda r: (r.symbol, r.interval)):
        h.update(f"{r.symbol}:{r.interval}:".encode())
        for c in r.checksums:
            h.update(c.encode())
    return h.hexdigest()
