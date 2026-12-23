"""HOLD and SELL for held Spot coins, HOLD and CLOSE for futures positions."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from tests.synthetic import T0
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import holdings as dh
from valtrixo.signals.bars import Bars

DAYS = 120
NOW = T0 + DAYS * DAY_MS


def series(tf: Timeframe, closes: np.ndarray, width: float) -> Bars:
    n = len(closes)
    t = NOW - (n - np.arange(n, dtype=np.int64)) * tf.milliseconds
    o = np.concatenate([[closes[0]], closes[:-1]])
    high, low = np.maximum(o, closes) * (1 + width), np.minimum(o, closes) * (1 - width)
    return Bars(tf, t, o, high, low, closes, np.ones(n))


def chart(start: float, end: float, last: float | None = None) -> tuple[Bars, Bars]:
    """Daily and 4H candles moving steadily from ``start`` to ``end``, then in ten days to ``last``."""
    days = np.linspace(start, end, DAYS)
    if last is not None:
        days[-10:] = np.linspace(end, last, 10)
    h4 = np.interp(np.linspace(0, DAYS - 1, DAYS * 6), np.arange(DAYS), days)
    return series(Timeframe.D1, days, 0.01), series(Timeframe.H4, h4, 0.004)


COIN = dh.HeldCoin(average_cost=140, last_buy_ms=NOW - 40 * DAY_MS, last_buy_price=140)


def test_hold_while_the_reason_to_own_it_is_valid() -> None:
    d1, h4 = chart(100, 150)
    got = dh.decide_spot(dataclasses.replace(COIN, average_cost=148, last_buy_price=148), d1, h4, 150, NOW)
    assert got.decision == "HOLD" and got.sell_pct is None and got.details["line"] < 150
    assert "di atas garis stop otomatis" in got.reasons[0]


def test_the_line_follows_the_price_up_and_never_down() -> None:
    d1, _h4 = chart(100, 200)
    first, line = dh.spot_line(COIN, d1)
    assert first < 140 < line < 200
    fell, _ = chart(100, 200, last=175)
    assert dh.spot_line(COIN, fell)[1] > 140


def test_full_sell_below_the_line_and_no_flicker_around_it() -> None:
    d1, h4 = chart(100, 200)
    line = dh.spot_line(COIN, d1)[1]
    got = dh.decide_spot(COIN, d1, h4, line * 0.99, NOW)
    assert got.decision == "FULL_SELL" and got.sell_pct == 1.0
    just_above = line * 1.0005
    assert dh.decide_spot(COIN, d1, h4, just_above, NOW).decision != "FULL_SELL"
    assert (
        dh.decide_spot(COIN, d1, h4, just_above, NOW, previous_decision="FULL_SELL").decision == "FULL_SELL"
    )


def test_the_owners_invalidation_price_comes_first() -> None:
    d1, h4 = chart(100, 150)
    own = dataclasses.replace(COIN, average_cost=148, last_buy_price=148, invalidation=149.5)
    got = dh.decide_spot(own, d1, h4, 149, NOW)
    assert got.decision == "FULL_SELL" and "invalidasi yang kamu isi" in got.reasons[0]
    assert got.details["line_source"] == "owner"


def test_a_broken_trend_sells_even_above_the_line() -> None:
    d1, h4 = chart(100, 200, last=150)
    held = dataclasses.replace(COIN, average_cost=120, last_buy_price=120, invalidation=50.0)
    got = dh.decide_spot(held, d1, h4, 150, NOW)
    assert got.decision == "FULL_SELL" and "Trend rusak" in got.reasons[0]
    # a coin bought below its daily average, in a downtrend, has no uptrend to break
    down, down4 = chart(200, 100)
    cheap = dh.HeldCoin(102, NOW - 5 * DAY_MS, 102, invalidation=80.0)
    got = dh.decide_spot(cheap, down, down4, 100, NOW)
    assert got.decision == "HOLD" and "EMA50 harian" in got.risks[0]


def test_each_reason_for_a_partial_sale_is_acted_on_once() -> None:
    d1, h4 = chart(100, 200)
    got = dh.decide_spot(COIN, d1, h4, 200, NOW)
    assert got.decision == "PARTIAL_SELL" and got.sell_pct == 0.3 and "Target pertama" in got.reasons[0]
    seen = got.details["seen"]["target"]
    # still advised until the owner records a sale
    later = dh.decide_spot(COIN, d1, h4, 200, NOW + DAY_MS, previous=got.details)
    assert later.decision == "PARTIAL_SELL" and later.details["seen"]["target"] == seen
    sold = dataclasses.replace(COIN, last_sell_ms=NOW + 1)
    done = dh.decide_spot(sold, d1, h4, 200, NOW + DAY_MS, previous=got.details)
    assert done.decision == "HOLD"
    # a new reason after the sale counts again
    turned = dh.decide_spot(sold, d1, h4, 200, NOW + DAY_MS, previous=done.details, forecast_down=True)
    assert turned.decision == "PARTIAL_SELL" and turned.reasons == [
        "Forecast yang arahnya terbukti berubah turun."
    ]


def test_too_little_history_gives_no_advice() -> None:
    d1, h4 = chart(100, 150)
    short = Bars(
        d1.timeframe, *(x[-30:] for x in (d1.open_time, d1.open, d1.high, d1.low, d1.close, d1.volume))
    )
    with pytest.raises(dh.NotEnoughDataError):
        dh.decide_spot(COIN, short, h4, 150, NOW)


LONG = dh.OpenPosition(side=1, entry=145, entry_ms=NOW - 5 * DAY_MS, stop=140, target=160, liquidation=100)


def test_positions_hold_until_the_stop_the_target_or_liquidation() -> None:
    d1, h4 = chart(100, 150)
    assert dh.decide_position(LONG, d1, h4, 150).decision == "HOLD_LONG"
    assert "stop di Jurnal" in dh.decide_position(LONG, d1, h4, 139).reasons[0]
    assert "Target" in dh.decide_position(LONG, d1, h4, 161).reasons[0]
    near = dataclasses.replace(LONG, stop=100.5)
    got = dh.decide_position(near, d1, h4, 110)
    assert got.decision == "CLOSE_LONG" and "likuidasi" in got.reasons[0]


def test_a_stop_that_was_touched_stays_touched() -> None:
    d1, h4 = chart(100, 150)
    hit = dh.decide_position(LONG, d1, h4, 139)
    kw = {"previous": hit.details, "previous_decision": hit.decision}
    back = dh.decide_position(LONG, d1, h4, 155, **kw)  # type: ignore[arg-type]
    assert back.decision == "CLOSE_LONG" and "sudah menyentuh stop di Jurnal" in back.reasons[0]
    moved = dataclasses.replace(LONG, stop=130)  # the owner set another stop: judged anew
    assert dh.decide_position(moved, d1, h4, 155, **kw).decision == "HOLD_LONG"  # type: ignore[arg-type]
    target = dh.decide_position(LONG, d1, h4, 161)
    kw = {"previous": target.details, "previous_decision": target.decision}
    assert "Target" in dh.decide_position(LONG, d1, h4, 150, **kw).reasons[0]  # type: ignore[arg-type]


def test_short_positions_mirror_long_ones() -> None:
    d1, h4 = chart(200, 150)
    short = dh.OpenPosition(side=-1, entry=155, entry_ms=NOW - 5 * DAY_MS, stop=160, target=140)
    assert dh.decide_position(short, d1, h4, 150).decision == "HOLD_SHORT"
    assert dh.decide_position(short, d1, h4, 161).decision == "CLOSE_SHORT"
    assert dh.decide_position(short, d1, h4, 139).decision == "CLOSE_SHORT"
    up, up4 = chart(200, 150, last=199)
    wide = dataclasses.replace(short, entry_ms=NOW - 40 * DAY_MS, stop=300, target=None)
    got = dh.decide_position(wide, up, up4, 199)
    assert got.decision == "CLOSE_SHORT" and "berbalik" in got.reasons[0]


def test_a_position_without_a_stop_gets_an_automatic_one_and_a_warning() -> None:
    d1, h4 = chart(100, 150)
    bare = dataclasses.replace(LONG, stop=None, target=None)
    got = dh.decide_position(bare, d1, h4, 150)
    line = got.details["line"]
    assert got.decision == "HOLD_LONG" and got.details["line_source"] == "auto" and line < 145
    # the line was set at the entry: a wilder market later does not move it
    wild = series(Timeframe.H4, h4.close, 0.03)
    kw = {"previous": got.details, "previous_decision": got.decision}
    later = dh.decide_position(bare, d1, wild, line * 1.001, **kw)  # type: ignore[arg-type]
    assert later.decision == "HOLD_LONG" and later.details["line"] == line
    assert dh.decide_position(bare, d1, wild, line * 0.999, **kw).decision == "CLOSE_LONG"  # type: ignore[arg-type]
    assert "Stop loss belum diisi" in got.risks[0]


def test_expensive_funding_closes_only_with_a_proven_forecast_against() -> None:
    d1, h4 = chart(100, 150)
    paying = dh.decide_position(LONG, d1, h4, 150, funding_rate=0.002)
    assert paying.decision == "HOLD_LONG" and any("Funding" in r for r in paying.risks)
    both = dh.decide_position(LONG, d1, h4, 150, funding_rate=0.002, forecast_against=True)
    assert both.decision == "CLOSE_LONG"
