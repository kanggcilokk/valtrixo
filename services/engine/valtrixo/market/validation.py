"""Market-data validation: single-candle integrity checks and series checks (gaps, duplicates, order)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from valtrixo.core.models import Candle
from valtrixo.core.timeframes import Timeframe

# Allowed clock skew between this host and Binance when judging "future" timestamps.
CLOCK_SKEW_TOLERANCE_MS = 5_000


class Severity(StrEnum):
    ERROR = "error"  # candle must be rejected
    WARNING = "warning"  # candle is usable but suspicious


class IssueCode(StrEnum):
    OPEN_TIME_MISALIGNED = "open_time_misaligned"
    CLOSE_TIME_MISMATCH = "close_time_mismatch"
    NON_POSITIVE_PRICE = "non_positive_price"
    OHLC_INCONSISTENT = "ohlc_inconsistent"
    NEGATIVE_VOLUME = "negative_volume"
    TAKER_VOLUME_EXCEEDS_TOTAL = "taker_volume_exceeds_total"
    FUTURE_OPEN_TIME = "future_open_time"
    CLOSED_BEFORE_END = "closed_before_end"
    SYMBOL_MISMATCH = "symbol_mismatch"
    TIMEFRAME_MISMATCH = "timeframe_mismatch"
    DUPLICATE = "duplicate"
    OUT_OF_ORDER = "out_of_order"
    GAP = "gap"


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: IssueCode
    severity: Severity
    message: str
    open_time: int | None = None


@dataclass(frozen=True, slots=True)
class Gap:
    """Missing candles: every open time from ``first_missing`` to ``last_missing`` inclusive."""

    first_missing: int
    last_missing: int
    missing_count: int


@dataclass(slots=True)
class SeriesReport:
    issues: list[ValidationIssue] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    valid: list[Candle] = field(default_factory=list)  # deduplicated, ordered, error-free candles

    @property
    def ok(self) -> bool:
        return not any(i.severity is Severity.ERROR for i in self.issues) and not self.gaps


def validate_candle(candle: Candle, now_ms: int) -> list[ValidationIssue]:
    tf = candle.timeframe
    ot = candle.open_time
    issues: list[ValidationIssue] = []

    def err(code: IssueCode, message: str) -> None:
        issues.append(ValidationIssue(code, Severity.ERROR, message, ot))

    if not tf.is_aligned(ot):
        err(IssueCode.OPEN_TIME_MISALIGNED, f"open_time {ot} is not aligned to {tf.value} boundaries")
    if candle.close_time != tf.close_time(ot):
        err(
            IssueCode.CLOSE_TIME_MISMATCH,
            f"close_time {candle.close_time} != open_time + {tf.value} - 1 ({tf.close_time(ot)})",
        )
    prices = (candle.open, candle.high, candle.low, candle.close)
    if any(p <= 0 for p in prices):
        err(IssueCode.NON_POSITIVE_PRICE, "all OHLC prices must be > 0")
    elif (
        candle.low > candle.high
        or candle.high < max(candle.open, candle.close)
        or candle.low > min(candle.open, candle.close)
    ):
        err(IssueCode.OHLC_INCONSISTENT, "require low <= min(open, close) <= max(open, close) <= high")
    if candle.volume < 0 or candle.quote_volume < 0 or candle.trades < 0:
        err(IssueCode.NEGATIVE_VOLUME, "volume, quote volume and trade count must be >= 0")
    if candle.taker_buy_base > candle.volume or candle.taker_buy_quote > candle.quote_volume:
        err(IssueCode.TAKER_VOLUME_EXCEEDS_TOTAL, "taker buy volume cannot exceed total volume")
    if ot > now_ms + CLOCK_SKEW_TOLERANCE_MS:
        err(IssueCode.FUTURE_OPEN_TIME, f"open_time {ot} is in the future (now {now_ms})")
    if candle.is_closed and candle.close_time > now_ms + CLOCK_SKEW_TOLERANCE_MS:
        err(IssueCode.CLOSED_BEFORE_END, "candle is flagged closed before its close_time has passed")
    return issues


def find_gaps(open_times: Iterable[int], timeframe: Timeframe, start: int, end: int) -> list[Gap]:
    """Missing open times in the inclusive, aligned range ``[start, end]``.

    ``open_times`` may be unsorted and contain duplicates or values outside the range.
    """
    if not timeframe.is_aligned(start) or not timeframe.is_aligned(end):
        raise ValueError("start and end must be aligned to the timeframe")
    if end < start:
        return []
    step = timeframe.milliseconds
    present = sorted({t for t in open_times if start <= t <= end})
    gaps: list[Gap] = []
    expected = start
    for t in present:
        if t > expected:
            gaps.append(Gap(expected, t - step, (t - expected) // step))
        expected = t + step
    if expected <= end:
        gaps.append(Gap(expected, end, (end - expected) // step + 1))
    return gaps


def validate_series(
    candles: Sequence[Candle],
    symbol: str,
    timeframe: Timeframe,
    now_ms: int,
    expected_start: int | None = None,
    expected_end: int | None = None,
) -> SeriesReport:
    """Validate a batch of candles for one symbol/timeframe.

    Returns the error-free candles deduplicated and sorted by open time, every issue found, and the
    gaps within ``[expected_start, expected_end]`` (defaults to the span of the batch).
    Duplicates with identical values are dropped silently (warning); conflicting duplicates are errors
    and neither copy is kept.
    """
    report = SeriesReport()
    by_time: dict[int, Candle] = {}
    conflicted: set[int] = set()
    previous: int | None = None

    for c in candles:
        if c.symbol != symbol:
            report.issues.append(
                ValidationIssue(
                    IssueCode.SYMBOL_MISMATCH, Severity.ERROR, f"{c.symbol} != {symbol}", c.open_time
                )
            )
            continue
        if c.timeframe is not timeframe:
            report.issues.append(
                ValidationIssue(
                    IssueCode.TIMEFRAME_MISMATCH, Severity.ERROR, f"{c.timeframe} != {timeframe}", c.open_time
                )
            )
            continue
        if previous is not None and c.open_time < previous:
            report.issues.append(
                ValidationIssue(
                    IssueCode.OUT_OF_ORDER, Severity.WARNING, "candles not in time order", c.open_time
                )
            )
        previous = c.open_time
        problems = validate_candle(c, now_ms)
        if problems:
            report.issues.extend(problems)
            continue
        existing = by_time.get(c.open_time)
        if existing is None:
            by_time[c.open_time] = c
        elif existing.same_values(c) and existing.is_closed == c.is_closed:
            report.issues.append(
                ValidationIssue(
                    IssueCode.DUPLICATE, Severity.WARNING, "identical duplicate dropped", c.open_time
                )
            )
        else:
            conflicted.add(c.open_time)
            report.issues.append(
                ValidationIssue(IssueCode.DUPLICATE, Severity.ERROR, "conflicting duplicate", c.open_time)
            )

    for t in conflicted:
        by_time.pop(t, None)
    report.valid = [by_time[t] for t in sorted(by_time)]

    if expected_start is None and expected_end is None and not report.valid:
        return report
    start = expected_start if expected_start is not None else report.valid[0].open_time
    end = expected_end if expected_end is not None else report.valid[-1].open_time
    report.gaps = find_gaps(by_time.keys(), timeframe, start, end)
    for g in report.gaps:
        report.issues.append(
            ValidationIssue(
                IssueCode.GAP, Severity.WARNING, f"{g.missing_count} missing candle(s)", g.first_missing
            )
        )
    return report
