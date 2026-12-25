"""What became of the opportunities, and whether a filter is too strict. Pure functions, no database.

Three questions, for the Peluang page (docs/EVALUATION.md):

- **How far did they come?** Found, refused or issued, entered, ended.
- **How did they end?** Per strategy, side, timeframe, kind of market and category, those that were refused
  apart from those that were issued. A figure is only given after ``MIN_SHOWN`` have ended.
- **Is a filter too strict?** Judged by the opportunities that it alone kept from becoming a signal: only they
  would have come through without it. It is worth a review when they

  - are at least ``MIN_TRADES`` that have ended, in ``MIN_WEEKS`` different weeks,
  - earned something after costs, with the lower 95% bound of their average above zero (a week counts as one
    observation, because coins move together),
  - and did not do worse than what the same way let through, once that can be told.

These conditions were written down on 21 December 2026, before there was a result. "Worth a review" changes
nothing by itself: a filter is loosened only after a test on history and the owner's yes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from valtrixo.decision.records import Stats, measure

VERSION = "1"  # of the conditions; a change gets a new one
MIN_SHOWN = 30
MIN_TRADES, MIN_WEEKS = 100, 12
ISSUED, REFUSED = "issued", "refused"

# (who refused, code): what it is called, and the kind of condition it is. Reasons that are not in here are no
# filter that could be loosened: a worker that was late, a coin that is busy, a mode that is switched off
EVIDENCE, MARKET, COST, LEVELS, RISK = (
    "bukti",
    "kondisi pasar",
    "likuiditas dan biaya",
    "stop dan target",
    "batas risiko",
)
FILTERS: dict[tuple[str, str], tuple[str, str]] = {
    ("strategy", "btc_against"): ("BTC 4H berlawanan arah", MARKET),
    ("engine", "record_losing"): ("Strateginya rugi di histori", EVIDENCE),
    ("engine", "record_unknown"): ("Rekam jejaknya belum cukup", EVIDENCE),
    ("engine", "score"): ("Skor di bawah minimal", EVIDENCE),
    ("engine", "forecast_against"): ("Forecast berlawanan arah", EVIDENCE),
    ("engine", "reward_risk"): ("Reward/risk di bawah minimal", LEVELS),
    ("engine", "stop_distance"): ("Stop terlalu dekat atau jauh", LEVELS),
    ("engine", "spread"): ("Spread terlalu lebar", COST),
    ("engine", "funding"): ("Funding melawan posisi", COST),
    ("engine", "liquidation"): ("Likuidasi terlalu dekat", COST),
    ("engine", "order_size"): ("Ukuran order tidak memenuhi syarat", COST),
    ("engine", "exposure"): ("Batas eksposur", RISK),
    ("engine", "positions_full"): ("Posisi sudah penuh", RISK),
    ("engine", "daily_loss"): ("Batas rugi harian", RISK),
    ("paper", "test_failed"): ("Mode belum lolos uji histori", EVIDENCE),
    ("paper", "market_filter"): ("BTC terhadap rata-rata 200 hari", MARKET),
    ("paper", "not_liquid"): ("Bukan koin paling ramai", COST),
    ("paper", "late_trend"): ("Trend sudah lama jalan", MARKET),
    ("paper", "held_back"): ("Menunggu trend baru setelah kena stop", MARKET),
    ("paper", "no_room"): ("Akun PAPER penuh", RISK),
    ("category", "not_proven"): ("Belum untung meyakinkan di pasar ini", EVIDENCE),
    ("category", "loses"): ("Rugi di salah satu kondisi pasar", EVIDENCE),
    ("category", "volatile"): ("Belum terbukti saat pasar bergejolak", MARKET),
    ("category", "spread"): ("Spread terlalu lebar", COST),
    ("category", "funding"): ("Funding melawan posisi", COST),
    ("category", "liquidation"): ("Likuidasi terlalu dekat", COST),
    ("category", "order_size"): ("Ukuran order tidak memenuhi syarat", COST),
    ("category", "stop_distance"): ("Stop terlalu dekat atau jauh", LEVELS),
    ("category", "direction_limit"): ("Batas risiko per arah", RISK),
    ("category", "daily_loss"): ("Batas rugi harian", RISK),
    ("category", "exposure"): ("Batas eksposur", RISK),
    ("category", "positions_full"): ("Posisi sudah penuh", RISK),
    ("category", "stop_missing"): ("Ada posisi tanpa stop di Jurnal", RISK),
    ("risk", "direction_limit"): ("Batas risiko per arah", RISK),
    ("risk", "daily_loss"): ("Batas rugi harian", RISK),
    ("risk", "exposure"): ("Batas eksposur", RISK),
    ("risk", "stop_missing"): ("Ada posisi tanpa stop di Jurnal", RISK),
}
OTHERS = {
    "recorded_only": "Detektor baru, cuma dicatat",
    "not_issued": "Lolos, tapi worker tidak memprosesnya",
    "not_measured": "Strategi 15 menit, tidak bisa diuji",
    "other_setup": "Setup lain di koin itu lebih kuat",
    "pair_busy": "Koinnya masih punya trade",
    "spare": "Versi lain dari modenya yang dipakai",
    "off": "Dimatikan",
    "late": "Baru ketahuan setelah lewat",
    "test_old": "Uji kondisi pasar terlalu lama",
    "not_tested": "Belum diuji di kondisi ini",
    "regime_unknown": "Kondisi pasar belum diketahui",
    "other_rule": "Syarat mode PAPER-nya tidak terpenuhi",
    "spread_unknown": "Spread tidak diketahui",
    "size_unknown": "Ukuran tidak bisa dihitung",
    "capital_missing": "Modal belum diisi",
    "over": "Sudah selesai sebelum dikabari",
    "error": "Gagal dihitung",
}
BY = {
    "strategy": "Strateginya sendiri",
    "engine": "Mesin lama v1.0",
    "paper": "Mode PAPER",
    "category": "Kategori sinyal",
    "risk": "Risk Engine",
    "user": "Strategi pantauanmu",
}
# whose signals came past a filter: those of its own way, but two stand before or behind the others
BEHIND = {"strategy": {"engine", "user", "paper", "category"}, "risk": {"engine", "user"}}


@dataclass(frozen=True, slots=True)
class Row:
    """One opportunity, as far as it is evaluated."""

    market: str
    side: str
    strategy: str
    timeframe: str
    trend: str | None
    volatility: str | None
    category: str | None  # None: it was found while the categories were switched off
    through: frozenset[str]  # the ways it became a signal: engine, user, paper or category; empty: refused
    reasons: Mapping[
        str, frozenset[str]
    ]  # per way that refused it the codes; a PAPER mode is a way of its own
    state: str
    signal_ms: int
    end_ms: int | None = None
    entered: bool = False
    exit_reason: str | None = None
    result: float | None = None
    result_r: float | None = None

    @property
    def issued(self) -> bool:
        return bool(self.through)

    @property
    def closed(self) -> bool:
        return self.state == "closed" and self.result_r is not None

    @property
    def decisive(self) -> set[tuple[str, str]]:
        """The filters without which it would have become a signal: a way refused it for this one reason."""
        alone = {(way.split(":")[0], *codes) for way, codes in self.reasons.items() if len(codes) == 1}
        return {(by, code) for by, code in alone if (by, code) in FILTERS}


def ways(refs: Sequence[Mapping[str, Any]], told: bool, trials: Container[str | None] = ()) -> frozenset[str]:
    """How an opportunity became a signal. The trials without the market filter are records, no signals, and a
    signal that the Risk Engine held back was never sent (``db.opportunity_repo.sent`` says the same)."""
    out = {"category"} if told else set()
    for r in refs:
        if r.get("kind") == "mode_trade" and r.get("mode") not in trials:
            out.add("paper")
        elif r.get("kind") == "signal" and "held" not in r:
            out.add("engine" if r.get("source") == "engine" else "user")
    return frozenset(out)


def refusals(
    reasons: Sequence[Mapping[str, Any]],
    refs: Sequence[Mapping[str, Any]] = (),
    category_reasons: Sequence[Mapping[str, Any]] = (),
) -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {}
    for r in reasons:
        way = f"paper:{r['mode']}" if r["by"] == "paper" and r.get("mode") else str(r["by"])
        out.setdefault(way, set()).add(str(r["code"]))
    for r in refs:
        if "held" in r:
            out[f"risk:{r.get('source')}"] = {str(code) for code in r["held"]}
    # the categories repeat the strategy's own BTC condition; it is counted once, as the strategy's
    if codes := {str(r["code"]) for r in category_reasons} - {"btc_against"}:
        out["category"] = codes
    return {k: frozenset(v) for k, v in out.items()}


# --------------------------------------------------------------------------------------------- the figures
def deepest_fall(rows: Sequence[Row]) -> float:
    """In R, when one after the other is taken with the same risk, in the order in which they ended."""
    done = sorted((r for r in rows if r.closed), key=lambda r: (r.end_ms or r.signal_ms, r.signal_ms))
    path = np.cumsum([0.0, *(r.result_r or 0.0 for r in done)])
    return float((np.maximum.accumulate(path) - path).max())


def stats_of(rows: Sequence[Row]) -> Stats:
    return measure([(r.signal_ms, r.result_r or 0.0) for r in rows if r.closed])


def result(rows: Sequence[Row]) -> dict[str, Any]:
    """How a group ended. Everything but the counts is None until enough have."""
    s = stats_of(rows)
    out: dict[str, Any] = {
        "found": len(rows),
        "closed": s.trades,
        "weeks": s.weeks,
        "enough": s.trades >= MIN_SHOWN,
    }
    if s.trades < MIN_SHOWN:
        empty = ("win_rate", "mean_r", "low_r", "high_r", "profit_factor", "average_pct", "fall_r")
        return out | dict.fromkeys(empty)
    assert s.mean_r is not None and s.low_r is not None
    done = [r for r in rows if r.closed]
    return out | {
        "win_rate": s.win_rate,
        "mean_r": s.mean_r,
        "low_r": s.low_r,
        "high_r": 2 * s.mean_r - s.low_r,
        "profit_factor": s.profit_factor,
        "average_pct": float(np.mean([r.result or 0.0 for r in done])) * 100,
        "fall_r": deepest_fall(rows),
    }


def funnel(rows: Sequence[Row]) -> dict[str, Any]:
    """How many came how far, those that were issued apart from those that were refused."""

    def part(x: Sequence[Row]) -> dict[str, Any]:
        ends = Counter(r.exit_reason or "" for r in x if r.state == "closed")
        return {
            "found": len(x),
            "entered": sum(r.entered for r in x),
            "missed": sum(r.state == "missed" for r in x),
            "running": sum(r.state in ("waiting", "open") for r in x),
            "closed": sum(r.state == "closed" for r in x),
            "ends": {
                "stop": ends["stop"],
                "breakeven": ends["breakeven"],
                "target": sum(n for k, n in ends.items() if k.startswith("tp")) + ends["trail"],
                "time": ends["time"],
                "trend": ends["trend"] + ends["market"],
                "gone": ends["gone"],
            },
        }

    return {
        ISSUED: part([r for r in rows if r.issued]),
        REFUSED: part([r for r in rows if not r.issued]),
        "by_way": dict(Counter(w for r in rows for w in r.through)),
    }


# --------------------------------------------------------------------------------------------- the filters
def judge(refused: Stats, passed: Stats) -> tuple[str, list[dict[str, Any]]]:
    """(verdict, conditions). ``refused`` are the ones that the filter alone kept back, ``passed`` what the
    same way let through. ``few``: nothing can be said yet. ``keep``: what it keeps back does not earn enough
    to be missed. ``review``: it does."""
    known = passed.trades >= MIN_SHOWN and passed.mean_r is not None
    enough = refused.trades >= MIN_TRADES and refused.weeks >= MIN_WEEKS
    mean, low = refused.mean_r, refused.low_r
    better = None if not enough or not known else (mean or 0.0) >= (passed.mean_r or 0.0)
    conditions: list[dict[str, Any]] = [
        {"code": "trades", "met": refused.trades >= MIN_TRADES, "have": refused.trades, "need": MIN_TRADES},
        {"code": "weeks", "met": refused.weeks >= MIN_WEEKS, "have": refused.weeks, "need": MIN_WEEKS},
        {"code": "earned", "met": low is not None and low > 0 if enough else None, "have": low, "need": 0.0},
        {"code": "not_worse", "met": better, "have": mean, "need": passed.mean_r if known else None},
    ]
    if enough:
        # what cannot be compared yet does not stand in the way: a review is a test on history, not a change
        return "review" if low is not None and low > 0 and better is not False else "keep", conditions
    for c in conditions[2:]:
        c["have"] = c["need"] = None
    return "few", conditions


def filters(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Every filter that refused something, the busiest first."""
    refused: dict[tuple[str, str], list[Row]] = {}
    alone: dict[tuple[str, str], list[Row]] = {}
    for r in rows:
        if r.issued:
            continue
        for key in {(way.split(":")[0], code) for way, codes in r.reasons.items() for code in codes}:
            if key in FILTERS:
                refused.setdefault(key, []).append(r)
        for key in r.decisive:
            alone.setdefault(key, []).append(r)
    out = []
    for key, all_ in refused.items():
        by, code = key
        name, kind = FILTERS[key]
        mine = alone.get(key, [])
        through = [r for r in rows if r.through & BEHIND.get(by, {by})]
        verdict, conditions = judge(stats_of(mine), stats_of(through))
        out.append(
            {
                "by": by,
                "by_name": BY[by],
                "code": code,
                "name": name,
                "kind": kind,
                "refused": len(all_),
                "alone": result(mine),
                "verdict": verdict,
                "conditions": conditions,
            }
        )
    order = {"review": 0, "keep": 1, "few": 2}
    return sorted(out, key=lambda f: (order[f["verdict"]], -f["refused"], f["by"], f["code"]))


def others(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Why the rest did not become a signal: nothing that could be loosened."""
    count = Counter(
        (way.split(":")[0], code)
        for r in rows
        if not r.issued
        for way, codes in r.reasons.items()
        for code in codes
        if (way.split(":")[0], code) not in FILTERS
    )
    return [
        {"by": by, "by_name": BY.get(by, by), "code": code, "name": OTHERS.get(code, code), "refused": n}
        for (by, code), n in count.most_common()
    ]


# ------------------------------------------------------------------------------------------ the breakdowns
DIMENSIONS: dict[str, Callable[[Row], str | None]] = {
    "strategy": lambda r: r.strategy,
    "side": lambda r: f"{r.market}:{r.side}",
    "trend": lambda r: r.trend,
    "volatility": lambda r: r.volatility,
    "timeframe": lambda r: r.timeframe,
    "category": lambda r: r.category,
}


def groups(rows: Sequence[Row]) -> dict[str, list[dict[str, Any]]]:
    """Per dimension and value what was issued and what was refused, never added up."""
    out: dict[str, list[dict[str, Any]]] = {}
    for name, of in DIMENSIONS.items():
        parts: dict[str, list[Row]] = {}
        for r in rows:
            if (value := of(r)) is not None:
                parts.setdefault(value, []).append(r)
        out[name] = [
            {
                "value": value,
                ISSUED: result([r for r in x if r.issued]),
                REFUSED: result([r for r in x if not r.issued]),
            }
            for value, x in sorted(parts.items(), key=lambda p: (-len(p[1]), p[0]))
        ]
    return out


def verdict(refused: Mapping[str, Any], found: Sequence[Mapping[str, Any]]) -> str:
    """The answer to "is it too strict?" in one word. ``early``: too few have ended. ``review``: a filter is
    worth one. ``fine``: what was refused lost on average. ``watch``: it earned, but no filter can be blamed
    for it yet."""
    if not refused["enough"]:
        return "early"
    if any(f["verdict"] == "review" for f in found):
        return "review"
    return "fine" if refused["mean_r"] <= 0 else "watch"


def evaluate(rows: Sequence[Row]) -> dict[str, Any]:
    issued = result([r for r in rows if r.issued])
    refused = result([r for r in rows if not r.issued])
    found = filters(rows)
    return {
        "version": VERSION,
        "needs": {"shown": MIN_SHOWN, "trades": MIN_TRADES, "weeks": MIN_WEEKS},
        "verdict": verdict(refused, found),
        ISSUED: issued,
        REFUSED: refused,
        "funnel": funnel(rows),
        "filters": found,
        "others": others(rows),
        "groups": groups(rows),
    }
