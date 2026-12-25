"""The category rules, the watchlist rule and the wording of the messages."""

from __future__ import annotations

import ast
import itertools
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from tests.synthetic import trending_15m
from valtrixo.alerts import layout
from valtrixo.categories import messages as say
from valtrixo.categories import rules as cr
from valtrixo.categories.service import reject_text
from valtrixo.categories.watch import NEAR_ATR, near
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import modes as mo
from valtrixo.decision import rules as dr
from valtrixo.decision.paper_service import PAPER_MODES
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import any_strategy, context_features

ENGINE = Path(__file__).resolve().parents[2]


def cell(kind: str, regime: str, verdict: str, mean: float | None = 0.2, low: float = 0.05) -> Any:
    met = {k: verdict == "passed" or (verdict == "candidate" and k in cr.CHECKS[:4]) for k in cr.CHECKS}
    return SimpleNamespace(
        kind=kind,
        regime=regime,
        verdict=verdict,
        trades=100,
        mean_r=mean,
        low_r=low,
        win_rate=0.45,
        checks=met,
    )


def cells(trend: Any, volatility: Any) -> cr.Cells:
    return {(c.kind, c.regime): c for c in (trend, volatility)}


# ------------------------------------------------------------------------------------------------ evidence
@pytest.mark.parametrize(
    ("trend", "volatility", "regime", "category", "why"),
    [
        # one cell earned and the other did not lose
        ("candidate", ("failed", 0.02), "normal", "opportunity", ""),
        (("failed", 0.02), "candidate", "low", "opportunity", ""),
        ("candidate", ("few", 0.4), "normal", "opportunity", ""),
        ("passed", "candidate", "normal", "opportunity", ""),
        # the other one lost, or never traded
        ("candidate", ("failed", -0.01), "normal", "rejected", "loses"),
        ("candidate", ("failed", 0.0), "normal", "rejected", "loses"),
        ("candidate", ("few", None), "normal", "rejected", "loses"),
        # nothing earned, however good the averages look
        (("failed", 0.5), ("failed", 0.5), "normal", "rejected", "not_proven"),
        (("few", 0.9), ("few", 0.9), "normal", "rejected", "not_proven"),
        # in a volatile market the strategy has to have earned in volatile markets
        ("candidate", ("failed", 0.3), "high", "rejected", "volatile"),
        ("passed", ("few", 0.3), "high", "rejected", "volatile"),
        (("failed", 0.1), "candidate", "high", "opportunity", ""),
        # only both cells with every condition met are enough for more
        ("passed", "passed", "normal", "high", ""),
        ("passed", "passed", "high", "high", ""),
    ],
)
def test_the_category_follows_from_two_kinds_of_market(
    trend: Any, volatility: Any, regime: str, category: str, why: str
) -> None:
    def made(kind: str, name: str, x: Any) -> Any:
        return cell(kind, name, *x) if isinstance(x, tuple) else cell(kind, name, x)

    a, b = made("trend", "bearish", trend), made("volatility", regime, volatility)
    p = cr.prove("trend_1d_short", cells(a, b), "bearish", regime)
    assert (p.category, p.why) == (category, why)
    assert (p.lead is None) == (not any(x.verdict in cr.EARNED for x in (a, b)))
    if category == "rejected":
        text = reject_text(p)
        assert text.endswith(".") and "{" not in text and "None" not in text


def test_what_was_not_tested_is_rejected() -> None:
    known = cells(cell("trend", "bullish", "passed"), cell("volatility", "low", "passed"))
    assert cr.prove("x", known, "bullish", "low").category == "high"
    for trend, volatility in (("bearish", "low"), ("bullish", "high"), (None, "low"), ("bullish", None)):
        p = cr.prove("x", known, trend, volatility)
        assert (p.category, p.why, p.cells) == ("rejected", "not_tested", ())
    assert cr.prove("x", {}, "bullish", "low").why == "not_tested"


def test_the_best_evidence_counts_and_says_what_it_lacks() -> None:
    a = cr.prove(
        "a",
        cells(cell("trend", "bullish", "candidate", low=0.01), cell("volatility", "low", "failed")),
        "bullish",
        "low",
    )
    b = cr.prove(
        "b",
        cells(cell("trend", "bullish", "candidate", low=0.09), cell("volatility", "low", "few")),
        "bullish",
        "low",
    )
    c = cr.prove(
        "c",
        cells(cell("trend", "bullish", "passed", low=0.0), cell("volatility", "low", "passed")),
        "bullish",
        "low",
    )
    d = cr.prove("d", {}, "bullish", "low")
    assert cr.best([a, d, b]) == b and cr.best([a, b, c]) == c and cr.best([]) is None
    assert c.missed == () and "older_years" in a.missed and "not_luck" in a.missed


def test_a_mode_speaks_only_for_setups_that_meet_its_rule() -> None:
    def no(mode: str, *codes: str) -> list[dict[str, Any]]:
        return [{"by": "paper", "code": c, "text": "", "mode": mode} for c in codes]

    took = [
        {"kind": "mode_trade", "id": 1, "mode": "spot_orders"},
        {"kind": "signal", "id": 2, "source": "engine"},
    ]
    assert cr.modes_met(took, []) == ["spot_orders"]
    assert (
        cr.modes_met([{"kind": "mode_trade", "id": 1, "mode": mo.TRIALS[0]}], []) == []
    )  # without the filter
    # its account is full or it has not passed its own test: that says nothing about the setup
    assert cr.modes_met([], no("futures_hours_fade", "test_failed", "no_room")) == ["futures_hours_fade"]
    for code in sorted(cr.NOT_ITS_RULE):
        assert cr.modes_met([], no("futures_hours_fade", "test_failed", code)) == []
    assert (
        cr.modes_met(
            [], [{"by": "engine", "code": "score", "text": ""}, {"by": "paper", "code": "off", "text": ""}]
        )
        == []
    )
    assert cr.keys_of("futures", "fade_hourly_short", ["futures_hours_fade"]) == ["mode:futures_hours_fade"]
    assert cr.keys_of("futures", "trend_1d_short", []) == ["trend_1d_short"]
    assert cr.keys_of("spot", "trend_1d_short", []) == []  # there is no short on Spot
    assert cr.keys_of("spot", "pullback", []) == []  # decided on 15m candles: it cannot be measured


# --------------------------------------------------------------------------------------------- the watchlist
def frames(b: Bars) -> dict[Timeframe, Bars]:
    return {
        tf: b if tf is Timeframe.M15 else aggregate(b, tf)
        for tf in (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
    }


def shaped(path: list[float], seed: int = 3) -> Bars:
    """15m candles that go through these daily closes in a straight line, from a midnight."""
    n = 96
    x = np.concatenate([np.linspace(a, b, n, endpoint=False) for a, b in itertools.pairwise(path)])
    at = 20_000 * DAY_MS + np.arange(len(x), dtype=np.int64) * 15 * 60_000
    after = np.append(x[1:], path[-1])
    wide = 0.002 * x
    return Bars(
        Timeframe.M15,
        at,
        x,
        np.maximum(x, after) + wide,
        np.minimum(x, after) - wide,
        after,
        np.full(len(x), 1000.0),
    )


def test_a_setup_that_lacks_only_the_price_is_near() -> None:
    falling = [200.0 * 0.99**i for i in range(80)]
    low = min(falling[-20:])
    path = [
        *falling,
        *[low * f for f in (1.01, 1.02, 1.03, 1.02, 1.015)],
    ]  # it turned a little: no new low yet
    got = near("trend_1d_short", frames(shaped(path)), None)
    assert got is not None and got.condition == "breakdown"
    assert got.level < got.price and got.distance_atr <= NEAR_ATR
    assert got.level == pytest.approx(low * 0.998, rel=2e-3)  # the lowest low of the last twenty days
    # a day that goes through it completes the setup: it is not on the list any more
    broken = frames(shaped([*path, low * 0.97]))
    assert near("trend_1d_short", broken, None) is None
    # and far above it there is nothing to watch
    assert near("trend_1d_short", frames(shaped([*path, low * 1.4])), None) is None


def test_a_coin_that_fell_is_watched_for_its_bounce() -> None:
    path = (
        [100.0] * 50 + [100 - 2.2 * i for i in range(1, 16)] + [67.0] * 6 + [69.0]
    )  # -31%, and a start of a bounce
    got = near("fade_1d_short", frames(shaped(path)), None)
    assert got is not None and got.condition == "bounces" and got.level > got.price
    d1 = frames(shaped(path))[Timeframe.D1]
    assert got.level == pytest.approx(float(d1.close[-7]) * 1.05)
    hourly = near("fade_hourly_short", frames(shaped(path)), None)
    assert hourly is not None and hourly.level == pytest.approx(got.level)
    # a coin that has not fallen that much would no longer meet the other condition at that price
    mild = [100.0] * 50 + [100 - 1.75 * i for i in range(1, 16)] + [73.75] * 7
    assert near("fade_1d_short", frames(shaped(mild)), None) is None


def test_the_list_never_holds_a_complete_setup_and_its_level_is_the_trigger() -> None:
    """On random candles: what is near is not complete, and a close past the level completes it."""
    b, seen = (
        trending_15m(110 * 96, start=20_000 * DAY_MS, seed=5, drift=0.0, wave=0.08, noise=0.006, period=1200),
        0,
    )
    for key in ("trend_4h", "trend_4h_short"):
        for n in range(70 * 96, len(b.close), 16):
            part = Bars(
                b.timeframe, *(x[:n] for x in (b.open_time, b.open, b.high, b.low, b.close, b.volume))
            )
            f = frames(part)
            got = near(key, f, None)
            if got is None:
                continue
            seen += 1
            assert not bool(any_strategy(key).evaluate(f, None).entry[-1])
            tf = Timeframe.H4
            past = got.level * (1.001 if got.level > got.price else 0.999)
            h4 = f[tf]
            last = [
                h4.open_time[-1] + tf.milliseconds,
                h4.close[-1],
                max(h4.close[-1], past),
                min(h4.close[-1], past),
                past,
                1000.0,
            ]
            f[tf] = Bars(
                tf,
                *(
                    np.append(x, y)
                    for x, y in zip(
                        (h4.open_time, h4.open, h4.high, h4.low, h4.close, h4.volume), last, strict=True
                    )
                ),
            )
            s = any_strategy(key)
            features = context_features(f, None, tf)
            s.extra_features(f[tf], features)
            assert bool(s.rules(features)["breakout" if s.spec.sign > 0 else "breakdown"][-1])
    assert seen > 5


# ------------------------------------------------------------------------------------------------ the words
AT = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)


def card(**over: Any) -> say.Card:
    evidence = {
        "key": "pullback_1h_short",
        "why": "",
        "cells": [
            {
                "regime": "bearish",
                "verdict": "failed",
                "trades": 1684,
                "win_rate": 0.41,
                "mean_r": 0.02,
                "low_r": -0.05,
                "missed": ["better_than_random", "not_luck"],
            },
            {
                "regime": "low",
                "verdict": "candidate",
                "trades": 611,
                "win_rate": 0.45,
                "mean_r": 0.21,
                "low_r": 0.02,
                "missed": ["older_years", "not_luck"],
            },
        ],
        "missing": ["older_years", "not_luck"],
    }
    base = say.Card(
        category="opportunity",
        symbol="SOLUSDT",
        market="futures",
        side="short",
        strategy_name="Trend pullback short (1H)",
        rules=("1D close di bawah EMA50", "Jarak ≤ 0,3% & turun"),
        trend="bearish",
        volatility="low",
        price=100.0,
        zone=(99.5, 101.0),
        stop=104.0,
        targets=[96.0, 92.0],
        plan=dr.plan_for("pullback_1h_short"),
        until=AT + timedelta(hours=4),
        close_by=AT + timedelta(hours=48),
        evidence=evidence,
        sizing={"quantity": "1.25", "notional": "125", "margin": "41.67", "leverage": 3, "risk_amount": "5"},
        capital=Decimal(500),
        risk=["Total risiko SHORT jadi 1% modal, batasnya 3%."],
    )
    return replace(base, **over)


def valid(text: str) -> str:
    """Telegram accepts it: every tag is closed, and the boxes fit a phone."""
    opened: list[str] = []
    for m in re.finditer(r"<(/?)([a-z-]+)[^>]*>", text):
        if m.group(1):
            assert opened.pop() == m.group(2)
        else:
            opened.append(m.group(2))
    assert not opened and len(text) <= layout.LIMIT
    for box in re.findall(r"<pre>(.*?)</pre>", text, re.DOTALL):
        assert all(len(layout.plain(x)) <= layout.WIDTH + 4 for x in box.splitlines()), box
    return layout.plain(text)


def test_an_opportunity_is_enough_to_decide_on_and_says_it_is_not_proven() -> None:
    text = valid(say.new_text(card()))
    first = text.splitlines()[0]
    assert "OPPORTUNITY: SHORT SOL" in first and "belum terbukti" in first
    for part in (
        "Pasar turun dan tenang",
        "99.5",
        "104",
        "+4.0%",
        "28 Des 15:00 WIB",  # the entry ends four hours after the signal
        "Leverage 3x isolated, margin 41.67 USDT (8.3% modal)",
        "ruginya 5.00 USDT (1.0% modal)",
        "Pasar tenang: 611 trade, 45 dari 100 untung, rata-rata +0.21R",
        "rata-rata +0.21R. Belum lolos: untung juga di 2020 sampai 2023; bukan kebetulan",
        "Pasar turun: 1,684 trade, 41 dari 100 untung, rata-rata +0.02R. Belum meyakinkan.",
        "Total risiko SHORT jadi 1% modal",
        "30 Des 11:00 WIB",
        "1D close di bawah EMA50",
        "Jangan pakai uang asli",
    ):
        assert part in text, part
    spot = valid(
        say.new_text(
            card(market="spot", side="long", sizing={"quantity": "2", "notional": "60", "risk_amount": "5"})
        )
    )
    assert "OPPORTUNITY: BUY SOL" in spot and "Leverage" not in spot and "(12.0% modal)" in spot
    assert text.index("Pasar tenang:") < text.index("Pasar turun:")  # what speaks for it comes first


def test_high_conviction_never_promises_a_profit() -> None:
    cells_ = [c | {"verdict": "passed", "missed": []} for c in card().evidence["cells"]]
    proven = {"key": "x", "why": "", "cells": cells_, "missing": []}
    text = valid(say.new_text(card(category="high", evidence=proven, from_paper=True)))
    assert "HIGH CONVICTION: SHORT SOL" in text and "belum terbukti" not in text and "Belum lolos" not in text
    assert "bukan jaminan untung" in text and "Ini sinyal PAPER yang tadi" in text
    almost = valid(say.new_text(card(evidence=proven | {"missing": ["paper"]})))
    assert "syarat PAPER buat uang asli belum" in almost and "Jangan pakai uang asli" in almost
    ends = {"plan": None, "until": None, "close_by": None, "targets": [], "rules": ()}
    daily = valid(say.new_text(card(category="high", evidence=proven, from_paper=True, **ends)))
    assert "Harga" in daily and "Masuk paling lambat" not in daily and "TP1" not in daily


def test_many_at_once_are_one_message_that_adds_up_the_risk() -> None:
    names = ("SOLUSDT", "LINKUSDT", "AVAXUSDT", "DOGEUSDT")
    text = valid(say.group_text([card(symbol=s) for s in names]))
    assert "OPPORTUNITY: 4 SHORT sekaligus" in text and "20.00 USDT (4.0% modal)" in text
    assert all(s.removesuffix("USDT") in text for s in names) and "Jangan pakai uang asli" in text


def test_what_happens_next_is_told_in_plain_words() -> None:
    plan = dr.plan_for("trend_1d_short")
    where = ("opportunity", "SOLUSDT", "futures")
    assert "entry kena" in valid(say.entry_text(*where, "short", "Short", 100.0, 108.0))
    assert "stop sisanya dipindah ke harga entry" in valid(
        say.target_text(*where, "Short", plan, "tp1", 92.0)
    )
    last = f"tp{len(plan.take_profits)}"
    assert "trailing stop" in valid(say.target_text(*where, "Short", plan, last, 84.0))
    ended: dict[str, Any] = {"price": 95.0, "hits": ["tp1"], "result_r": 0.8}
    won = valid(say.closed_text(*where, "Short", reason="trail", result=0.05, **ended))
    assert "TUTUP SOL, hasil +5.0%" in won and "TP1 tercapai" in won and "+0.80R" in won and "✅" in won
    lost = valid(
        say.closed_text(*where, "Short", reason="stop", result=-0.08, price=108.0, hits=[], result_r=-1.0)
    )
    assert "❌" in lost and "kena stop loss" in lost and "Sebelumnya" not in lost
    assert "hasil 0%" in valid(say.closed_text(*where, "Short", reason="breakeven", result=0.0002, **ended))
    assert "semua target tercapai" in valid(
        say.closed_text(*where, "Short", reason="tp2", result=0.1, **ended)
    )
    for reason in ("zone", "invalid", "no_data", "something"):
        assert "batal" in valid(say.missed_text(*where, "short", "Short", reason))
    waits = valid(say.changed_text(*where, "short", "Short", why="Pasar naik.", entered=False, to="rejected"))
    runs = valid(say.changed_text(*where, "short", "Short", why="Pasar naik.", entered=True, to="rejected"))
    assert "Jangan masuk lagi" in waits and "tetap berlaku" in runs


def test_the_watchlist_is_one_line_per_coin() -> None:
    lines = [
        say.Line(f"C{i}USDT", "futures", "short", "4h", 98.2 + i, False, 1.0 + i / 10) for i in range(20)
    ]
    text = valid(say.watch_text(lines, AT))
    assert (
        "WATCHLIST: 20 koin" in text
        and "SHORT C0" in text
        and "SHORT C15" not in text
        and "Dan 5 lagi" in text
    )
    assert "Belum ada entry" in text


# ----------------------------------------------------------------------------------- what it may never touch
def test_nothing_that_decides_reads_the_categories() -> None:
    package = ENGINE / "valtrixo"
    tables = "OpportunityCategory|WatchlistItem|CategoryState"
    reads = rf"(from|import) valtrixo\.categories|category_repo|{tables}"
    found = {
        p.relative_to(package).as_posix() for p in package.rglob("*.py") if re.search(reads, p.read_text())
    }
    assert {f for f in found if not f.startswith("categories/")} == {
        "api/routes_opportunities.py",
        "db/category_repo.py",
        "db/models.py",
        "db/opportunity_repo.py",  # for the evaluation on the Peluang page, which decides nothing
        "decision/weekly.py",  # a line of counts in the Monday recap
        "opportunity/worker.py",  # which runs the step after each cycle
    }


def test_the_step_writes_its_own_tables_and_the_message_queue_only() -> None:
    allowed = {"queue_message", "newest_permits"}
    for p in (ENGINE / "valtrixo" / "categories").glob("*.py"):
        source = p.read_text()
        assert set(re.findall(r"drepo\.(\w+)", source)) <= allowed, p.name
        assert not re.search(
            r"TelegramClient|Messenger|/order|api[_-]?key|signature", source, re.IGNORECASE
        ), p.name
        made = {
            n.func.id
            for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        assert not made & {"Signal", "ModeTrade", "TradingJournal", "PortfolioTransaction", "Opportunity"}, (
            p.name
        )
    writes = (ENGINE / "valtrixo/db/category_repo.py").read_text()
    assert set(re.findall(r"pg_insert\((\w+)\)", writes)) == {"CategoryState", "WatchlistItem"}
    assert not re.search(r"\bupdate\(|\bdelete\(|INSERT INTO|DELETE FROM|UPDATE ", writes)


def test_an_update_never_switches_it_on() -> None:
    vps = ENGINE.parents[1] / "deploy" / "vps"
    for name in ("install.sh", "update.sh", "migrate.sh"):
        assert "CATEGORIES_ENABLED=true" not in (vps / name).read_text()
    assert "CATEGORIES_ENABLED=false" in (ENGINE.parents[1] / ".env.example").read_text()
    assert Settings.model_fields["categories_enabled"].default is False


def test_the_evidence_of_every_paper_mode_can_be_found() -> None:
    by_key = {m.key: m for m in mo.MODES}
    for k in PAPER_MODES:
        got = cr.keys_of(by_key[k].market, "x", [k])
        assert got == [f"mode:{k}"]
