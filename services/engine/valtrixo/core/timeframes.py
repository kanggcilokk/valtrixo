"""Timeframe arithmetic. All timestamps are integer milliseconds since the Unix epoch, UTC.

Binance conventions this module follows:
  * a kline's ``open_time`` is the bucket start and ``close_time`` is ``open_time + interval - 1`` ms;
  * intraday and daily buckets are aligned to the Unix epoch (00:00 UTC boundaries);
  * weekly buckets open on Monday 00:00 UTC.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS
WEEK_MS = 7 * DAY_MS
# 1970-01-01 was a Thursday; the first Monday 00:00 UTC is 1970-01-05.
FIRST_MONDAY_MS = 4 * DAY_MS


class Timeframe(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    W1 = "1w"

    @property
    def milliseconds(self) -> int:
        return _DURATIONS[self]

    @property
    def seconds(self) -> int:
        return self.milliseconds // 1000

    @property
    def binance_interval(self) -> str:
        """Interval string accepted by Binance REST ``/api/v3/klines`` and ``@kline_<interval>`` streams."""
        return self.value

    @property
    def base_candles(self) -> int:
        """Number of 1m candles in one candle of this timeframe."""
        return self.milliseconds // MINUTE_MS

    def bucket_start(self, ts_ms: int) -> int:
        """Open time of the bucket that contains ``ts_ms``."""
        if self is Timeframe.W1:
            return ((ts_ms - FIRST_MONDAY_MS) // WEEK_MS) * WEEK_MS + FIRST_MONDAY_MS
        return (ts_ms // self.milliseconds) * self.milliseconds

    def close_time(self, open_time_ms: int) -> int:
        return open_time_ms + self.milliseconds - 1

    def next_open(self, open_time_ms: int) -> int:
        return open_time_ms + self.milliseconds

    def is_aligned(self, ts_ms: int) -> bool:
        return self.bucket_start(ts_ms) == ts_ms

    def last_closed_open_time(self, now_ms: int) -> int:
        """Open time of the most recent candle that is fully closed at ``now_ms``."""
        return self.bucket_start(now_ms) - self.milliseconds


_DURATIONS: dict[Timeframe, int] = {
    Timeframe.M1: MINUTE_MS,
    Timeframe.M5: 5 * MINUTE_MS,
    Timeframe.M15: 15 * MINUTE_MS,
    Timeframe.M30: 30 * MINUTE_MS,
    Timeframe.H1: HOUR_MS,
    Timeframe.H4: 4 * HOUR_MS,
    Timeframe.D1: DAY_MS,
    Timeframe.W1: WEEK_MS,
}


def ms_to_datetime(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000, tz=UTC)


def datetime_to_ms(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("naive datetimes are not accepted; attach a timezone (UTC)")
    return int(value.timestamp() * 1000)


def now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)
