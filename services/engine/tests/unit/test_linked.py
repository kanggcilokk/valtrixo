"""Positions that follow a signal: how much belongs to it, and when it is to be sold."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from tests.synthetic import trending_15m
from tests.unit.test_mode_paper import COSTS, M15, cut
from valtrixo.alerts import layout
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.decision import linked as lk
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import rules as dr
from valtrixo.portfolio.ledger import Kind, LedgerError, Tx, replay
from valtrixo.portfolio.lots import Coin, split
from valtrixo.signals.bars import Bars, aggregate

T = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
D = Decimal


def tx(kind: Kind, qty: str, price: str, h: float, asset: str = "ETH", **kw: Any) -> Tx:
    return Tx(None, kind, asset, D(qty), T + timedelta(hours=h), D(price), **kw)


BUY, SELL = Kind.BUY, Kind.SELL


# ------------------------------------------------------------------------------------------------ lots
def coin(*rows: tuple[Tx, int | None], strict: bool = True) -> Coin:
    """ETH after ``rows``; its parts always add up to the ledger's quantity."""
    found = split(rows, strict=strict)["ETH"]
    whole = replay((t for t, _x in rows), strict=strict).holdings["ETH"].quantity
    assert found.free + sum((x.left for x in found.lots.values()), D(0)) == whole
    return found


def test_a_coin_can_be_held_for_two_reasons() -> None:
    c = coin((tx(BUY, "2", "3000", 0), None), (tx(BUY, "1", "3500", 5), 7), (tx(SELL, "0.3", "3800", 9), 7))
    assert c.free == 2 and c.last_free_buy is not None and c.last_free_buy.price == 3000
    (lot,) = c.open_lots
    assert (lot.trade_id, lot.bought, lot.left, lot.sold, lot.entry) == (7, 1, D("0.7"), D("0.3"), 3500)


def test_a_position_bought_in_two_fills_has_their_average_price() -> None:
    (lot,) = coin((tx(BUY, "1", "3000", 0), 7), (tx(BUY, "3", "3400", 1), 7)).open_lots
    assert lot.entry == 3300 and lot.bought == 4 and lot.first_at == T


def test_a_sale_that_names_nothing_takes_the_free_part_first_and_then_the_oldest_signal() -> None:
    rows = [(tx(BUY, "1", "1", 0), None), (tx(BUY, "1", "1", 1), 8), (tx(BUY, "1", "1", 2), 9)]
    c = coin(*rows, (tx(SELL, "1.5", "1", 3), None))
    assert c.free == 0 and {k: v.left for k, v in c.lots.items()} == {8: D("0.5"), 9: D(1)}


def test_no_more_is_sold_for_a_signal_than_was_bought_for_it() -> None:
    rows = [(tx(BUY, "5", "1", 0), None), (tx(BUY, "1", "1", 1), 8), (tx(SELL, "2", "1", 3), 8)]
    with pytest.raises(LedgerError, match="sisa posisi dari sinyal"):
        split(rows)
    c = coin(*rows, strict=False)  # stored rows are read whatever they say
    assert c.free == 4 and c.open_lots == []
    with pytest.raises(LedgerError):  # sold before it was bought
        split([(tx(BUY, "1", "1", 5), 8), (tx(SELL, "1", "1", 3), 8)])


def test_fees_in_the_coin_and_in_another_coin_leave_the_right_part() -> None:
    bnb = {"asset": "BNB"}
    rows = [
        (tx(BUY, "1", "600", 0, **bnb), 5),
        (tx(BUY, "2", "3000", 1, fee=D("0.002"), fee_asset="ETH"), 7),
        (tx(BUY, "1", "3000", 2, fee=D("0.1"), fee_asset="BNB", fee_usdt=D(60)), None),
        (tx(SELL, "0.5", "3100", 3, fee=D("0.01"), fee_asset="ETH"), 7),
    ]
    parts = split(rows)
    assert parts["BNB"].lots[5].left == D("0.9")
    lot = parts["ETH"].lots[7]
    assert lot.bought == D("1.998") and lot.left == D("1.488") and lot.entry == 3000
    held = replay(t for t, _x in rows).holdings
    assert held["ETH"].quantity == lot.left + 1 and held["BNB"].quantity == D("0.9")


# -------------------------------------------------------------------------------------------- the exits
def test_bought_at_the_signal_it_ends_like_the_paper_trade() -> None:
    b = trending_15m(60 * 96, seed=2, drift=0.0, wave=0.05, period=700)
    atr, reasons = float(np.mean(b.high - b.low)) * 2, set()
    for i in range(500, 60 * 96 - 1000, 137):
        rest, signal = cut(b, i + 1, len(b)), int(b.open_time[i]) + M15
        paper = pp.follow_days(rest, "trend_1d", signal, signal, float(b.close[i]), atr, COSTS)
        if paper.state == "missed" or paper.entry is None or paper.entry_ms is None:
            continue
        own = pp.follow_own(rest, "trend_1d", paper.entry_ms, paper.entry, atr, COSTS)
        assert own is not None
        assert (own.state, own.reason, own.exit_ms, own.hits) == (
            paper.state,
            paper.reason,
            paper.exit_ms,
            paper.hits,
        )
        assert own.stop == pytest.approx(paper.stop) and own.targets == pytest.approx(paper.targets)
        reasons.add(own.reason)
    assert len(reasons) >= 3


def test_what_happened_before_the_purchase_does_not_count() -> None:
    t = np.arange(20, dtype=np.int64) * M15 + 1_798_000_200_000 // M15 * M15
    low = np.full(20, 99.0)
    low[3] = 50.0  # a dip in the very candle in which the owner bought, and nobody knows when
    b = Bars(Timeframe.M15, t, np.full(20, 100.0), np.full(20, 101.0), low, np.full(20, 100.0), np.ones(20))
    own = pp.follow_own(b, "trend_1d", int(t[3]) + 60_000, 100.0, 5.0, COSTS)
    assert own is not None and own.state == "open" and own.entry == 100.0 and own.stop == pytest.approx(90.0)


def test_a_position_kept_long_after_its_time_limit_stays_over() -> None:
    # the candles read from the database go back ten days, the purchase was twelve days ago
    n = 1000
    t = np.arange(n, dtype=np.int64) * M15 + 1_798_000_200_000 // M15 * M15
    flat = np.full(n, 100.0)
    b = Bars(Timeframe.M15, t, flat, flat + 1, flat - 1, flat, np.ones(n))
    now = int(t[-1]) + M15
    own = pp.follow_own(b, "trend_1d", now - 12 * DAY_MS, 100.0, 5.0, COSTS)
    assert own is not None and (own.state, own.reason) == ("closed", "time")
    fresh = pp.follow_own(b, "trend_1d", now - 6 * DAY_MS, 100.0, 5.0, COSTS)
    assert fresh is not None and fresh.state == "open"


def weeks(entry_ms: int, entry: float, b: Bars, now: int, atr: float = 3.0) -> pp.Trade:
    seen = b.until(now - 1)
    d1 = aggregate(seen, Timeframe.D1)
    ends = int(b.open_time[0]) + DAY_MS * np.arange(-260, 200, dtype=np.int64)
    return pp.follow_own_weeks(d1, seen, entry_ms, entry, atr, mo.Market(ends, np.ones(460, bool)), COSTS)


def test_a_long_term_position_is_not_stopped_by_the_hours_before_it_was_bought() -> None:
    n = 120 * 96
    t = np.arange(n, dtype=np.int64) * M15 + 1_780_000_000_000 // DAY_MS * DAY_MS
    c = 100 * np.exp(0.0004 * np.arange(n) / 4)
    b = Bars(Timeframe.M15, t, c, c * 1.001, c * 0.999, c, np.ones(n))
    i = 100 * 96 + 40
    low = b.low.copy()
    low[i - 20] = c[i] * 0.5  # the crash was that morning
    b = Bars(b.timeframe, b.open_time, b.open, b.high, low, b.close, b.volume)
    entry_ms, entry = int(t[i]), float(c[i])
    for later in (1, 30, 96, 10 * 96):
        got = weeks(entry_ms, entry, b, entry_ms + later * M15)
        assert got.state == "open" and got.stop == pytest.approx(entry - 9)
    low = b.low.copy()
    low[i + 2] = entry * 0.5  # and this one after it
    b = Bars(b.timeframe, b.open_time, b.open, b.high, low, b.close, b.volume)
    for later in (5, 96, 10 * 96):
        assert weeks(entry_ms, entry, b, entry_ms + later * M15).reason == "stop"


# ------------------------------------------------------------------------------------------- the advice
SPOT = lk.Linked("days", 1, False, 100.0, 1_798_000_200_000, bought=2.0, left=2.0)
OPEN = pp.Trade("open", SPOT.entry_ms, 100.0, 90.0, 0.1, [120.0, 140.0])


def test_holding_names_the_levels_and_the_end() -> None:
    j = lk.judge(SPOT, OPEN, 105.0)
    assert j.advice.decision == "HOLD" and j.stage == "open" and j.sell == 0
    said = " ".join(j.advice.reasons)
    for words in ("Stop sekarang 90", "TP1 di 120", "paling lambat 30 Des", "+5.0%"):
        assert words in said


def test_a_target_is_a_part_to_sell_until_that_part_is_sold() -> None:
    hit = replace(OPEN, hits=["tp1"], stop=100.0)
    j = lk.judge(SPOT, hit, 121.0)
    assert j.advice.decision == "PARTIAL_SELL" and j.stage == "tp1" and j.sell == pytest.approx(0.6)
    assert "geser ke harga entry" in " ".join(j.advice.reasons)
    sold = lk.judge(replace(SPOT, left=1.41), hit, 121.0)  # the exchange's lot size left a little
    assert sold.advice.decision == "HOLD" and sold.stage == "tp1"
    both = replace(OPEN, hits=["tp1", "tp2"], stop=110.0)
    assert lk.judge(replace(SPOT, left=1.4), both, 141.0).sell == pytest.approx(0.4)
    assert lk.judge(SPOT, both, 141.0).sell == pytest.approx(1.0)  # the first one was missed


@pytest.mark.parametrize(
    ("reason", "words"), [("stop", "Kena stop loss di 90"), ("time", "Sudah 7 hari"), ("trail", "trailing")]
)
def test_the_end_of_the_rules_sells_everything(reason: str, words: str) -> None:
    done = replace(OPEN, state="closed", reason=reason, exit=90.0)
    j = lk.judge(replace(SPOT, left=1.4), done, 95.0)
    assert j.advice.decision == "FULL_SELL" and j.stage == "closed" and j.sell == 1.4
    assert words in j.advice.reasons[0]


def test_your_own_limits_count_too_and_stay_reached() -> None:
    mine = replace(SPOT, own_stop=95.0)
    j = lk.judge(mine, OPEN, 94.0)
    assert j.advice.decision == "FULL_SELL" and "invalidasi yang kamu isi" in j.advice.reasons[0]
    assert lk.judge(mine, OPEN, 97.0, j.facts).advice.decision == "FULL_SELL"
    assert lk.judge(replace(mine, own_stop=92.0), OPEN, 97.0, j.facts).advice.decision == "HOLD"


def test_futures_positions_close_as_one() -> None:
    p = lk.Linked(
        "days", -1, True, 100.0, SPOT.entry_ms, 5.0, 5.0, own_stop=112.0, own_target=80.0, liquidation=130.0
    )
    t = pp.Trade("open", p.entry_ms, 100.0, 110.0, 0.1, [80.0, 60.0])
    assert lk.judge(p, t, 99.0).advice.decision == "HOLD_SHORT"
    hit = lk.judge(replace(p, own_target=None), replace(t, hits=["tp1"], stop=100.0), 79.0)
    assert hit.advice.decision == "HOLD_SHORT" and hit.stage == "tp1" and "tutup 30%" in hit.advice.reasons[0]
    assert "Target di Jurnal" in lk.judge(p, t, 79.0).advice.reasons[0]
    assert "stop di Jurnal" in lk.judge(p, t, 113.0).advice.reasons[0]
    assert "likuidasi" in " ".join(lk.judge(replace(p, own_stop=None), t, 124.0).advice.reasons)
    ended = lk.judge(p, replace(t, state="closed", reason="time", exit=98.0), 98.0)
    assert ended.advice.decision == "CLOSE_SHORT" and ended.advice.sell_pct is None


def test_the_messages_say_what_to_do() -> None:
    first = lk.message(SPOT, OPEN, lk.judge(SPOT, OPEN, 101.0), "ETH", 101.0, first=True)
    for words in ("Posisi ETH tercatat", "Stop   90   -10.0%", "TP1    120  +20.0%", "Jual 30% di TP1"):
        assert words in first
    assert "paling lambat" in first and "Pasang stop dan target itu sendiri" in first
    hit = replace(OPEN, hits=["tp1"], stop=100.0)
    part = lk.message(SPOT, hit, lk.judge(SPOT, hit, 121.0), "ETH", 121.0, first=False)
    assert "JUAL SEBAGIAN ETH" in part and "Jual <b>0.6 ETH</b> (30% dari yang kamu beli)" in part
    assert "catat SELL-nya dan pilih sinyal ini" in part
    done = replace(OPEN, state="closed", reason="stop", exit=90.0)
    late = lk.message(SPOT, done, lk.judge(SPOT, done, 89.0), "ETH", 89.0, first=True)
    assert "JUAL SEMUA" in late  # recorded after it was already over
    p = lk.Linked("weeks", 1, False, 100.0, SPOT.entry_ms, 1.0, 1.0)
    t = pp.Trade("open", p.entry_ms, 100.0, 70.0, 0.3)
    long_term = lk.message(p, t, lk.judge(p, t, 100.0), "BTC", 100.0, first=True)
    assert "TP1" not in long_term and "trend-nya patah" in long_term and "jangka panjang" in long_term


def test_every_mode_has_a_term_and_a_strategy() -> None:
    assert {mo.term_of(m.key) for m in mo.MODES} == {"days", "weeks"}
    assert mo.term_of("spot_weeks_gone") == "weeks" and mo.term_of("gone") == "days"
    assert (
        mo.strategy_of("futures_hours_fade") == "fade_hourly_short" and mo.strategy_of("gone") == "trend_1d"
    )
    assert math.isclose(sum(lk.parts(SPOT)), 0.5)


def test_a_position_bought_in_a_sharp_fall_has_no_targets_and_two_days() -> None:
    key = mo.strategy_of("spot_fall")
    assert key == "fall_hourly" and mo.plan_of("spot_fall") is dr.FALL_PLAN
    n = 400
    t = np.arange(n, dtype=np.int64) * M15 + 1_798_000_200_000 // M15 * M15
    flat = np.full(n, 100.0)
    b = Bars(Timeframe.M15, t, flat, flat + 1, flat - 1, flat, np.ones(n))
    entry_ms = int(t[-1]) + M15 - 40 * HOUR_MS
    p = lk.Linked("days", 1, False, 100.0, entry_ms, 1.0, 1.0, plan=mo.plan_of("spot_fall"))
    held = pp.follow_own(b, key, entry_ms, 100.0, 5.0, COSTS)
    assert held is not None and held.state == "open"
    assert held.stop == pytest.approx(90.0) and held.targets == []
    said = lk.message(p, held, lk.judge(p, held, 100.0), "SOL", 100.0, first=True)
    assert "TP1" not in said and layout.clock(entry_ms + 2 * DAY_MS) in said

    old = entry_ms - 10 * HOUR_MS
    p = lk.Linked("days", 1, False, 100.0, old, 1.0, 1.0, plan=mo.plan_of("spot_fall"))
    over = pp.follow_own(b, key, old, 100.0, 5.0, COSTS)
    assert over is not None and (over.state, over.reason) == ("closed", "time")
    got = lk.judge(p, over, 100.0)
    assert got.advice.decision == "FULL_SELL" and "Sudah 2 hari" in " ".join(got.advice.reasons)
