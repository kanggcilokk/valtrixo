from datetime import UTC, datetime

import pytest

from valtrixo.core.timeframes import Timeframe, datetime_to_ms, ms_to_datetime

MON_2024_01_01 = 1_704_067_200_000
# 2024-01-03 12:34:56.789 UTC (a Wednesday)
WED = 1_704_285_296_789


@pytest.mark.parametrize(
    ("tf", "expected"),
    [
        (Timeframe.M1, 1_704_285_240_000),  # 12:34
        (Timeframe.M5, 1_704_285_000_000),  # 12:30
        (Timeframe.M15, 1_704_285_000_000),  # 12:30
        (Timeframe.M30, 1_704_285_000_000),  # 12:30
        (Timeframe.H1, 1_704_283_200_000),  # 12:00
        (Timeframe.H4, 1_704_283_200_000),  # 12:00
        (Timeframe.D1, 1_704_240_000_000),  # 2024-01-03 00:00
        (Timeframe.W1, MON_2024_01_01),  # Monday 2024-01-01 00:00
    ],
)
def test_bucket_start(tf: Timeframe, expected: int) -> None:
    assert tf.bucket_start(WED) == expected
    assert tf.is_aligned(expected)


def test_weekly_buckets_open_on_monday() -> None:
    sunday_last_ms = MON_2024_01_01 + 7 * 86_400_000 - 1  # 2024-01-07 23:59:59.999
    assert Timeframe.W1.bucket_start(sunday_last_ms) == MON_2024_01_01
    assert Timeframe.W1.bucket_start(sunday_last_ms + 1) == sunday_last_ms + 1  # Monday 2024-01-08
    assert ms_to_datetime(Timeframe.W1.bucket_start(WED)).weekday() == 0
    # The Unix epoch (a Thursday) falls in the week opening Monday 1969-12-29.
    assert Timeframe.W1.bucket_start(0) == -259_200_000


def test_close_time_and_next_open() -> None:
    assert Timeframe.M1.close_time(1_704_285_240_000) == 1_704_285_299_999
    assert Timeframe.H4.close_time(MON_2024_01_01) == MON_2024_01_01 + 14_400_000 - 1
    assert Timeframe.D1.next_open(MON_2024_01_01) == MON_2024_01_01 + 86_400_000


def test_last_closed_open_time() -> None:
    assert Timeframe.H1.last_closed_open_time(WED) == 1_704_279_600_000  # 11:00
    assert Timeframe.M1.last_closed_open_time(WED) == 1_704_285_180_000  # 12:33


def test_base_candles() -> None:
    assert [tf.base_candles for tf in Timeframe] == [1, 5, 15, 30, 60, 240, 1440, 10080]


def test_datetime_conversions_are_utc_only() -> None:
    assert datetime_to_ms(datetime(2024, 1, 1, tzinfo=UTC)) == MON_2024_01_01
    assert ms_to_datetime(MON_2024_01_01) == datetime(2024, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="naive"):
        datetime_to_ms(datetime(2024, 1, 1))  # noqa: DTZ001
