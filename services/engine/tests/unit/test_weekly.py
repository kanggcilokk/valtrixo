"""The weekly recap: which week, what it says and what the portfolio did."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from tests.unit.test_layout import balanced
from valtrixo.alerts import layout
from valtrixo.core.timeframes import DAY_MS, ms_to_datetime
from valtrixo.decision import weekly as w
from valtrixo.portfolio.ledger import Kind, Tx

START = datetime(2026, 12, 21, tzinfo=UTC)
END = START + timedelta(days=7)
WEAK = {
    "strong": False,
    "distance_pct": -29.6,
    "since": int(datetime(2026, 11, 13, tzinfo=UTC).timestamp()) * 1000,
}
STRONG = {
    "strong": True,
    "distance_pct": 6.2,
    "since": int(datetime(2026, 11, 19, tzinfo=UTC).timestamp()) * 1000,
}
ROWS = [
    w.Row("Spot pendek", True, 12, 4.21, 41),
    w.Row("LONG", True, 12, 3.1, 41),
    w.Row("Spot panjang", True, 14, -3.8, 41),
    w.Row("SHORT", False),
]


def tx(kind: Kind, quantity: str, day: float, asset: str = "USDT", price: str | None = None) -> Tx:
    at = START + timedelta(days=day)
    return Tx(None, kind, asset, D(quantity), at, D(price) if price else None)


def test_a_week_starts_on_monday() -> None:
    end = int(END.timestamp()) * 1000
    assert ms_to_datetime(end).weekday() == 0
    for hours, expected in ((0, end), (1, end), (7 * 24 - 1, end), (7 * 24, end + 7 * DAY_MS)):
        assert w.monday(end + hours * 3_600_000) == expected


def test_a_silent_week_says_so() -> None:
    said = w.text(
        w.Week(START, END, btc=(61240.0, -3.2), market=WEAK, modes=[replace(r, trades=0) for r in ROWS])
    )
    for words in (
        "Rekap mingguan",
        "21 sampai 27 Des 2026",
        "<b>Perlu kamu kerjakan</b>\nTidak ada.",
        "BTC 61,240, <b>-3.2%</b> dalam seminggu.",
        "30% di bawah rata-rata 200 harinya, sejak 13 Nov.",
        "mode yang cuma beli diam",
        "Belum ada yang memenuhi semua syarat",
        "belum lolos uji",
    ):
        assert words in said, words
    assert "Portfolio" not in said and "Jurnal" not in said and balanced(said)


def test_a_busy_week() -> None:
    money = w.Money(21900.28, 312.4, 1.43, False, [("ETH", 6.2), ("SOL", -3.1)])
    week = w.Week(
        START,
        END,
        ["🔔 <b>JUAL SEBAGIAN ETH</b> (Spot)"],
        (88240.0, 5.1),
        STRONG,
        ROWS,
        3,
        [6.4, -2.2],
        2,
        money,
        [24.1, -9.5],
        1,
    )
    said = w.text(week)
    for words in (
        "JUAL SEBAGIAN ETH",
        "3 dibuka, 2 selesai (rata-rata <b>+2.1%</b>), 2 masih jalan.",
        "Spot pendek   12/30  +4.2%",
        "Hari yang terhitung: 41 dari 60.",
        "Nilai <b>21,900.28 USDT</b>",
        "+312.40 USDT (+1.4%)",
        "SOL  -3.1%",
        "2 trade ditutup, hasil <b>+14.60 USDT</b>. 1 masih terbuka.",
    ):
        assert words in said, words
    assert balanced(said) and len(said) < layout.LIMIT
    for box in said.split("<pre>")[1:]:
        assert all(len(x) <= layout.WIDTH for x in box.split("</pre>")[0].split("\n"))
    ready = w.text(replace(week, modes=[replace(ROWS[0], ready=True), *ROWS[1:]]))
    assert "<b>Spot pendek</b> sudah memenuhi semua syarat" in ready
    assert "tanpa filter" not in said
    going = w.text(replace(week, modes=[w.Row("BTC dan ETH", True, 2, 1.0, 9, unproven=True)]))
    assert "BTC dan ETH belum lolos uji histori, jadi cuma buat dinilai." in going and "2/30" in going
    trial = w.text(replace(week, trials=[w.Row("Spot pendek", True, 5, -1.3)]))
    assert "<b>Uji tanpa filter BTC</b>" in trial and "Spot pendek 5 -1.3%" in " ".join(trial.split())
    assert "tidak dihitung ke syarat uang asli" in trial
    off = w.text(replace(week, modes=None))
    assert "PAPER" not in off
    none = w.text(replace(week, modes=[ROWS[3]]))
    assert "Belum ada mode yang lolos uji histori" in none


def test_the_portfolio_grows_by_prices_and_not_by_deposits() -> None:
    txs = [
        tx(Kind.DEPOSIT, "1000", -10),
        tx(Kind.BUY, "2", -9, "ETH", "100"),
        tx(Kind.DEPOSIT, "500", 2),
        tx(Kind.BUY, "1", 3, "SOL", "50"),
        tx(Kind.BUY, "1", 9, "SOL", "50"),  # after the week
    ]
    got = w.money(txs, START, END, ({"ETH": 110.0, "SOL": 40.0}, {"ETH": 121.0, "SOL": 60.0}))
    # before: 800 + 2 x 110; after: 1250 + 2 x 121 + 60; 500 of it was put in
    assert got.total == pytest.approx(1552) and got.gain == pytest.approx(1552 - 1020 - 500)
    assert got.gain_pct == pytest.approx(32 / 1020 * 100) and not got.coins_only
    assert got.moves == [("SOL", pytest.approx(50)), ("ETH", pytest.approx(10))]


def test_a_missing_deposit_or_price_is_not_papered_over() -> None:
    bought = [tx(Kind.BUY, "2", -9, "ETH", "100")]
    got = w.money(bought, START, END, ({"ETH": 110.0}, {"ETH": 121.0}))
    assert got.coins_only and got.total == pytest.approx(242) and got.gain == pytest.approx(22)
    assert got.gain_pct is None  # there is nothing sound to compare it with
    assert "Nilai koin" in w._money(got)
    unknown = w.money(bought, START, END, ({"ETH": 110.0}, {}))
    assert unknown.total is None and unknown.missing == ["ETH"] and "Harga ETH belum ada" in w._money(unknown)
    fresh = w.money(bought, START, END, ({}, {"ETH": 121.0}))
    assert fresh.total == pytest.approx(242) and fresh.gain is None and fresh.moves == []
    started = w.money([tx(Kind.DEPOSIT, "100", 1)], START, END, ({}, {}))
    assert started.total == 100 and started.gain == 0 and started.gain_pct is None


def test_many_coins_are_shortened_to_the_best_and_the_worst() -> None:
    moves = [(f"C{i}", 10.0 - i) for i in range(9)]
    said = w._money(w.Money(1.0, moves=moves))
    assert [x in said for x in ("C0", "C2", "C3", "C6", "C7", "C8")] == [True, True, False, False, True, True]
