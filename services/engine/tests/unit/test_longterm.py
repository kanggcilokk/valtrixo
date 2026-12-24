"""The rule for coins held for months: when it says hold, what it says then, the range, and its test."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import longterm as lt
from valtrixo.decision import modes as mo
from valtrixo.decision.holdings import HeldCoin
from valtrixo.signals.bars import Bars

T0 = int(datetime(2020, 1, 1, tzinfo=UTC).timestamp() * 1000)


def daily(close: Any, first: int = T0) -> Bars:
    c = np.asarray(close, dtype=float)
    o = np.concatenate([[c[0]], c[:-1]])
    t = first + np.arange(len(c), dtype=np.int64) * DAY_MS
    return Bars(Timeframe.D1, t, o, np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99, c, np.ones(len(c)))


def values(xs: Any, first: int = T0) -> dict[int, float]:
    return {first + i * DAY_MS: float(x) for i, x in enumerate(xs) if math.isfinite(x)}


@pytest.fixture
def short_average(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mo, "MARKET_DAYS", 3)


COIN = HeldCoin(average_cost=200.0, last_buy_ms=T0, last_buy_price=200.0)


# -------------------------------------------------------------------------------------------- the market
def test_btc_changes_sides_only_with_some_room(short_average: None) -> None:
    #                       average   ->  100   100.3 101.7 100.7 97.7
    b = daily([100, 100, 100, 101, 104, 97, 92])
    r = lt.regimes(b, values(np.full(7, 1.5)))
    assert r.healthy.tolist() == [False, False, False, False, True, False, False]
    # 1% above is not far enough to become healthy, and 1% below not enough to stop
    b = daily([100, 100, 100, 104, 104, 101.5, 101.5])
    assert lt.regimes(b, values(np.full(7, 1.5))).healthy.tolist()[3:] == [True, True, True, True]
    assert not lt.regimes(b, {}).known[:2].any()


def test_btc_is_cheap_from_below_one_until_above_one_point_one(short_average: None) -> None:
    b = daily(np.linspace(100, 60, 9))  # falling: never healthy
    r = lt.regimes(b, values([1.2, 1.05, 0.99, 1.05, 1.09, 1.11, 1.05, 0.9]))
    # judged with the value of the day before
    assert r.cheap.tolist() == [False, False, False, True, True, True, False, False, True]
    assert not r.healthy.any() and r.hold.tolist() == r.cheap.tolist()


def test_a_late_mvrv_is_used_for_a_few_days_and_then_unknown(short_average: None) -> None:
    b = daily(np.linspace(100, 60, 12))
    r = lt.regimes(b, values([0.9, 0.9, 0.9, 0.9]))
    assert r.known.tolist() == [False, False, *[True] * 6, *[False] * 4]
    assert not r.cheap[8:].any()
    m = lt.market_now(r)
    assert m is not None and m.kind == "unknown" and not m.hold and m.mvrv is None
    rising = lt.market_now(lt.regimes(daily(np.linspace(100, 160, 12)), {}))
    assert rising is not None and rising.kind == "healthy" and rising.hold  # which does not need it


def test_later_days_never_change_an_earlier_answer() -> None:
    rng = np.random.default_rng(3)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 600)))
    mvrv = values(np.exp(np.cumsum(rng.normal(0, 0.03, 600))))
    whole = lt.regimes(daily(close), mvrv)
    for n in (250, 400, 599):
        known = {k: v for k, v in mvrv.items() if k < T0 + (n - 1) * DAY_MS}
        part = lt.regimes(daily(close[:n]), known)
        assert (
            part.hold.tolist() == whole.hold[:n].tolist() and part.known.tolist() == whole.known[:n].tolist()
        )


def test_the_market_now_knows_since_when(short_average: None) -> None:
    b = daily([100, 100, 100, 110, 112, 90, 80, 78, 77])
    m = lt.market_now(lt.regimes(b, values([1.5] * 6 + [0.95, 0.95, 0.95])))
    assert m is not None and m.kind == "cheap" and m.hold and m.mvrv == 0.95
    assert m.since == T0 + 8 * DAY_MS  # the close of the eighth candle, the first with 0.95 known
    assert m.distance_pct == pytest.approx((77 / ((80 + 78 + 77) / 3) - 1) * 100)
    # healthy and then cheap is one long yes
    b = daily([100, 100, 100, 110, 112, 90])
    m = lt.market_now(lt.regimes(b, values([0.9] * 6)))
    assert m is not None and m.kind == "cheap" and m.since == T0 + 3 * DAY_MS
    assert lt.market_now(lt.regimes(daily([100, 100]), {})) is None


# --------------------------------------------------------------------------------------------- the advice
def now(kind: lt.Kind, distance: float = -34.4, mvrv: float | None = 0.97) -> lt.MarketNow:
    return lt.MarketNow(kind, T0, distance, mvrv)


def test_a_long_term_coin_follows_the_market_and_not_its_own_stop() -> None:
    cheap = lt.decide_long(COIN, now("cheap"), 90.0, True)  # 55% under its cost, and still no advice to sell
    assert cheap.decision == "HOLD" and cheap.risks == [lt.NOT_SAFE]
    assert "BTC 34% di bawah rata-rata 200 harinya" in cheap.reasons[0] and "0,97x" in cheap.reasons[0]
    assert cheap.details["purpose"] == "long" and cheap.details["line"] is None
    healthy = lt.decide_long(COIN, now("healthy", 12.0, 1.8), 90.0, True)
    assert healthy.decision == "HOLD" and healthy.risks == [] and "di atas" in healthy.reasons[0]
    weak = lt.decide_long(COIN, now("weak", -12, 1.4), 210.0, True)
    assert weak.decision == "FULL_SELL" and weak.sell_pct == 1.0 and "belum murah" in weak.reasons[1]


def test_a_rule_that_did_not_pass_gives_no_advice_to_sell() -> None:
    a = lt.decide_long(COIN, now("weak", -12, 1.4), 210.0, False)
    assert a.decision == "HOLD" and a.sell_pct is None
    assert "belum lolos uji" in a.risks[0] and "di luar pasar dulu" in a.reasons[1]


def test_without_data_there_is_no_advice_to_sell_either() -> None:
    for m in (None, now("unknown", -12, None)):
        a = lt.decide_long(COIN, m, 210.0, True)
        assert a.decision == "HOLD" and "tidak ada saran jual" in a.reasons[1]


def test_the_owners_own_line_counts_for_the_long_term_but_never_for_keeping() -> None:
    own = HeldCoin(200.0, T0, 200.0, invalidation=100.0)
    assert lt.decide_long(own, now("healthy", 12, 1.8), 99.0, False).decision == "FULL_SELL"
    assert lt.decide_long(own, now("healthy", 12, 1.8), 101.0, True).decision == "HOLD"
    kept = lt.decide_keep(own, now("weak", -12, 1.4), 99.0)
    assert kept.decision == "HOLD" and any("batas yang kamu isi" in x for x in kept.risks)
    assert "-50,5%" in kept.reasons[1]
    assert lt.decide_keep(COIN, None, 300.0).risks == []


# ---------------------------------------------------------------------------------------------- the range
def test_the_range_grows_with_volatility_and_time() -> None:
    rng = np.random.default_rng(1)
    calm, wild = (100 * np.exp(np.cumsum(rng.normal(0, s, 500))) for s in (0.01, 0.05))
    a, b = lt.volatility(calm), lt.volatility(wild)
    assert a == pytest.approx(0.01, rel=0.1) and b == pytest.approx(0.05, rel=0.1)
    low, high = lt.price_range(100, 0.02, 100)
    assert low * high == pytest.approx(100**2)  # as far up as down, in factors
    assert high == pytest.approx(100 * math.exp(1.2816 * 0.2))
    assert lt.price_range(100, 0.02, 365)[1] > high
    assert lt.volatility(calm[:60]) is None


# ----------------------------------------------------------------------------------------------- the test
def test_prices_of_a_coin_that_stops_trading_lose_most_of_what_was_left() -> None:
    b = daily(np.linspace(100, 199, 100))
    kept = lt._prices(b, 10, 80)
    assert len(kept) == 81 and kept[0] == 110 and kept[-1] == 190
    gone = lt._prices(b, 60, 80)
    assert gone[39] == 199 and gone[40] == pytest.approx(199 * lt.GONE) == gone[-1]
    holes = Bars(
        Timeframe.D1,
        *(np.delete(x, [15, 16]) for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)),
    )
    assert lt._prices(holes, 10, 10).tolist()[4:8] == [114, 114, 114, 117]


def test_a_position_that_follows_the_rule_misses_the_days_it_is_out() -> None:
    price = np.array([100.0, 110, 99, 90, 108])
    value = lt._switched(price, np.array([True, True, False, False, True]), 0.0)
    assert value.tolist() == pytest.approx([1.1, 0.99, 0.99, 0.99])
    paid = lt._switched(price, np.array([True, True, False, False, True]), 0.01)
    assert paid[-1] == pytest.approx(0.99 * 0.99 * 0.99)  # bought and sold


def world(fall_first: bool = False) -> dict[str, Any]:
    """Years in which BTC and everything else rises and falls together, slowly enough for the average."""
    n = 1600
    wave = np.sin(np.arange(n) / 90 + (math.pi if fall_first else 0))
    rng = np.random.default_rng(8)
    names = ["BTCUSDT", *(f"C{i:02d}USDT" for i in range(1, 12))]
    bars = {s: daily(100 * np.exp(1.2 * wave + np.cumsum(rng.normal(0, 0.02, n)))) for s in names}
    end = T0 + n * DAY_MS
    spans = {s: [(T0 + 300 * DAY_MS, end)] for s in names}
    return {
        "daily": bars,
        "largest": {lt.TEST_COINS: spans, lt.RANGE_COINS: spans},
        "btc": bars["BTCUSDT"],
        "mvrv": values(np.full(n, 1.5)),
        "start": T0 + 300 * DAY_MS,
        "end": end,
        "cost": 0.0015,
    }


def test_the_history_test_compares_three_ways_and_counts_the_ranges() -> None:
    r = lt.history_test(**world())
    json.dumps(r, allow_nan=False)
    assert set(r["ways"]) == set(lt.WAYS) and r["buys"] == r["months"] * 12 >= lt.MIN_BUYS
    long, hold = r["ways"]["long"], r["ways"]["hold"]
    assert long["worst_tenth_pct"] > hold["worst_tenth_pct"] and long["fall_pct"] < hold["fall_pct"]
    assert len(r["halves"]) == 2 and [x["days"] for x in r["ranges"]] == list(lt.RANGE_DAYS)
    assert all(0 <= x["inside"] <= 1 and x["cases"] > 0 for x in r["ranges"])
    assert r["spells"] == []
    codes = {c["code"]: c["passed"] for c in r["checks"]}
    assert set(codes) == {"enough", "middle", "worst", "general", "halves"}
    assert r["verdict"] == ("passed" if all(codes.values()) else "failed")


def test_a_range_that_holds_too_little_is_not_used() -> None:
    w = world()
    jump = np.random.default_rng(2)  # calm days and one jump a quarter: a year's volatility says little
    for s, b in w["daily"].items():
        up = np.repeat(jump.choice([-1.5, 1.5], len(b) // 90 + 1), 90)[: len(b)]
        w["daily"][s] = daily(100 * np.exp(0.6 * up + np.cumsum(jump.normal(0, 0.001, len(b)))))
    r = lt.history_test(**(w | {"btc": w["daily"]["BTCUSDT"]}))
    assert not all(x["passed"] for x in r["ranges"])


def test_too_few_purchases_prove_nothing() -> None:
    w = world()
    r = lt.history_test(**(w | {"end": w["start"] + 400 * DAY_MS}))
    assert r["verdict"] == "failed" and not r["checks"][0]["passed"]
    none = lt.history_test(**(w | {"daily": {}}))
    assert none["verdict"] == "failed" and none["ways"] == {} and none["buys"] == 0


def test_every_time_btc_was_cheap_is_listed_once(short_average: None) -> None:
    close = np.concatenate([np.linspace(200, 100, 100), np.linspace(101, 300, 500)])
    mvrv = np.full(600, 1.5)
    mvrv[90:100] = 0.9
    mvrv[105:110] = 0.9  # the same bottom
    b = daily(close)
    (s,) = lt.cheap_spells(b, lt.regimes(b, values(mvrv)))
    assert s["at"] == T0 + 92 * DAY_MS and s["price"] == pytest.approx(close[91])
    assert s["after_pct"]["365"] == pytest.approx((close[91 + 365] / close[91] - 1) * 100)
    assert s["deepest_pct"] == pytest.approx((100 / close[91] - 1) * 100)


def test_months_start_on_the_first() -> None:
    a = int(datetime(2023, 11, 15, tzinfo=UTC).timestamp() * 1000)
    z = int(datetime(2024, 2, 1, tzinfo=UTC).timestamp() * 1000)
    got = [datetime.fromtimestamp(x / 1000, UTC) for x in lt.month_starts(a, z)]
    assert got == [datetime(2023, 12, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)]
