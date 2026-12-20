from dataclasses import replace

from tests.factories import T0, D, candle
from valtrixo.core.timeframes import Timeframe
from valtrixo.market.validation import Gap, IssueCode, Severity, find_gaps, validate_candle, validate_series

M = 60_000
NOW = T0 + 10 * 60 * M  # well after every test candle


def codes(issues: list) -> set[IssueCode]:  # type: ignore[type-arg]
    return {i.code for i in issues}


def test_valid_candle_has_no_issues() -> None:
    assert validate_candle(candle(T0), NOW) == []


def test_flat_zero_volume_candle_is_valid() -> None:
    # Binance emits O=H=L=C with zero volume for minutes without trades.
    c = candle(T0, "100", "100", "100", "100", "0", trades=0, tbb="0")
    assert validate_candle(c, NOW) == []


def test_misaligned_open_time() -> None:
    c = replace(candle(T0), open_time=T0 + 1, close_time=T0 + 1 + M - 1)
    assert IssueCode.OPEN_TIME_MISALIGNED in codes(validate_candle(c, NOW))


def test_close_time_mismatch() -> None:
    c = replace(candle(T0), close_time=T0 + M)
    assert codes(validate_candle(c, NOW)) == {IssueCode.CLOSE_TIME_MISMATCH}


def test_high_below_close_is_inconsistent() -> None:
    assert codes(validate_candle(candle(T0, h="104", c="105"), NOW)) == {IssueCode.OHLC_INCONSISTENT}


def test_low_above_open_is_inconsistent() -> None:
    assert codes(validate_candle(candle(T0, o="89", low="90"), NOW)) == {IssueCode.OHLC_INCONSISTENT}


def test_non_positive_price() -> None:
    assert IssueCode.NON_POSITIVE_PRICE in codes(validate_candle(candle(T0, low="0"), NOW))


def test_negative_volume_and_taker_overflow() -> None:
    assert IssueCode.NEGATIVE_VOLUME in codes(validate_candle(candle(T0, v="-1", tbb="0"), NOW))
    assert IssueCode.TAKER_VOLUME_EXCEEDS_TOTAL in codes(validate_candle(candle(T0, v="1", tbb="2"), NOW))


def test_future_and_premature_close() -> None:
    future = candle(NOW + 2 * M)
    assert IssueCode.FUTURE_OPEN_TIME in codes(validate_candle(future, NOW))
    forming_flagged_closed = candle(Timeframe.M1.bucket_start(NOW), closed=True)
    assert codes(validate_candle(forming_flagged_closed, NOW + 1_000)) == {IssueCode.CLOSED_BEFORE_END}
    # Same candle flagged as forming is fine.
    assert validate_candle(replace(forming_flagged_closed, is_closed=False), NOW + 1_000) == []


def test_find_gaps_expected_results() -> None:
    present = [T0, T0 + M, T0 + 4 * M, T0 + 5 * M, T0 + 5 * M]  # duplicate is ignored
    gaps = find_gaps(present, Timeframe.M1, T0, T0 + 7 * M)
    assert gaps == [Gap(T0 + 2 * M, T0 + 3 * M, 2), Gap(T0 + 6 * M, T0 + 7 * M, 2)]
    assert find_gaps([T0, T0 + M], Timeframe.M1, T0, T0 + M) == []
    assert find_gaps([], Timeframe.M1, T0, T0 + 2 * M) == [Gap(T0, T0 + 2 * M, 3)]


def test_validate_series_dedupes_orders_and_reports_gaps() -> None:
    a, b, d = candle(T0), candle(T0 + M), candle(T0 + 3 * M)
    report = validate_series([b, a, a, d], "BTCUSDT", Timeframe.M1, NOW)
    assert [c.open_time for c in report.valid] == [T0, T0 + M, T0 + 3 * M]
    assert report.gaps == [Gap(T0 + 2 * M, T0 + 2 * M, 1)]
    by_code = {i.code: i.severity for i in report.issues}
    assert by_code[IssueCode.OUT_OF_ORDER] is Severity.WARNING
    assert by_code[IssueCode.DUPLICATE] is Severity.WARNING
    assert not report.ok


def test_conflicting_duplicates_are_dropped() -> None:
    a = candle(T0)
    a2 = replace(a, close=D("106"), high=D("110"))
    report = validate_series([a, a2, candle(T0 + M)], "BTCUSDT", Timeframe.M1, NOW)
    assert [c.open_time for c in report.valid] == [T0 + M]
    assert any(i.code is IssueCode.DUPLICATE and i.severity is Severity.ERROR for i in report.issues)


def test_wrong_symbol_or_timeframe_rejected() -> None:
    report = validate_series(
        [candle(T0, symbol="ETHUSDT"), candle(T0, tf=Timeframe.M5)], "BTCUSDT", Timeframe.M1, NOW
    )
    assert codes(report.issues) == {IssueCode.SYMBOL_MISMATCH, IssueCode.TIMEFRAME_MISMATCH}
    assert report.valid == []


def test_expected_range_detects_missing_tail() -> None:
    report = validate_series([candle(T0)], "BTCUSDT", Timeframe.M1, NOW, T0, T0 + 2 * M)
    assert report.gaps == [Gap(T0 + M, T0 + 2 * M, 2)]
