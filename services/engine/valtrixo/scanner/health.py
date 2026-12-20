"""Data-freshness rules shared by the scanner and the API. Signals must never be built on stale data."""

from __future__ import annotations

from enum import StrEnum

from valtrixo.core.timeframes import Timeframe


class TimeframeStatus(StrEnum):
    OK = "ok"
    STALE = "stale"
    MISSING = "missing"


class DataStatus(StrEnum):
    OK = "ok"
    STALE = "stale"
    INCOMPLETE = "incomplete"
    UNAVAILABLE = "unavailable"


def timeframe_status(
    last_closed_open_ms: int | None, timeframe: Timeframe, now_ms: int, stale_factor: float, grace_ms: int
) -> TimeframeStatus:
    """``ok`` when the newest stored closed candle is recent enough.

    A timeframe is stale when more than ``interval * (stale_factor - 1) + grace`` has passed since the
    stored candle closed, i.e. at least one further candle should have closed and arrived by now.
    """
    if last_closed_open_ms is None:
        return TimeframeStatus.MISSING
    closed_at = last_closed_open_ms + timeframe.milliseconds
    allowed = timeframe.milliseconds * (stale_factor - 1) + grace_ms
    return TimeframeStatus.STALE if now_ms - closed_at > allowed else TimeframeStatus.OK


def overall_status(statuses: dict[Timeframe, TimeframeStatus], has_ticker: bool) -> DataStatus:
    if not has_ticker:
        return DataStatus.UNAVAILABLE
    values = set(statuses.values())
    if TimeframeStatus.MISSING in values:
        return DataStatus.INCOMPLETE
    if TimeframeStatus.STALE in values:
        return DataStatus.STALE
    return DataStatus.OK
