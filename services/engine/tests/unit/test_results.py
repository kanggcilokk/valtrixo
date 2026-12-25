"""Whether a filter is too strict, and the figures of the Peluang page."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from valtrixo.core.timeframes import DAY_MS, HOUR_MS
from valtrixo.decision import modes as mo
from valtrixo.opportunity import gates
from valtrixo.opportunity import results as rs

ENGINE = Path(__file__).resolve().parents[2]
WEEK = 7 * DAY_MS


def row(r: float | None = -1.0, week: int = 0, **kw: Any) -> rs.Row:
    at = 2_900 * WEEK + week * WEEK + DAY_MS
    base: dict[str, Any] = {
        "market": "futures",
        "side": "short",
        "strategy": "trend_1d_short",
        "timeframe": "1d",
        "trend": "bearish",
        "volatility": "high",
        "category": None,
        "through": frozenset(),
        "reasons": {"engine": frozenset({"score"})},
        "state": "closed" if r is not None else "open",
        "signal_ms": at,
        "end_ms": at + HOUR_MS if r is not None else None,
        "entered": True,
        "exit_reason": "stop",
        "result": None if r is None else r * 0.05,
        "result_r": r,
    }
    return rs.Row(**(base | kw))


def many(n: int, r: float, weeks: int = 14, **kw: Any) -> list[rs.Row]:
    """``n`` results around ``r``, spread over the weeks."""
    return [row(r + (0.5 if i % 2 else -0.5), i % weeks, **kw) for i in range(n)]


def passed(n: int, r: float, way: str = "engine") -> list[rs.Row]:
    return many(n, r, through=frozenset({way}), reasons={})


def the(rows: list[rs.Row], code: str = "score") -> dict[str, Any]:
    return next(f for f in rs.filters(rows) if f["code"] == code)


# --------------------------------------------------------------------------------------- is it too strict?
@pytest.mark.parametrize(
    ("refused", "through", "verdict", "met"),
    [
        (many(99, 0.4), [], "few", [False, True, None, None]),
        (many(300, 0.4, weeks=11), [], "few", [True, False, None, None]),
        (many(120, -0.3), [], "keep", [True, True, False, None]),
        (many(120, 0.01), [], "keep", [True, True, False, None]),  # a little above zero is not above zero
        (many(120, 0.4), [], "review", [True, True, True, None]),  # nothing to compare with yet
        (many(120, 0.4), passed(29, 2.0), "review", [True, True, True, None]),
        (many(120, 0.4), passed(40, 0.2), "review", [True, True, True, True]),
        (many(120, 0.4), passed(40, 1.0), "keep", [True, True, True, False]),  # worse than what came through
        (many(120, 0.4), passed(40, 1.0, "paper"), "review", [True, True, True, None]),  # by another way
    ],
)
def test_a_filter_is_worth_a_review_only_when_all_holds(
    refused: list[rs.Row], through: list[rs.Row], verdict: str, met: list[bool | None]
) -> None:
    f = the([*refused, *through])
    assert f["verdict"] == verdict
    assert [c["met"] for c in f["conditions"]] == met
    if verdict == "few":  # no figure to be tempted by
        assert f["conditions"][2]["have"] is None and f["conditions"][3]["have"] is None


def test_only_what_the_filter_alone_kept_back_speaks_against_it() -> None:
    both = many(200, 1.0, reasons={"engine": frozenset({"score", "record_losing"})})
    alone = many(120, -0.5)
    f = the([*both, *alone])
    assert (f["refused"], f["alone"]["found"], f["verdict"]) == (320, 120, "keep")
    # a way of its own counts by itself: PAPER would have taken it if the market had been healthy
    r = row(
        reasons={
            "engine": frozenset({"score", "reward_risk"}),
            "paper:spot_orders": frozenset({"market_filter"}),
        }
    )
    assert r.decisive == {("paper", "market_filter")}
    # a reason that is no filter stands in the way of blaming the filter next to it
    assert row(reasons={"paper:x": frozenset({"market_filter", "pair_busy"})}).decisive == set()
    assert row(reasons={"engine": frozenset({"not_issued"})}).decisive == set()


def test_a_filter_is_compared_with_what_came_past_it() -> None:
    btc = many(120, 0.4, reasons={"strategy": frozenset({"btc_against"})})
    held = many(120, 0.4, reasons={"risk:engine": frozenset({"exposure"})})
    for by, rows, way, known in (
        ("strategy", btc, "paper", True),  # it stands before every way
        ("risk", held, "engine", True),  # it stands behind the two that make live signals
        ("risk", held, "paper", False),
    ):
        (f,) = rs.filters([*rows, *passed(40, 1.0, way)])
        assert (f["by"], f["conditions"][3]["met"]) == (by, False if known else None)


def test_what_was_issued_is_not_held_against_a_filter() -> None:
    taken = many(150, 1.0, through=frozenset({"paper"}))  # the old engine refused it, PAPER took it
    assert rs.filters(taken) == []


def test_reasons_that_are_no_filter_are_counted_apart() -> None:
    rows = [row(reasons={"engine": frozenset({"not_issued"}), "paper:a": frozenset({"spare"})}), row()]
    assert [(x["by"], x["code"], x["refused"]) for x in rs.others(rows)] == [
        ("engine", "not_issued", 1),
        ("paper", "spare", 1),
    ]
    assert [f["code"] for f in rs.filters(rows)] == ["score"]


def test_every_reason_the_tracker_and_the_categories_give_has_a_name() -> None:
    def said(name: str, *patterns: str) -> set[str]:
        source = (ENGINE / "valtrixo" / name).read_text()
        return {code for p in patterns for code in re.findall(p, source)}

    limits = said("risk/limits.py", r'Reason\(\s*"([a-z_]+)"', r'^ +"([a-z_]+)",$')
    categories = said("categories/service.py", r'_why\(\s*"([a-z_]+)"')
    categories |= said("categories/rules.py", r'"rejected", "([a-z_]+)"', r'REJECTED, "([a-z_]+)"')
    given = {
        "engine": {code for _start, code in gates.ENGINE_CODES}
        | said("opportunity/gates.py", r'reason\(\s*"engine", "([a-z_]+)"'),
        "user": said("opportunity/gates.py", r'reason\(\s*"user", "([a-z_]+)"'),
        "paper": said("opportunity/gates.py", r'\bno\(\s*"([a-z_]+)"'),
        "risk": limits,
        "category": (categories | limits) - {"btc_against"},  # which the evaluation counts as the strategy's
    }
    assert {len(x) > 1 for x in given.values()} == {True}
    for by, codes in given.items():
        nameless = {c for c in codes if (by, c) not in rs.FILTERS and c not in rs.OTHERS}
        assert nameless == set(), by
        assert not {c for c in codes if (by, c) in rs.FILTERS and c in rs.OTHERS}, by


# ----------------------------------------------------------------------------------------------- the figures
def test_figures_come_only_after_thirty() -> None:
    few, enough = rs.result(many(29, -0.5)), rs.result([*many(30, -0.5), row(None)])
    assert few["closed"] == 29 and few["enough"] is False
    assert all(
        few[k] is None
        for k in ("win_rate", "mean_r", "low_r", "high_r", "profit_factor", "average_pct", "fall_r")
    )
    assert (enough["found"], enough["closed"], enough["enough"]) == (31, 30, True)
    assert enough["mean_r"] == pytest.approx(-0.5) and enough["low_r"] <= -0.5 <= enough["high_r"]
    assert enough["average_pct"] == pytest.approx(-2.5) and enough["profit_factor"] == 0.0


def test_the_deepest_fall_is_in_the_order_of_the_ends() -> None:
    at = 2_900 * WEEK
    rows = [row(x, end_ms=at + i * HOUR_MS) for i, x in enumerate((1.0, -1.0, -1.0, 3.0, -1.5))]
    assert rs.deepest_fall(rows) == pytest.approx(2.0)
    assert rs.deepest_fall(list(reversed(rows))) == pytest.approx(2.0)
    assert rs.deepest_fall([row(None)]) == 0.0


def test_the_funnel_keeps_refused_and_issued_apart() -> None:
    rows = [
        row(1.0, through=frozenset({"paper"}), exit_reason="trail"),
        row(None, through=frozenset({"category"}), state="waiting", entered=False),
        row(-1.0),
        row(0.5, exit_reason="tp2"),
        row(None, state="missed", entered=False, exit_reason="zone"),
    ]
    f = rs.funnel(rows)
    assert (f["issued"]["found"], f["refused"]["found"]) == (2, 3)
    assert f["issued"]["running"] == 1 and f["issued"]["ends"]["target"] == 1
    assert f["refused"]["missed"] == 1 and f["refused"]["ends"] == {
        "stop": 1, "breakeven": 0, "target": 1, "time": 0, "trend": 0, "gone": 0
    }  # fmt: skip
    assert f["by_way"] == {"paper": 1, "category": 1}


def test_groups_never_add_up_what_was_refused_and_issued() -> None:
    rows = [*many(40, -0.5), *passed(35, 0.5), row(trend=None, volatility=None, side="long")]
    g = rs.groups(rows)
    assert set(g) == {"strategy", "side", "trend", "volatility", "timeframe", "category"}
    (short, long) = g["side"]
    assert (short["value"], long["value"]) == ("futures:short", "futures:long")
    assert short["issued"]["mean_r"] == pytest.approx(0.5, abs=0.05)
    assert short["refused"]["mean_r"] == pytest.approx(-0.5, abs=0.05)
    assert [x["value"] for x in g["trend"]] == ["bearish"] and g["category"] == []


@pytest.mark.parametrize(
    ("rows", "word"),
    [
        ([], "early"),
        (many(29, -0.5), "early"),
        (many(40, -0.5), "fine"),
        (many(40, 0.5), "watch"),
        (many(120, 0.5), "review"),
    ],
)
def test_the_answer_in_one_word(rows: list[rs.Row], word: str) -> None:
    got = rs.evaluate(rows)
    assert got["verdict"] == word and got["needs"] == {"shown": 30, "trades": 100, "weeks": 12}


def test_what_counts_as_issued() -> None:
    trade = {"kind": "mode_trade", "id": 1, "mode": "spot_orders"}
    trial = {"kind": "mode_trade", "id": 2, "mode": mo.TRIALS[0]}
    old = {"kind": "signal", "id": 3, "source": "engine"}
    own = {"kind": "signal", "id": 4, "source": "strategy"}
    assert rs.ways([trade, old, own], True, mo.TRIALS) == {"paper", "engine", "user", "category"}
    assert rs.ways([trial], False, mo.TRIALS) == frozenset()  # a record of what the filter holds back
    held = old | {"held": ["direction_limit"]}  # the Risk Engine did not let it out
    assert rs.ways([held], False, mo.TRIALS) == frozenset()
    assert rs.refusals([], [held]) == {"risk:engine": {"direction_limit"}}
    assert row(reasons=rs.refusals([], [held])).decisive == {("risk", "direction_limit")}
    got = rs.refusals(
        [
            {"by": "engine", "code": "score", "text": ""},
            {"by": "engine", "code": "spread", "text": ""},
            {"by": "paper", "code": "market_filter", "text": "", "mode": "spot_orders"},
            {"by": "strategy", "code": "btc_against", "text": ""},
        ],
        [],
        [{"code": "not_proven", "text": ""}],
    )
    again = [{"code": "btc_against", "text": ""}]  # the categories pass the strategy's own condition on
    assert rs.refusals([{"by": "strategy", "code": "btc_against"}], [], again) == {
        "strategy": {"btc_against"}
    }
    assert got == {
        "engine": {"score", "spread"},
        "paper:spot_orders": {"market_filter"},
        "strategy": {"btc_against"},
        "category": {"not_proven"},
    }


def test_the_page_changes_nothing() -> None:
    """It reports. No filter, limit or setting is written by it, and nothing that decides reads it."""
    source = (ENGINE / "valtrixo/opportunity/results.py").read_text()
    assert not re.search(r"sqlalchemy|session|Settings|settings", source)
    readers = {
        p.relative_to(ENGINE / "valtrixo").as_posix()
        for p in (ENGINE / "valtrixo").rglob("*.py")
        if re.search(r"opportunity import results|opportunity\.results", p.read_text())
    }
    assert readers == {"api/routes_opportunities.py"}
