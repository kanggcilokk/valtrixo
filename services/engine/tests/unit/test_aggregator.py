from dataclasses import replace
from decimal import Decimal

from tests.factories import T0, D, candle
from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.market.aggregator import CandleAggregator
from valtrixo.market.validation import Gap

M = 60_000
TF_1_5 = [Timeframe.M1, Timeframe.M5]

FIVE = [
    candle(T0 + 0 * M, "100", "110", "90", "105", "10"),
    candle(T0 + 1 * M, "105", "120", "100", "115", "20"),
    candle(T0 + 2 * M, "115", "118", "95", "96", "5"),
    candle(T0 + 3 * M, "96", "100", "80", "99", "15"),
    candle(T0 + 4 * M, "99", "101", "97", "100", "10"),
]


def reference(cs: list[Candle], tf: Timeframe) -> tuple[object, ...]:
    """Independent reference aggregation used to check the aggregator."""
    return (
        tf.bucket_start(cs[0].open_time),
        cs[0].open,
        max(c.high for c in cs),
        min(c.low for c in cs),
        cs[-1].close,
        sum((c.volume for c in cs), Decimal(0)),
        sum((c.quote_volume for c in cs), Decimal(0)),
        sum(c.trades for c in cs),
        sum((c.taker_buy_base for c in cs), Decimal(0)),
        sum((c.taker_buy_quote for c in cs), Decimal(0)),
    )


def as_tuple(c: Candle) -> tuple[object, ...]:
    return (
        c.open_time,
        c.open,
        c.high,
        c.low,
        c.close,
        c.volume,
        c.quote_volume,
        c.trades,
        c.taker_buy_base,
        c.taker_buy_quote,
    )


def series(start: int, n: int) -> list[Candle]:
    out = []
    price = Decimal(100)
    for i in range(n):
        o = price
        c = o + Decimal((i % 7) - 3)
        out.append(
            candle(start + i * M, str(o), str(max(o, c) + 2), str(min(o, c) - 2), str(c), str(1 + i % 5))
        )
        price = c
    return out


def test_five_minute_aggregate_expected_values() -> None:
    agg = CandleAggregator(TF_1_5)
    results = [agg.ingest(c) for c in FIVE]
    assert all(len(r.closed) == 1 for r in results[:4])
    closed = results[4].closed
    assert [c.timeframe for c in closed] == [Timeframe.M1, Timeframe.M5]
    five = closed[1]
    assert five.open_time == T0 and five.close_time == T0 + 5 * M - 1
    assert (five.open, five.high, five.low, five.close) == (D(100), D(120), D(80), D(100))
    assert five.volume == D(60)
    assert five.quote_volume == D(6315)  # 10*105 + 20*115 + 5*96 + 15*99 + 10*100
    assert five.trades == 25
    assert five.taker_buy_base == D(20)
    assert five.taker_buy_quote == D(2060)  # 4 * (105 + 115 + 96 + 99 + 100)
    assert five.is_closed and five.source is CandleSource.AGGREGATED


def test_duplicate_closed_candle_is_ignored() -> None:
    agg = CandleAggregator(TF_1_5)
    for c in FIVE[:3]:
        agg.ingest(c)
    again = agg.ingest(FIVE[2])
    assert again.duplicate and not again.closed
    older = agg.ingest(FIVE[0])
    assert older.duplicate


def test_gap_is_reported_and_candle_not_applied() -> None:
    agg = CandleAggregator(TF_1_5)
    agg.ingest(FIVE[0])
    agg.ingest(FIVE[1])
    r = agg.ingest(FIVE[3])
    assert r.gap == Gap(T0 + 2 * M, T0 + 2 * M, 1)
    assert r.closed == [] and agg.last_closed_1m("BTCUSDT") == T0 + M
    # Filling the gap in order restores a complete bucket.
    for c in FIVE[2:]:
        out = agg.ingest(c)
    assert [c.timeframe for c in out.closed] == [Timeframe.M1, Timeframe.M5]


def test_forming_candles_merge_closed_minutes() -> None:
    agg = CandleAggregator(TF_1_5)
    agg.ingest(FIVE[0])
    agg.ingest(FIVE[1])
    f = candle(T0 + 2 * M, "115", "117", "112", "116", "3", trades=2, closed=False)
    r = agg.ingest(f)
    assert r.closed == []
    assert [c.timeframe for c in r.forming] == [Timeframe.M1, Timeframe.M5]
    five = r.forming[1]
    assert not five.is_closed
    assert (five.open, five.high, five.low, five.close, five.volume, five.trades) == (
        D(100),
        D(120),
        D(90),
        D(116),
        D(33),
        12,
    )
    # A forming candle never advances the closed cursor.
    assert agg.last_closed_1m("BTCUSDT") == T0 + M


def test_forming_candle_after_missed_close_reports_gap() -> None:
    agg = CandleAggregator(TF_1_5)
    agg.ingest(FIVE[0])
    r = agg.ingest(candle(T0 + 2 * M, closed=False))
    assert r.gap == Gap(T0 + M, T0 + M, 1)


def test_bucket_started_mid_way_needs_native_kline() -> None:
    agg = CandleAggregator(TF_1_5)
    for c in FIVE[2:]:
        r = agg.ingest(c)
    assert r.needs_native == [(Timeframe.M5, T0)]
    assert [c.timeframe for c in r.closed] == [Timeframe.M1]


def test_seed_tiles_current_buckets_with_largest_closed_candles() -> None:
    tfs = [Timeframe.M1, Timeframe.M5, Timeframe.M15]
    minutes = series(T0, 15)
    first_five = CandleAggregator([Timeframe.M1, Timeframe.M5])
    for c in minutes[:5]:
        r = first_five.ingest(c)
    five_at_t0 = replace(r.closed[1], source=CandleSource.REST)

    agg = CandleAggregator(tfs)
    incomplete = agg.seed("BTCUSDT", T0 + 7 * M, [five_at_t0, *minutes[5:8]])
    assert incomplete == []
    outs = [agg.ingest(c) for c in minutes[8:]]
    five_closed = [c for o in outs for c in o.closed if c.timeframe is Timeframe.M5]
    fifteen = [c for o in outs for c in o.closed if c.timeframe is Timeframe.M15]
    assert [c.open_time for c in five_closed] == [T0 + 5 * M, T0 + 10 * M]
    assert len(fifteen) == 1
    assert as_tuple(fifteen[0]) == reference(minutes, Timeframe.M15)
    assert as_tuple(five_closed[0]) == reference(minutes[5:10], Timeframe.M5)


def test_seed_with_missing_piece_marks_bucket_partial() -> None:
    agg = CandleAggregator([Timeframe.M1, Timeframe.M5])
    minutes = series(T0, 5)
    incomplete = agg.seed("BTCUSDT", T0 + 2 * M, [minutes[0], minutes[2]])  # minute 1 missing
    assert incomplete == [Timeframe.M5]
    assert agg.is_partial("BTCUSDT", Timeframe.M5)
    agg.ingest(minutes[3])
    r = agg.ingest(minutes[4])
    assert r.needs_native == [(Timeframe.M5, T0)]


def test_seed_weekly_bucket_from_daily_hourly_and_minute_candles() -> None:
    agg = CandleAggregator(list(Timeframe))
    last = T0 + DAY_MS + HOUR_MS + 2 * M  # Tuesday 01:02 UTC
    history = [
        candle(T0, tf=Timeframe.D1),
        candle(T0 + DAY_MS, tf=Timeframe.H1),
        candle(T0 + DAY_MS + HOUR_MS),
        candle(T0 + DAY_MS + HOUR_MS + M),
        candle(T0 + DAY_MS + HOUR_MS + 2 * M),
    ]
    assert agg.seed("BTCUSDT", last, history) == []
    assert not agg.is_partial("BTCUSDT", Timeframe.W1)
    f = agg.ingest(candle(last + M, closed=False))
    weekly = next(c for c in f.forming if c.timeframe is Timeframe.W1)
    assert weekly.open_time == T0 and weekly.trades == 5 * 6  # 5 closed pieces + forming minute


def test_accept_gap_requests_native_for_buckets_closed_inside_gap() -> None:
    agg = CandleAggregator(TF_1_5)
    minutes = series(T0, 10)
    agg.ingest(minutes[0])
    agg.ingest(minutes[1])
    needs = agg.accept_gap("BTCUSDT", Gap(T0 + 2 * M, T0 + 6 * M, 5))
    assert needs == [(Timeframe.M5, T0)]
    assert agg.last_closed_1m("BTCUSDT") == T0 + 6 * M
    assert agg.is_partial("BTCUSDT", Timeframe.M5)
    for c in minutes[7:10]:
        r = agg.ingest(c)
    assert r.needs_native == [(Timeframe.M5, T0 + 5 * M)]


def test_rejects_non_1m_input() -> None:
    agg = CandleAggregator(TF_1_5)
    try:
        agg.ingest(candle(T0, tf=Timeframe.M5))
    except ValueError:
        return
    raise AssertionError("expected ValueError")
