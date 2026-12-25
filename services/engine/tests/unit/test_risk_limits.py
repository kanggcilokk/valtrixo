"""The Risk Engine's rules (docs/RISK_MANAGEMENT.md): what may a live signal still cost?"""

from __future__ import annotations

from decimal import Decimal

import pytest

from valtrixo.risk import limits as rl

D = Decimal
COST = D("0.001")


def book(*positions: rl.Position, today: str = "0", capital: str = "1000", **limits: str) -> rl.Book:
    of = {"direction": "3", "daily": "3", "exposure": "50"} | limits
    return rl.Book(
        rl.Limits(D(capital), D(of["direction"]), D(of["daily"]), D(of["exposure"])),
        realized_today=D(today),
        positions=list(positions),
    )


def held(
    side: rl.Side,
    risk: str | None,
    value: str = "20",
    source: rl.Source = "journal",
    symbol: str = "BTCUSDT",
    **more: object,
) -> rl.Position:
    lost = D(risk) if risk is not None else None
    return rl.Position(source, symbol, "futures", side, D(value), lost, **more)  # type: ignore[arg-type]


def codes(v: rl.Verdict) -> list[str]:
    return [r.code for r in v.reasons]


# ------------------------------------------------------------------------------------- loss at the stop
def test_loss_at_the_stop_has_the_costs_in_it():
    # 100 -> 95, 2 pieces: 10 of price, and 0.1% of 100 and of 95 on each piece
    assert rl.loss_at("long", D(100), D(95), D(2), COST) == D("10.390")
    assert rl.loss_at("short", D(100), D(105), D(2), COST) == D("10.410")
    # an average price of the Portfolio already has the buying fee in it
    assert rl.loss_at("long", D(100), D(95), D(2), COST, D(0)) == D("10.190")


def test_a_stop_that_locks_in_a_gain_costs_nothing():
    assert rl.loss_at("long", D(100), D(105), D(2), COST) == 0
    assert rl.loss_at("short", D(100), D(95), D(2), COST) == 0


def test_past_the_stop_the_price_counts():
    assert rl.worst("long", D(95), D(97)) == D(95)
    assert rl.worst("long", D(95), D(90)) == D(90)
    assert rl.worst("short", D(105), D(103)) == D(105)
    assert rl.worst("short", D(105), D(110)) == D(110)
    assert rl.worst("long", D(95), None) == D(95)


# ----------------------------------------------------------------------------------------- 3% each way
def test_a_signal_may_fill_its_direction_up_to_the_limit():
    v = rl.judge(book(held("long", "20")), "long", D(10), D(50))
    assert not v.held and v.before_pct == D(2) and v.after_pct == D(3)


def test_one_cent_over_the_limit_is_over():
    v = rl.judge(book(held("long", "20")), "long", D("10.10"), D(50))
    assert codes(v) == ["direction_limit"] and v.after_pct == D("3.01")
    assert "Total risiko LONG jadi 3.01% modal" in v.reasons[0].text
    assert "Batasnya 3%" in v.reasons[0].text


@pytest.mark.parametrize("side", ["long", "short"])
def test_directions_are_counted_apart(side: rl.Side):
    other: rl.Side = "short" if side == "long" else "long"
    full = book(held(side, "30"))
    assert codes(rl.judge(full, side, D(10), D(50))) == ["direction_limit"]
    v = rl.judge(full, other, D(30), D(50))
    assert not v.held and v.before_pct == 0, "a full direction takes nothing of the other"


def test_long_and_short_do_not_cancel_each_other_out():
    both = book(held("long", "25"), held("short", "25"))
    assert rl.judge(both, "long", D(10), D(50)).after_pct == D("3.5")
    assert rl.judge(both, "short", D(10), D(50)).after_pct == D("3.5")
    assert not rl.judge(book(held("long", "30")), "short", D(30), D(50)).held, "6% in all is allowed"


def test_journal_portfolio_and_sent_signals_add_up():
    b = book(held("long", "10"), held("long", "10", source="portfolio"), held("long", "10", source="signal"))
    assert b.risk("long") == D(30)
    assert codes(rl.judge(b, "long", D(1), D(50))) == ["direction_limit"]


# ------------------------------------------------------------------------------------------ Portfolio
def test_a_coin_for_the_long_term_takes_nothing_of_any_limit():
    b = book(held("long", None, "5000", "portfolio", long_term=True))
    v = rl.judge(b, "long", D(30), D(500))
    assert not v.held and v.before_pct == 0
    assert b.long_term() == D(5000) and b.exposure() == 0, "it is written down"


def test_a_coin_without_an_invalidation_price_holds_nothing_back_but_is_exposure():
    b = book(held("long", None, "200", "portfolio"))
    assert not rl.judge(b, "long", D(30), D(100)).held
    assert b.exposure() == D(200) and b.room() == D(300)


# -------------------------------------------------------------------------------------------- Journal
def test_a_journal_position_without_a_stop_holds_back_its_own_direction_only():
    b = book(held("long", None, symbol="ETHUSDT"))
    v = rl.judge(b, "long", D(1), D(20))
    assert codes(v) == ["stop_missing"] and "Posisi LONG ETH di Jurnal" in v.reasons[0].text
    assert not rl.judge(b, "short", D(1), D(20)).held


# ----------------------------------------------------------------------------------------- daily loss
def test_the_daily_loss_is_what_was_closed_today():
    assert not rl.judge(book(today="-29.99"), "long", D(10), D(50)).held
    for side in ("long", "short"):
        v = rl.judge(book(today="-30"), side, D(10), D(50))
        assert codes(v) == ["daily_loss"] and "07:00 WIB" in v.reasons[0].text
    assert not rl.judge(book(today="500"), "long", D(10), D(50)).held


def test_open_losses_are_a_warning_and_never_hold_back():
    b = book(held("long", "10", open_pnl=D(-40)), held("short", "10", open_pnl=D(15)))
    assert not rl.judge(b, "long", D(10), D(50)).held
    warning = rl.open_loss_warning(b)
    assert warning is not None and "sedang rugi 40 USDT" in warning and "batas harian 30 USDT" in warning


def test_the_warning_about_open_losses_counts_what_was_closed_too():
    small = held("long", "10", open_pnl=D(-10))
    assert rl.open_loss_warning(book(small)) is None
    assert rl.open_loss_warning(book(small, today="-20")) is not None
    assert rl.open_loss_warning(book(small, today="-30")) is None, "that is held back already"
    assert rl.open_loss_warning(book(small, today="25")) is None


# -------------------------------------------------------------------------- what cannot be worked out
def test_without_capital_nothing_can_be_checked():
    v = rl.judge(book(capital="0"), "long", D(1), D(20))
    assert codes(v) == ["capital_missing"] and v.after_pct is None


def test_a_signal_without_a_size_is_held_back_and_says_why():
    v = rl.judge(book(), "long", None, None, "Ukuran posisi jadi nol.")
    assert codes(v) == ["size_unknown"] and v.reasons[0].text.endswith("Ukuran posisi jadi nol.")
    assert codes(rl.judge(book(), "long", D(0), D(0))) == ["size_unknown"]


def test_every_reason_is_given():
    b = book(held("long", "30", "470"), held("long", None), today="-50")
    v = rl.judge(b, "long", D(10), D(200))
    assert codes(v) == ["daily_loss", "stop_missing", "direction_limit"]
    tied = book(held("long", "30", "500"), held("long", None), today="-50")
    assert codes(rl.judge(tied, "long", D(10), D(200))) == [
        "daily_loss",
        "stop_missing",
        "exposure",
        "direction_limit",
    ]
    assert [r.code for r in rl.standing(tied, "short")] == ["daily_loss", "exposure"]


# ------------------------------------------------------------------------------------------- exposure
def test_at_the_exposure_limit_nothing_new_goes_out():
    b = book(held("long", "1", "300"), held("long", "1", "200", "portfolio"))
    v = rl.judge(b, "short", D(10), D(50))
    assert codes(v) == ["exposure"] and "sudah 50% modal" in v.reasons[0].text
    # the calculator then gives no size at all: one reason is enough
    assert codes(rl.judge(b, "short", D(0), D(0), "Margin habis.")) == ["exposure"]


def test_a_size_that_does_not_fit_any_more_is_a_warning():
    v = rl.judge(book(held("short", "1", "400")), "long", D(10), D(150))
    assert not v.held
    assert v.warnings == ("Sisa eksposurmu 100 USDT, jadi ukuran yang disarankan perlu dikecilkan.",)


def test_sent_signals_are_no_exposure_but_the_sum_is_told():
    b = book(held("long", "10", "333", "signal"))
    assert b.exposure() == 0
    v = rl.judge(b, "short", D(10), D(333))
    assert not v.held, "a LONG that was only sent may not stand in the way of a SHORT"
    assert len(v.warnings) == 1 and "eksposurmu jadi 66.6% modal" in v.warnings[0]
    assert rl.judge(book(), "short", D(10), D(333)).warnings == ()


def test_numbers_as_they_are_read():
    assert [rl.plain(D(x)) for x in ("3.00", "2.50", "0", "10", "-1.239")] == ["3", "2.5", "0", "10", "-1.24"]
