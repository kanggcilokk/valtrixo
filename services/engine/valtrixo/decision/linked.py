"""What to do with something the owner bought because of a signal. Pure functions.

The general advice for held coins (``holdings.py``) knows nothing of signals: its line is wider and it never
ends, so for a trade of a week it would say HOLD long after the signal's own rules had sold. A position that
names its signal is therefore followed with the exits of the history test, worked out from the owner's own
entry price and time (``paper.follow_own``). Nothing here buys, sells or records a sale: the owner does.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from valtrixo.alerts import layout
from valtrixo.core.text import price_text
from valtrixo.core.timeframes import HOUR_MS
from valtrixo.decision import paper as pp
from valtrixo.decision import rules as dr
from valtrixo.decision.holdings import NEAR_LIQUIDATION, Advice, Decision
from valtrixo.decision.messages import shares

TERM = {"days": "jangka pendek", "weeks": "jangka panjang", "trend": "trend BTC dan ETH"}
WHY = {
    "stop": "Kena stop loss",
    "breakeven": "Harga balik ke harga belimu setelah TP1, kena stop di harga entry",
    "trail": "Kena trailing stop",
    "time": "Sudah 7 hari, batas waktu trade jangka pendek",
    "trend": "Trend-nya patah: paling banyak dua dari empat ukuran trend masih naik",
    "market": "BTC turun ke bawah rata-rata 200 harinya",
    "gone": "Koinnya berhenti diperdagangkan",
}
TURNED = "Trend-nya balik: dua dari tiga rata-rata harian sudah ganti arah"  # of the BTC and ETH mode
CLOSE_ENOUGH = 0.02  # of the position: what lot sizes and fees may leave unsold


@dataclass(frozen=True, slots=True)
class Linked:
    """The owner's position, as recorded, and the signal it follows."""

    term: str  # "days", "weeks" or "trend"
    side: int
    futures: bool
    entry: float
    entry_ms: int
    bought: float = 0.0
    left: float = 0.0
    own_stop: float | None = None  # what the owner entered for the coin or the position
    own_target: float | None = None
    liquidation: float | None = None


@dataclass(frozen=True, slots=True)
class Judged:
    advice: Advice
    stage: str  # a new message is due when this changes
    sell: float = 0.0  # quantity, Spot only
    facts: dict[str, Any] = field(default_factory=dict)


def _away(x: float, price: float) -> str:
    return f"{(x / price - 1) * 100:+.1f}%"


def _until(p: Linked) -> int | None:
    return p.entry_ms + int(dr.TREND_PLAN.max_hold_hours * HOUR_MS) if p.term == "days" else None


def ending(p: Linked) -> str:
    """When it is over even if no level is reached."""
    until = _until(p)
    if p.term == "trend":
        return "Ditutup saat dua dari tiga rata-rata hariannya balik arah, dicek tiap jam 07:00 WIB."
    if until is None:
        return "Dijual saat trend-nya patah atau BTC turun ke bawah rata-rata 200 harinya."
    return f"{'Ditutup' if p.futures else 'Dijual'} paling lambat {layout.clock(until)}."


def parts() -> tuple[float, ...]:
    """The share of the position each target closes."""
    return tuple(tp.fraction for tp in dr.TREND_PLAN.take_profits)


def judge(p: Linked, t: pp.Trade, price: float, before: Mapping[str, Any] | None = None) -> Judged:
    """``t`` is the position followed so far, ``price`` the newest close, ``before`` the last advice's
    details."""
    word = "LONG" if p.side > 0 else "SHORT"
    sell_all: Decision = "FULL_SELL"
    hold: Decision = "HOLD"
    if p.futures:
        sell_all, hold = ("CLOSE_LONG", "HOLD_LONG") if p.side > 0 else ("CLOSE_SHORT", "HOLD_SHORT")
    facts: dict[str, Any] = {
        "entry": p.entry,
        "stop": t.stop,
        "targets": list(t.targets),
        "hits": list(t.hits),
        "until": _until(p),
        "result_pct": p.side * (price / p.entry - 1) * 100,
    }

    ends: list[str] = []
    if t.state == "closed":
        at = (
            f" di {price_text(t.exit)}"
            if t.exit is not None and t.reason in ("stop", "breakeven", "trail")
            else ""
        )
        why_closed = WHY.get(t.reason or "", "Semua target tercapai")
        ends.append(f"{TURNED if (p.term, t.reason) == ('trend', 'trend') else why_closed}{at}.")
    # what the owner set themselves counts as well, and stays reached when the price comes back
    was = before or {}
    if p.own_stop is not None:
        hit = p.side * (price - p.own_stop) <= 0 or was.get("own_stop_hit") == p.own_stop
        facts["own_stop_hit"] = p.own_stop if hit else None
        if hit:
            who = "stop di Jurnal" if p.futures else "harga invalidasi yang kamu isi"
            ends.append(f"Harga sudah menyentuh {who}, {price_text(p.own_stop)}.")
    if p.own_target is not None:
        hit = p.side * (price - p.own_target) >= 0 or was.get("own_target_hit") == p.own_target
        facts["own_target_hit"] = p.own_target if hit else None
        if hit:
            ends.append(f"Target di Jurnal {price_text(p.own_target)} tercapai.")
    if p.liquidation is not None and p.liquidation > 0:
        room, whole = p.side * (price - p.liquidation), p.side * (p.entry - p.liquidation)
        if whole > 0 and room / whole <= NEAR_LIQUIDATION:
            ends.append(f"Harga sudah dekat perkiraan likuidasi {price_text(p.liquidation)}.")
    if ends:
        return Judged(Advice(sell_all, ends, [], None if p.futures else 1.0, facts), "closed", p.left, facts)

    reached = [int(h[2:]) for h in t.hits if h.startswith("tp")]
    stage = f"tp{max(reached)}" if reached else "open"
    stop = f"Stop sekarang {price_text(t.stop)} ({_away(t.stop, price)})." if t.stop is not None else ""
    moved = "Stop sisanya sudah digeser ke harga entry." if stage == "tp1" else "Sisanya ikut trailing stop."
    if reached and not p.futures:
        due = sum(parts()[n - 1] for n in reached) * p.bought - (p.bought - p.left)
        if due > CLOSE_ENOUGH * p.bought:
            n = max(reached)
            why = [f"TP{n} {price_text(t.targets[n - 1])} tercapai.", moved]
            return Judged(Advice("PARTIAL_SELL", why, [], due / p.left, facts), stage, due, facts)
    why = []
    if reached and p.futures:
        n = max(reached)
        why.append(
            f"TP{n} {price_text(t.targets[n - 1])} tercapai: aturannya tutup {parts()[n - 1] * 100:g}%. "
            f"{moved}"
        )
    if stop:
        why.append(stop)
    following = next((x for n, x in enumerate(t.targets, 1) if n not in reached), None)
    if following is not None:
        n = t.targets.index(following) + 1
        why.append(f"TP{n} di {price_text(following)} ({_away(following, price)}).")
    why.append(ending(p))
    why.append(f"Hasil {word if p.futures else 'posisi ini'} sekarang {facts['result_pct']:+.1f}%.")
    return Judged(Advice(hold, why, [], None, facts), stage, 0.0, facts)


# --------------------------------------------------------------------------------------------- messages
def orders(p: Linked, t: pp.Trade) -> str:
    """What to place on the exchange right after buying."""
    rows = [("Entry", price_text(p.entry), "")]
    if t.stop is not None:
        rows.append(("Stop", price_text(t.stop), _away(t.stop, p.entry)))
    rows += [(f"TP{n}", price_text(x), _away(x, p.entry)) for n, x in enumerate(t.targets, 1)]
    lines = [layout.levels(rows)]
    if t.targets:
        lines.append(shares(dr.TREND_PLAN, "Tutup" if p.futures else "Jual"))
        lines.append("Setelah TP1, stop digeser ke harga entry.")
    return "\n".join(lines)


def message(p: Linked, t: pp.Trade, j: Judged, name: str, price: float, *, first: bool) -> str:
    """``name`` is the coin as shown, ``first`` the first message about this position."""
    where = f"{'Futures' if p.futures else 'Spot'}, ikut sinyal {TERM[p.term]}"
    sign = layout.DO
    if j.stage == "closed":
        word = "TUTUP " + ("LONG" if p.side > 0 else "SHORT") if p.futures else "JUAL SEMUA"
        head = f"{word} {name}"
    elif j.advice.decision == "PARTIAL_SELL":
        head = f"JUAL SEBAGIAN {name}"
    elif first:
        return layout.message(
            layout.title(layout.NOTED, f"Posisi {name} tercatat", "posisimu", where),
            orders(p, t),
            layout.section("Sampai kapan", ending(p)),
            layout.small(
                f"Pasang {'stop dan target' if t.targets else 'stop'} itu sendiri di Binance. "
                "Valtrixo cuma mengabari."
            ),
        )
    else:
        head, sign = f"{name}: TP{j.stage[2:]} tercapai", layout.GOOD
    now = [f"Harga {price_text(price)}"]
    if j.sell > 0 and not p.futures:
        share = "" if j.stage == "closed" else f" ({j.sell / p.bought * 100:.0f}% dari yang kamu beli)"
        now.append(f"Jual <b>{j.sell:.6g} {name}</b>{share}")
    return layout.message(
        layout.title(sign, head, "posisimu", where),
        "\n".join(now),
        layout.section("Alasan", layout.points(j.advice.reasons)),
        layout.small(
            "Valtrixo tidak menutup apa pun. Kalau posisinya sudah ditutup, tutup juga di Jurnal."
            if p.futures
            else "Valtrixo tidak menjual apa pun. Kalau sudah kamu jual, catat SELL-nya dan pilih sinyal ini."
        ),
    )
