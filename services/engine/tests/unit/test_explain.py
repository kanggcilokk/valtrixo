"""The AI as explainer: what it is told, and what is refused."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from valtrixo.ai import explain as ex
from valtrixo.ai import facts

AT = datetime(2026, 12, 23, 7, tzinfo=UTC)
NEEDS = [
    {"code": "history", "met": True, "have": None, "need": None},
    {"code": "days", "met": False, "have": 0.0, "need": 60.0},
    {"code": "trades", "met": False, "have": 3.0, "need": 30.0},
    {"code": "average", "met": None, "have": None, "need": None},
]


def trade(**over: Any) -> dict[str, Any]:
    return {
        "id": 40,
        "market": "spot",
        "symbol": "ETHUSDT",
        "side": "long",
        "state": "open",
        "signal_at": AT,
        "until": None,
        "price": 2800.0,
        "entry_price": 2810.0,
        "stop": 2529.0,
        "targets": [2950.5, 3147.2],
        "hits": ["tp1"],
        "potential": {"win": 0.51, "up_pct": [5.2, 17.1], "down_pct": [-10.0, -4.1]},
        "result_pct": 3.14,
    } | over


def mode(**over: Any) -> dict[str, Any]:
    return {
        "mode": "spot_hours",
        "active": True,
        "passed": True,
        "strong": True,
        "distance_pct": 10.4,
        "since": AT,
        "ready": False,
        "needs": NEEDS,
        "running": [trade()],
    } | over


def advice(**over: Any) -> dict[str, Any]:
    return {
        "market": "spot",
        "symbol": "SOLUSDT",
        "kind": "holding",
        "ref_id": 0,
        "decision": "HOLD",
        "since": AT,
        "price": "170.5",
        "reasons": ["Harga 170.5 di atas garis stop otomatis 150 (-12.0%)."],
        "risks": [],
        "details": {"line": 150.0, "quantity": "123.456"},
    } | over


# ----------------------------------------------------------------------------------------- the facts
def test_a_signal_is_told_with_its_levels_its_rules_and_that_it_is_a_trial() -> None:
    f = facts.signal(trade(), mode(), [mode()])
    text = f.text()
    assert f.subject == "signal:40" and "BUY ETH" in f.question
    for said in (
        "tertinggi 20 hari terakhir",
        "Stop loss 2,529, -10.0% dari entry (sudah digeser",
        "TP1 2,950.5, +5.0% dari entry, sudah tercapai",
        "TP2 3,147.2, +12.0% dari entry.",
        "30% ditutup di TP1",
        "51 dari 100 trade",
        "BTC 10% di atas rata-rata 200 harinya, sejak 23/12/2026",
        "uji coba (PAPER)",
        "baru 0 dari 60 hari pasar sehat",
    ):
        assert said in text
    short = facts.signal(
        trade(market="futures", side="short", state="waiting", entry_price=None, hits=[], potential=None),
        mode(mode="futures_hours_fade"),
        [mode()],
    )
    assert "SHORT ETH, Futures SHORT jangka pendek" in short.text() and "mantul" in short.text()
    fell = mode(mode="spot_fall")
    said = facts.signal(trade(targets=[], hits=[]), fell, [fell]).text()
    assert "Spot beli saat jatuh tajam" in said and "1.25 kali gerak hariannya" in said
    assert "dijual semua paling lama setelah 2 hari" in said and "TP1" not in said


def test_a_quiet_market_is_explained_with_what_it_waits_for() -> None:
    weak = mode(strong=False, distance_pct=-29.6, running=[])
    text = facts.today([weak, mode(mode="futures_hours_fade", active=False, passed=False)], []).text()
    assert "BTC 30% di bawah rata-rata 200 harinya" in text and "naik sekitar 42%" in text
    assert "tidak ada trade PAPER yang berjalan" in text
    assert "Belum lolos uji histori, jadi tidak memberi sinyal: Futures SHORT jangka pendek." in text
    assert "belum mulai menilai" in facts.today([], []).text()


def test_quantities_and_balances_stay_on_the_server() -> None:
    follows = advice(ref_id=40, details={"mode": "spot_weeks", "stop": 150.0, "quantity": "123.456"})
    for f in (facts.held(advice()), facts.held(follows), facts.today([mode()], [advice()])):
        assert "123" not in f.text()
    assert "garis stop umum" in facts.held(advice()).text()
    assert "ikut sinyal Spot jangka panjang" in facts.held(follows).text()


# ----------------------------------------------------------------------------------------- the check
FACTS = facts.signal(trade(), mode(), [mode()])


def answer(short: str, why: tuple[str, ...] = ("Trend-nya naik.",)) -> ex.Explanation:
    return ex.Explanation(short, list(why), [])


@pytest.mark.parametrize(
    "text",
    [
        "ETH tembus harga tertinggi 20 hari, jadi mesin masuk di 2,810.",
        "Stop-nya di 2.529 atau -10,0%.",  # Indonesian notation of the same numbers
        "TP1 sudah kena, 30% ditutup. Sisanya menunggu TP2 di 3,147.2.",
        "Dari 100 trade seperti ini 51 untung, jadi tidak ada yang pasti untung.",
        "Belum tentu harganya akan naik. Tidak dijamin.",
    ],
)
def test_what_is_in_the_facts_may_be_said(text: str) -> None:
    assert ex.problems(answer(text), FACTS) == []


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("Targetnya bisa sampai 3,500.", "3,500"),
        ("Peluang menangnya 85%.", "85"),
        ("Pakai leverage 5x supaya cepat.", "5x"),
        ("Nanti ada TP3 juga.", "TP3"),
        ("Stop-nya di 2,529.5.", "2,529.5"),
        ("Tenang, ini pasti untung.", "promise"),
        ("ETH akan naik minggu ini.", "prediction"),
        ("Sebaiknya kamu tambah posisi.", "advice"),
    ],
)
def test_what_is_not_in_the_facts_is_refused(text: str, why: str) -> None:
    found = ex.problems(answer("Sinyalnya PAPER.", (text,)), FACTS)
    assert len(found) == 1 and why in found[0]


def test_an_answer_has_to_be_complete_and_short() -> None:
    good = {"short": " Ya. ", "why": ["a", " "], "watch": []}
    assert ex.parse(json.dumps(good)) == ex.Explanation("Ya.", ["a"], [])
    for bad in ("not json", "[]", json.dumps(good | {"short": " "}), json.dumps(good | {"why": "a"})):
        with pytest.raises(ValueError):
            ex.parse(bad)
    with pytest.raises(ValueError, match="panjang"):
        ex.parse(json.dumps(good | {"short": "a" * 800}))


def test_other_facts_or_another_language_are_asked_again() -> None:
    a = ex.digest(FACTS, "id")
    assert a == ex.digest(facts.signal(trade(), mode(), [mode()]), "id")
    assert a != ex.digest(FACTS, "en")
    assert a != ex.digest(facts.signal(trade(hits=["tp1", "tp2"]), mode(), [mode()]), "id")
