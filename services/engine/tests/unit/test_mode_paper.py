"""PAPER trades of the modes: the same trades as the history test, candle by candle and after a restart."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from tests.synthetic import T0, trending_15m
from valtrixo.alerts import layout
from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.db.models import ModeTrade
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import paper_messages as text
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.forecast.features import Funding
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars, aggregate

COSTS = rec.costs_for("spot", 0.1, None, 5)
FREE = ExecutionRules(fee=0.0, market_cost=0.0)
M15 = rec.M15


def cut(b: Bars, a: int, z: int) -> Bars:
    return Bars(b.timeframe, *(x[a:z] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume)))


@pytest.mark.parametrize("key", ["trend_1d", "fall_hourly"])
@pytest.mark.parametrize(("seed", "wave", "reach"), [(1, 0.02, 9), (2, 0.05, 2), (3, 0.08, 4)])
def test_short_term_trades_are_those_of_the_history_test(
    seed: int, wave: float, reach: float, key: str
) -> None:
    b = trending_15m(60 * 96, seed=seed, drift=0.0, wave=wave, period=700)
    atr = float(np.mean(b.high - b.low)) * reach
    t = np.arange(int(b.open_time[0]), int(b.open_time[-1]), 32 * M15, dtype=np.int64)
    funding = Funding(t, np.full(len(t), 0.0004))
    reasons, same = set(), 0
    for i in range(500, 60 * 96 - 1000, 137):
        for paid in (None, funding):
            old = rec.simulate(b, i, key, 1, atr, math.nan, COSTS, paid, daily_marks=True)
            signal = int(b.open_time[i]) + M15
            new = pp.follow_days(
                cut(b, i + 1, len(b)), key, signal, signal, float(b.close[i]), atr, COSTS, 1, paid
            )
            if old is None:
                assert new.state == "missed"
                continue
            assert new.state == "closed" and old.closed
            assert (new.entry_ms, new.exit_ms) == (old.entry_ms, old.exit_ms)
            assert new.result == pytest.approx(old.result, abs=1e-9)
            assert new.stop_distance == pytest.approx(old.stop_distance)
            assert [m for m, _x in new.marks] == [m for m, _x in old.marks]
            assert [x for _m, x in new.marks] == pytest.approx([x for _m, x in old.marks], abs=1e-9)
            reasons.add(new.reason)
            same += 1
    assert same > 20
    if key == "fall_hourly":  # no targets, so nothing but the stop and the two days
        assert "time" in reasons and reasons <= {"stop", "time"} and (reach != 2 or len(reasons) == 2)
    else:
        assert reach == 9 or len(reasons) >= 3  # stops, targets and time limits all agree


def test_a_short_term_trade_is_known_in_steps_that_never_contradict() -> None:
    """Seen candle by candle, a trade waits, opens and closes once; the entry never moves afterwards."""
    b = trending_15m(40 * 96, seed=4, drift=0.0002, wave=0.06, period=800)
    atr = float(np.mean(b.high - b.low)) * 9
    i = 1000
    signal, price = int(b.open_time[i]) + M15, float(b.close[i])

    def at(n: int, first: int = signal) -> pp.Trade:
        return pp.follow_days(cut(b, i + 1, n), "trend_1d", signal, first, price, atr, COSTS)

    whole = at(len(b))
    assert whole.state == "closed" and whole.exit_ms is not None
    assert at(i + 1).state == "waiting" and at(i + 1).stop is not None
    seen = [at(n) for n in range(i + 2, i + 1 + (whole.exit_ms - signal) // M15 + 1)]
    opened = [t for t in seen if t.state != "waiting"]
    assert {(t.entry_ms, t.entry) for t in opened} == {(whole.entry_ms, whole.entry)}
    assert [t.state for t in opened[:-1]] == ["open"] * (len(opened) - 1) and opened[-1].state == "closed"
    stops = [t.stop for t in opened if t.state == "open"]
    assert stops == sorted(stops)  # a long's stop is only ever raised
    # decided an hour late: it cannot enter on candles from before that
    late = at(len(b), signal + 4 * M15)
    assert late.entry_ms is None or late.entry_ms >= signal + 4 * M15


def test_orders_are_those_of_the_history_test() -> None:
    m15 = trending_15m(260 * 96, seed=5, drift=0.0002, wave=0.05, period=900)
    h1, d1 = aggregate(m15, Timeframe.H1), aggregate(m15, Timeframe.D1)
    btc = rec.frames_from(h1, d1)
    coin = mo.DaysCoin("AUSDT", 1, mo.HOURLY_TREND, h1, d1, btc, mo.Market.of(d1), COSTS)
    b, key = coin.bars, mo.HOURLY_TREND[0]
    mornings = mo.Mornings.of(d1, btc[Timeframe.H4])
    seen = {True: 0, False: 0}
    for t, _ok in coin.orders(key, [(T0 + 60 * DAY_MS, T0 + 250 * DAY_MS)]):
        d = int(np.flatnonzero(mornings.at == t.signal_ms)[0])
        level, atr = float(mornings.level[d]), float(mornings.atr[d])
        i = int(np.searchsorted(b.open_time, t.signal_ms))
        until = t.signal_ms + DAY_MS

        def at(n: int, *, i: int = i, level: float = level, atr: float = atr, t: Any = t) -> pp.Trade:
            part = cut(b, i, n)
            return pp.follow_order(
                part, key, t.signal_ms, t.signal_ms, t.signal_ms + DAY_MS, level, atr, COSTS
            )

        new = at(len(b))
        seen[t.filled] += 1
        if not t.filled:
            assert new.state == "missed" and new.reason == "order" and new.entry_ms is None
            assert at(i + 95).state == "waiting" and at(i + 96).state == "missed"
            continue
        assert new.entry_ms == t.entry_ms < until and new.state == "closed" and new.exit_ms == t.exit_ms
        assert new.result == pytest.approx(t.result, abs=1e-9)
        assert new.stop_distance == pytest.approx(t.stop_distance)
        assert [x for _m, x in new.marks] == pytest.approx([x for _m, x in t.marks], abs=1e-9)
        # seen candle by candle it waits, and its entry never moves once it is there
        j = int(np.searchsorted(b.open_time, t.entry_ms))
        assert at(j).state == "waiting" and at(j).stop is not None
        assert (at(j + 1).entry_ms, at(j + 1).entry) == (new.entry_ms, new.entry)
    assert min(seen.values()) > 5


def test_a_price_that_runs_away_or_falls_through_the_stop_is_not_bought() -> None:
    t = T0 + np.arange(40, dtype=np.int64) * M15

    def flat(p: float) -> Bars:
        x = np.full(40, p)
        return Bars(Timeframe.M15, t, x, x * 1.001, x * 0.999, x, np.full(40, 1.0))

    far = pp.follow_days(flat(120), "trend_1d", T0, T0, 100, 5, COSTS)
    assert far.state == "missed" and far.reason == "zone"
    fell = pp.follow_days(flat(80), "trend_1d", T0, T0, 100, 5, COSTS)
    assert fell.state == "missed" and fell.reason == "invalid"
    assert pp.follow_days(cut(flat(120), 0, 15), "trend_1d", T0, T0, 100, 5, COSTS).state == "waiting"


def weeks_world(seed: int) -> tuple[Bars, Bars, mo.Market]:
    m15 = trending_15m(420 * 96, seed=seed, drift=0.00004, wave=0.25, period=9000)
    d1 = aggregate(m15, Timeframe.D1)
    strong = np.ones(len(d1), dtype=bool)
    strong[330:] = False
    return m15, d1, mo.Market(d1.open_time + DAY_MS, strong)


def test_shorts_are_those_of_the_history_test_too() -> None:
    b = trending_15m(60 * 96, seed=6, drift=0.0, wave=0.06, period=700)
    atr = float(np.mean(b.high - b.low)) * 3
    same, won = 0, 0
    for i in range(500, 60 * 96 - 1000, 137):
        old = rec.simulate(b, i, "fade_1d_short", -1, atr, math.nan, COSTS, None, daily_marks=True)
        signal = int(b.open_time[i]) + M15
        new = pp.follow_days(
            cut(b, i + 1, len(b)), "fade_1d_short", signal, signal, float(b.close[i]), atr, COSTS, -1
        )
        if old is None:
            assert new.state == "missed"
            continue
        assert (new.entry_ms, new.exit_ms) == (old.entry_ms, old.exit_ms)
        assert new.result == pytest.approx(old.result, abs=1e-9)
        assert new.entry is not None and new.targets[0] < new.entry
        same, won = same + 1, won + (old.result > 0)
    assert same > 20 and 0 < won < same


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_long_term_trades_are_those_of_the_history_test(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mo, "MARKET_DAYS", 1)
    m15, d1, market = weeks_world(seed)
    atr = ind.atr(d1.high, d1.low, d1.close, 14)
    old = mo.weeks_trades("AUSDT", d1, market, [(T0, T0 + 500 * DAY_MS)], COSTS)
    assert len(old) >= 2
    nothing = cut(m15, 0, 0)
    for t in old:
        i = int(np.searchsorted(d1.open_time, t.signal_ms)) - 1
        new = pp.follow_weeks(d1, nothing, t.signal_ms, t.signal_ms, float(atr[i]), market, COSTS)
        assert (new.state == "closed") == t.closed and new.entry_ms == t.entry_ms
        assert new.result == pytest.approx(t.result, abs=1e-9)
        assert new.stop_distance == pytest.approx(t.stop_distance)
        assert [x for _m, x in new.marks] == pytest.approx([x for _m, x in t.marks], abs=1e-9)
        if not t.closed:
            continue
        assert new.exit_ms == t.exit_ms
        # seen live: closed daily candles plus today's 15m ones, at any hour of the trade's life
        entry = pp.follow_weeks(
            cut(d1, 0, i + 1),
            cut(m15, (i + 1) * 96, (i + 1) * 96 + 1),
            t.signal_ms,
            t.signal_ms,
            float(atr[i]),
            market,
            COSTS,
        )
        assert entry.state == "open" and entry.entry == new.entry
        ref = (t.entry_ms, float(d1.open[i + 1]))
        for n in range((i + 1) * 96 + 7, (t.exit_ms - T0) // M15 - 96, 501):
            days = n // 96
            live = pp.follow_weeks(
                cut(d1, 0, days),
                cut(m15, days * 96, n),
                t.signal_ms,
                t.signal_ms,
                float(atr[i]),
                market,
                COSTS,
                ref,
            )
            assert live.state == "open" and live.entry == new.entry
        done = pp.follow_weeks(
            cut(d1, 0, (t.exit_ms - T0) // DAY_MS),
            nothing,
            t.signal_ms,
            t.signal_ms,
            float(atr[i]),
            market,
            COSTS,
            ref,
        )
        assert done.state == "closed" and done.reason == new.reason
        assert done.result == pytest.approx(new.result, abs=2e-3)  # today's open instead of tomorrow's


def test_a_long_term_stop_is_noticed_during_the_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mo, "MARKET_DAYS", 1)
    closes = np.linspace(100, 200, 120)
    t = T0 + np.arange(120, dtype=np.int64) * DAY_MS
    d1 = Bars(Timeframe.D1, t, closes, closes * 1.01, closes * 0.99, closes, np.ones(120))
    market = mo.Market(t + DAY_MS, np.ones(120, dtype=bool))
    now = int(t[-1]) + DAY_MS
    q = now + np.arange(4, dtype=np.int64) * M15
    x = np.array([200.0, 190.0, 170.0, 175.0])
    today = Bars(Timeframe.M15, q, x, x + 1, np.array([199.0, 189.0, 165.0, 174.0]), x, np.ones(4))
    got = pp.follow_weeks(d1, today, now, now, 10.0, market, FREE)
    assert got.state == "closed" and got.reason == "stop" and got.exit == 170.0  # 200 - 3 x 10
    assert got.exit_ms == int(q[2]) + M15 and got.result == pytest.approx(-0.15)
    gone = pp.stopped_trading(
        pp.follow_weeks(d1, cut(today, 0, 2), now, now, 10.0, market, FREE), 190.0, now, now + 4 * DAY_MS
    )
    assert gone.state == "closed" and gone.reason == "gone" and gone.exit == 190.0


# ------------------------------------------------------------------------------------------- the account
def test_new_positions_follow_the_limits_of_the_history_test() -> None:
    assert pp.position_value([], 0.10) == (pytest.approx(0.10), 1.0)  # 1% risk over a 10% stop
    assert pp.position_value([], 0.01)[0] == pytest.approx(0.20)  # at most 20% in one coin
    ten = [pp.Held(0.05, 0.0, True)] * 10
    assert pp.position_value(ten, 0.10)[0] == 0.0
    full = [pp.Held(0.20, 0.0, True)] * 5
    assert pp.position_value(full, 0.10)[0] == 0.0  # never more than the account's own money
    grown = [pp.Held(0.20, 0.50, False), pp.Held(0.10, -0.10, True)]
    value, worth = pp.position_value(grown, 0.10)
    assert worth == pytest.approx(1.09) and value == pytest.approx(0.0109 / 0.10)


# -------------------------------------------------------------------------------------------- messages
REPORT: dict[str, Any] = {
    "potential": {
        "trades": 240,
        "stop_pct": -10.0,
        "win": 0.46,
        "up_pct": [5.0, 17.0],
        "down_pct": [-10.0, -3.0],
        "up_days": [7.0, 7.0],
        "down_days": [3.0, 7.0],
    }
}


def row(**kw: Any) -> ModeTrade:
    values = {
        "id": 1,
        "mode": "spot_days",
        "market": "spot",
        "symbol": "SOLUSDT",
        "side": "long",
        "price": 100.0,
        "atr": 5.0,
        "share": 0.10,
        "stop": 90.0,
        "targets": [120.0, 140.0],
        "hits": [],
        "potential": pp.potential_for(REPORT, 0.10),
    }
    return ModeTrade(**(values | kw))


def test_potential_is_scaled_to_the_coins_own_stop() -> None:
    p = pp.potential_for(REPORT, 0.05)
    assert p is not None and p["up_pct"] == [2.5, 8.5] and p["down_pct"] == [-5.0, -1.5]
    assert p["up_days"] == [7.0, 7.0] and p["win"] == 0.46
    assert pp.potential_for({"potential": None}, 0.05) is None


def test_a_signal_says_what_how_much_and_until_when() -> None:
    until, by = datetime(2026, 12, 24, 4, tzinfo=UTC), datetime(2026, 12, 31, 4, tzinfo=UTC)
    said = text.signal_text(row(), "days", until=until, close_by=by)
    for words in (
        "🟢 <b>BUY SOL</b> (PAPER)\nSpot, jangka pendek.",
        "paling lambat 24 Des 11:00 WIB",
        "Stop   90   -10.0%",
        "TP1    120  +20.0%",
        "Jual 30% di TP1, 20% di TP2, sisanya ikut trailing stop",
        "<b>+5% sampai +17%</b>, dalam 7 hari",
        "Kalau gagal: <b>-3% sampai -10%</b>, dalam 3 sampai 7 hari",
        "46 dari 100",
        "Bukan jaminan",
        "Ditutup paling lambat 31 Des 11:00 WIB",
        "10% modal",
        "jangan pakai uang asli",
    ):
        assert words in said, words
    zone = dr.entry_zone(100, 5, 1)
    assert f"{zone.low:g}" in said
    long_term = text.signal_text(row(mode="spot_weeks", targets=[]), "weeks", until=None, close_by=None)
    assert "jangka panjang" in long_term and "TP1" not in long_term and "trend-nya patah" in long_term
    futures = text.same_text(row(market="futures"), "days")
    assert "LONG SOL</b> (PAPER)\nFutures 1x" in futures and "Pilih salah satu" in futures


def test_a_buy_in_a_sharp_fall_says_that_it_is_one() -> None:
    until, by = datetime(2026, 12, 24, 4, tzinfo=UTC), datetime(2026, 12, 26, 4, tzinfo=UTC)
    t = row(mode="spot_fall", targets=[])
    said = text.signal_text(t, "days", until=until, close_by=by)
    for words in (
        "🟢 <b>BUY SOL</b> (PAPER)\nSpot, beli saat jatuh tajam.",
        "Stop   90",
        "Tanpa target: jual semua kalau kena stop atau waktunya habis.",
        "Ditutup paling lambat 26 Des 11:00 WIB",
    ):
        assert words in said, words
    assert "TP1" not in said and "trailing" not in said
    over = {"exit_price": 104.0, "exit_reason": "time", "result": 0.038}
    assert "Alasannya: sudah 2 hari." in text.closed_text(row(mode="spot_fall", targets=[], **over), "days")
    assert "Alasannya: sudah 7 hari." in text.closed_text(row(**over), "days")


def test_a_short_reads_as_a_short() -> None:
    t = row(market="futures", side="short", stop=110.0, targets=[80.0, 60.0])
    until = datetime(2026, 12, 24, 4, tzinfo=UTC)
    said = text.signal_text(t, "days", until=until, close_by=until)
    zone = dr.entry_zone(100, 5, -1)
    for words in (
        "🔴 <b>SHORT SOL</b> (PAPER)\nFutures 1x",
        f"Entry  {zone.low:g} - {zone.high:g}",
        "Stop   110  +10.0%",
        "TP1    80   -20.0%",
        "Tutup 30% di TP1",
        "berhasil: <b>+5% sampai +17%</b>",
    ):
        assert words in said, words
    assert "Tutup 30%" in text.target_text(t, "days", "tp1")
    joined = text.joined_text("Futures SHORT (dicek tiap jam)")
    assert "Futures SHORT" in joined and "Versi harian" not in joined
    assert "Versi harian" in text.joined_text("Spot jangka pendek (dicek tiap jam)", "harian")


def test_later_messages_say_what_happened() -> None:
    t = row(entry_price=101.0)
    first = text.target_text(t, "days", "tp1")
    assert "✅ <b>SOL: TP1 tercapai</b>" in first and "Harga 120. Jual 30%, stop sisanya dipindah" in first
    assert "Jual 20%, sisanya ikut trailing stop" in text.target_text(t, "days", "tp2")
    t = row(exit_price=88.0, exit_reason="trend", result=-0.123)
    sold = text.closed_text(t, "weeks")
    assert "❌ <b>JUAL SOL, hasil -12.3%</b>" in sold and "trend-nya patah" in sold
    even = text.closed_text(row(market="futures", exit_reason="stop", result=0.0), "days")
    assert "⚪ <b>TUTUP SOL, hasil 0%</b>" in even
    assert "zona entry" in text.missed_text(t, "days", "zone")
    down = text.start_text(["Spot jangka pendek"], False, -30.2)
    assert "BTC 30% di bawah rata-rata 200 harinya" in down and "tidak ada sinyal baru" in down
    assert "sehat lagi" in text.market_text(True, 1.4) and "melemah" in text.market_text(False, -0.5)


def test_a_trial_never_reads_as_a_signal_to_follow() -> None:
    until, by = datetime(2026, 12, 24, 4, tzinfo=UTC), datetime(2026, 12, 31, 4, tzinfo=UTC)
    t = row(mode="spot_hours_weak")
    said = text.signal_text(t, "days", until=until, close_by=by, usual=-0.1)
    for words in (
        "🧪 <b>BUY SOL</b> (PAPER, uji tanpa filter)\nSpot, jangka pendek.",
        "Stop   90   -10.0%",
        "Mode utama tidak ambil ini, karena BTC di bawah rata-rata 200 harinya.",
        "Catatannya ditutup paling lambat 31 Des 11:00 WIB.",
        "di histori rata-ratanya kurang lebih impas (-0.1% per trade)",
        "Jangan pakai uang asli.",
    ):
        assert words in said, words
    for words in ("Masuk paling lambat", "Makin cepat", "Kalau berhasil", "Jual 30%"):
        assert words not in said, words
    assert "Trade seperti ini" not in text.signal_text(t, "days", until=until, close_by=by)
    same = text.same_text(row(mode="futures_hours_long_weak", market="futures"), "days")
    assert "uji tanpa filter" in same and "Pilih salah satu" not in same
    for later in (
        text.missed_text(t, "days", "zone"),
        text.target_text(t, "days", "tp1"),
        text.closed_text(row(mode="spot_hours_weak", exit_price=88.0, result=-0.1), "days"),
    ):
        assert "(PAPER, uji tanpa filter)" in later
    assert "(PAPER)" in text.closed_text(row(exit_price=88.0, result=-0.1), "days")


def test_the_start_of_the_trials_gives_their_history() -> None:
    said = text.trial_text(
        [
            ("Spot jangka pendek", {"trades": 87, "average_pct": 0.1}),
            ("Futures LONG", {"trades": 90, "average_pct": -1.2}),
            ("Lain", {"trades": 0, "average_pct": None}),
        ]
    )
    for words in (
        "Uji tanpa filter BTC dimulai",
        "Spot jangka pendek: 87 trade di histori, rata-ratanya kurang lebih impas (+0.1% per trade)",
        "Futures LONG: 90 trade di histori, rata-ratanya rugi (-1.2% per trade)",
        "Lain: belum ada trade di histori",
        "tidak dihitung ke syarat uang asli",
    ):
        assert words in said, words


def boxes(said: str) -> list[str]:
    return [line for box in re.findall(r"<pre>(.*?)</pre>", said, re.S) for line in box.split("\n")]


def test_the_morning_list_says_what_to_place_and_what_to_cancel() -> None:
    until = datetime(2026, 12, 25, tzinfo=UTC)
    sol = row(mode="spot_orders", order_until=until)
    bnb = row(mode="spot_orders", symbol="BNBUSDT", order_until=until, price=851.2, stop=810.0, share=0.2)
    prices = {"SOLUSDT": 98.0, "BNBUSDT": 850.0}
    said = text.orders_text([sol, bnb], prices, {"BNBUSDT"}, ["ADAUSDT"], strong=True)
    for words in (
        "🔔 <b>Order pagi: SOL, BNB</b> (PAPER)\nSpot, jangka pendek. Berlaku sampai 25 Des 07:00 WIB.",
        "Stop Limit",
        "<b>SOL</b>: naik 2.0% lagi, ukuran 10% modal\n",
        "Pemicu  100",
        "Limit   101",
        "Stop    90   -10.0%",
        "TP1     120  +20.0%",
        "<b>BNB</b>: naik 0.1% lagi, ukuran 20% modal. Sama dengan kemarin, biarkan",
        "<b>Batalkan di Binance</b>\nADA.",
        "juga kalau kamu belum pasang",
        "jangan pakai uang asli",
    ):
        assert words in said, words
    assert said.index("<b>BNB</b>") < said.index("<b>SOL</b>")  # the nearest first
    assert max(map(len, boxes(said))) <= layout.WIDTH and len(boxes(said)) == 10
    many = [row(symbol=f"C{i}USDT", order_until=until) for i in range(10)]
    whole = text.orders_text(many, {t.symbol: 99.0 for t in many}, (), (), strong=True)
    assert "Order pagi: 10 koin" in whole and len(whole) < layout.LIMIT and "Batalkan" not in whole
    weak = text.orders_text([], {}, (), ["ADAUSDT", "SOLUSDT"], strong=False)
    assert "Batalkan order kemarin" in weak and "pasarnya melemah" in weak and "ADA, SOL." in weak
    assert "tidak ada koin" in text.orders_text([], {}, (), ["ADAUSDT"], strong=True)


def test_an_order_that_is_hit_helps_with_and_without_the_order() -> None:
    until, by = datetime(2026, 12, 24, 4, tzinfo=UTC), datetime(2026, 12, 31, 4, tzinfo=UTC)
    t = row(mode="spot_orders", order_until=until, entry_price=100.2)

    def said(price: float | None) -> str:
        return text.order_hit_text(t, "days", price=price, until=until, close_by=by)

    first = said(100.6)
    for words in (
        "🟢 <b>BUY SOL, order pagi kena</b> (PAPER)\nSpot, jangka pendek.",
        "Entry  100.2",
        "Stop   90   -10.2%",
        "<b>Sudah pasang order</b>\nCek sudah terisi, lalu pasang stop",
        "<b>Belum pasang</b>\nMasih boleh beli di 97.5 - 101, paling lambat 24 Des 11:00 WIB",
        "Harga sekarang 100.6.",
        "46 dari 100",
        "Ditutup paling lambat 31 Des 11:00 WIB",
    ):
        assert words in first, words
    assert max(map(len, boxes(first))) <= layout.WIDTH
    gone = said(103.0)
    assert "lewat dari batas 101. Jangan dikejar." in gone and "Masih boleh" not in gone
    assert "Masih boleh beli" in said(None) and "Harga sekarang" not in said(None)
    joined = text.joined_text("Spot jangka pendek", "per jam", orders=True)
    assert "jam 07:00 WIB" in joined and "Versi per jamnya tidak membuka trade baru lagi" in joined
