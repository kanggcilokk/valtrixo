"""How the Telegram messages look."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from valtrixo.alerts import layout as lo


def balanced(text: str) -> bool:
    """Every tag is closed, in the right order: Telegram refuses anything else."""
    still: list[str] = []
    for closes, name in re.findall(r"<(/?)([a-z]+)[^>]*>", text):
        if not closes:
            still.append(name)
        elif not still or still.pop() != name:
            return False
    return not still and not re.search(r"&(?!(lt|gt|amp|quot);)", text)


def test_prices_stand_under_each_other() -> None:
    rows = [("Entry", "2,877.92 - 2,943.7", ""), ("Stop", "2,658.81", "-9.0%"), ("TP1", "3,301.6", "+13.0%")]
    assert lo.levels(rows) == (
        "<pre>Entry  2,877.92 - 2,943.7\nStop   2,658.81   -9.0%\nTP1    3,301.6   +13.0%</pre>"
    )
    assert lo.levels([("Harga", "20", "")]) == "<pre>Harga  20</pre>"
    # a coin of a fraction of a cent still fits on a phone
    wide = lo.levels([("Entry", "0.0000059 - 0.0000062", ""), ("Stop", "0.00000512345", "-17.4%")])
    assert max(len(x) for x in lo.plain(wide).split("\n")) <= lo.WIDTH


def test_a_short_row_ends_in_words() -> None:
    got = lo.plain(lo.table([("", "Trade", "Hasil"), ("LONG", "12/30", "+3.1%"), ("SHORT", "belum lolos")]))
    assert got.split("\n") == ["       Trade  Hasil", "LONG   12/30  +3.1%", "SHORT  belum lolos"]
    assert lo.table([]) == ""


def test_the_owners_clock_and_empty_blocks() -> None:
    at = datetime(2026, 12, 29, 17, 5, tzinfo=UTC)
    assert lo.clock(at) == lo.clock(int(at.timestamp() * 1000)) == "30 Des 00:05 WIB"
    assert lo.message("a", "", "b") == "a\n\nb" and lo.section("x") == "" and lo.fold("") == ""
    assert lo.points(["satu"]) == "satu" and lo.points(["a", "b"]) == "• a\n• b"


@pytest.mark.parametrize("limit", range(5, 90))
def test_a_long_message_is_cut_between_tags(limit: int) -> None:
    text = "🟢 <b>BUY ETH</b> (PAPER)\n<pre>Stop  90 &amp; 91</pre>\n" + lo.fold("a &lt; b <i>c</i>")
    cut = lo.clip(text, limit)
    assert len(cut) <= limit and balanced(cut) and lo.plain(cut).rstrip("…") in lo.plain(text)


def test_a_message_that_fits_is_left_alone() -> None:
    assert lo.clip("<b>x</b>") == "<b>x</b>" and lo.clip("y" * 5000) == "y" * 3999 + "…"
