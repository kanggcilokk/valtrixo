"""Why a setup became a signal or not. Reads what the engines decided; decides nothing.

A setup can become a signal in three ways: through the decision engine 1.0, through a strategy that the owner
switched on, and through a PAPER mode. For each way that looks at its strategy the tracker writes down the
signal it led to, or every condition that kept it back, not only the first one. The decision engine's
conditions come from its own ``_judge``; the facts (which signals exist) from its tables.

``by`` in a reason says who refused: ``strategy`` (its own BTC condition), ``engine``, ``user`` or ``paper``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from valtrixo.core.timeframes import DAY_MS
from valtrixo.db.models import ModeTrade, SetupRecord, Signal
from valtrixo.decision import modes as mo
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import PAPER_GROUPS, selected, trials
from valtrixo.decision.service import setup_key
from valtrixo.opportunity.detect import LATE_TREND_FACT, TREND, WEEKS, Found
from valtrixo.risk.engine import is_held, verdict_of

Reason = dict[str, Any]
Ref = dict[str, Any]

# the start of each text of rules.check_signal and of the sizing, and the code it is counted under
ENGINE_CODES = (
    ("Strategi ini rugi", "record_losing"),
    ("Rekam jejak strategi", "record_unknown"),
    ("Skor ", "score"),
    ("Forecast yang terbukti", "forecast_against"),
    ("Reward/risk", "reward_risk"),
    ("Risk/reward", "reward_risk"),
    ("Spread ", "spread"),
    ("Likuidasi ", "liquidation"),
    ("Funding ", "funding"),
    ("Eksposur portofolio", "exposure"),
    ("Margin habis", "exposure"),
    ("Sudah ada ", "positions_full"),
    ("Batas rugi harian", "daily_loss"),
    ("Ukuran posisi", "order_size"),
    ("Jumlah ", "order_size"),
    ("Nilai order", "order_size"),
)
STRATEGY_BTC: Reason = {
    "by": "strategy",
    "code": "btc_against",
    "text": "BTC 4H tidak mendukung arah ini, syarat dari strateginya sendiri.",
}
RECORDED_ONLY: Reason = {
    "by": "strategy",
    "code": "recorded_only",
    "text": "Detektor baru, cuma dicatat sampai terbukti di uji mingguan.",
}
TOO_FAR = "Stop-nya terlalu dekat atau terlalu jauh dari harga."


def reason(by: str, code: str, text: str, **more: Any) -> Reason:
    return {"by": by, "code": code, "text": text, **more}


def engine_code(text: str) -> str:
    return next((code for start, code in ENGINE_CODES if text.startswith(start)), "other")


# ------------------------------------------------------------------------------------------- engine and user
@dataclass(slots=True)
class Judged:
    """What the engine's own checks say of one setup. ``blocked`` None: it could not be judged at all."""

    found: Found
    blocked: list[str] | None
    score: float | None = None
    rank: tuple[bool, float] = (False, 0.0)


def signal_for(signals: Sequence[tuple[Signal, str]], f: Found, source: str) -> Signal | None:
    """The signal that this very setup became, by its setup key (strategy, pair, candle)."""
    bar = f.signal_ms - 15 * 60_000
    key = f"{f.strategy}:{f.symbol}:{bar}"
    # futures signals of the engine have the market in their key since 25 December 2026, older ones do not
    want = {f"engine:{key}", setup_key(f.strategy, f.market, f.symbol, bar)} if source == "engine" else {key}
    for s, symbol in signals:
        if s.setup_key in want and s.market == f.market and s.source == source and symbol == f.symbol:
            return s
    return None


def _ref(s: Signal) -> Ref:
    """A signal that a setup became. One that the Risk Engine held back says why: it was not sent."""
    ref: Ref = {"kind": "signal", "id": s.id, "source": s.source}
    if is_held(s):
        ref["held"] = [r["code"] for r in (verdict_of(s) or {}).get("reasons", [])]
    return ref


def engine_way(
    judged: Judged,
    rivals: Sequence[Judged],
    signals: Sequence[tuple[Signal, str]],
    *,
    max_open: int,
) -> tuple[list[Ref], list[Reason]]:
    """The way through the decision engine 1.0. ``rivals`` are the other setups of the pair at this close:
    the engine takes the best one only."""
    f = judged.found
    made = signal_for(signals, f, "engine")
    if made is not None:
        return [_ref(made)], []
    if judged.blocked is None:
        return [], [reason("engine", "stop_distance", TOO_FAR)]
    if judged.blocked:
        return [], [reason("engine", engine_code(t), t) for t in judged.blocked]
    at = f.signal_ms
    running = [(s, x) for s, x in signals if s.source == "engine" and s.market == f.market and _open(s, at)]
    if any(symbol == f.symbol for _s, symbol in running):
        return [], [reason("engine", "pair_busy", "Masih ada sinyal mesin lama yang jalan di koin ini.")]
    if any(r.rank > judged.rank for r in rivals):
        return [], [
            reason("engine", "other_setup", "Di candle yang sama, setup lain di koin ini lebih kuat.")
        ]
    if len(running) >= max_open:
        return [], [reason("engine", "positions_full", f"Posisi paper sudah penuh ({max_open}).")]
    text = "Lolos semua syarat, tapi worker tidak memprosesnya: telat, atau langkahnya gagal."
    return [], [reason("engine", "not_issued", text)]


def _ms(at: Any) -> int:
    return int(at.timestamp() * 1000)


def _open(s: Signal, at_ms: int) -> bool:
    """Whether a signal from before was still running at that moment."""
    return _ms(s.data_as_of) < at_ms and (s.closed_at is None or _ms(s.closed_at) > at_ms)


def user_way(
    f: Found, switched_on: bool, signals: Sequence[tuple[Signal, str]]
) -> tuple[list[Ref], list[Reason]]:
    """The way through a strategy that the owner switched on. A strategy that is off is no refusal."""
    made = signal_for(signals, f, "strategy")
    if made is not None:
        return [_ref(made)], []
    if not switched_on:
        return [], []
    busy = any(
        symbol == f.symbol
        and s.source == "strategy"
        and s.market == f.market
        and s.setup_key.startswith(f"{f.strategy}:")
        and _open(s, f.signal_ms)
        for s, symbol in signals
    )
    if busy:
        return [], [reason("user", "pair_busy", "Sinyal strategi ini di koin yang sama masih jalan.")]
    return [], [reason("user", "not_issued", "Strateginya aktif, tapi worker tidak sempat memprosesnya.")]


# --------------------------------------------------------------------------------------------- PAPER modes
@dataclass(slots=True)
class Modes:
    """What the PAPER modes know at one close."""

    reports: dict[str, SetupRecord]  # of the modes that may open trades, by record key
    chosen: list[str]  # of every group the mode that is used now
    strong: bool | None  # BTC above its 200-day average; None: not known
    coins: dict[str, set[str]]  # per mode the pairs that count this month
    trades: Sequence[ModeTrade]  # around this close, of every mode
    notes: dict[str, str] = field(default_factory=dict)  # what a mode wrote about a skipped check
    trials_on: bool = False


def _uses(m: mo.Mode, f: Found) -> bool:
    if m.market != f.market:
        return False
    if f.strategy == WEEKS:
        return m.term == "weeks"
    if f.strategy == TREND:
        return m.term == "trend"
    return f.strategy in m.strategies


def _runs(t: ModeTrade, at_ms: int) -> bool:
    if _ms(t.signal_at) >= at_ms or t.state == "missed":
        return False
    return t.exit_at is None or _ms(t.exit_at) > at_ms


def paper_way(f: Found, known: Modes) -> tuple[list[Ref], list[Reason]]:
    """The way through the PAPER modes: per group of a mode and its spares the one that is used now, or the
    first that looks at this strategy when none of them is."""
    by_key = {m.key: m for m in selected()}
    refs: list[Ref] = []
    reasons: list[Reason] = []
    for group in PAPER_GROUPS:
        able = [k for k in group if _uses(by_key[k], f)]
        if not able:
            continue
        key = next((k for k in known.chosen if k in able), able[0])
        got, why = _mode(f, by_key[key], group, known)
        refs += got
        reasons += why
    if known.trials_on:
        for m in trials():
            t = _trade_of(f, m.key, known.trades) if _uses(m, f) else None
            if t is not None and t.taken:
                refs.append({"kind": "mode_trade", "id": t.id, "mode": m.key})
    return refs, reasons


def _trade_of(f: Found, mode: str, trades: Sequence[ModeTrade]) -> ModeTrade | None:
    side = mo.SIDE_WORD[f.side]
    for t in trades:
        if (t.mode, t.symbol, t.side) != (mode, f.symbol, side):
            continue
        if _ms(t.signal_at) == f.signal_ms and t.order_until is None:
            return t
        placed = (f.signal_ms - 1) // DAY_MS * DAY_MS  # that morning's order buys the same breakout
        if t.order_until is not None and _ms(t.signal_at) == placed:
            return t
    return None


def _mode(f: Found, m: mo.Mode, group: Sequence[str], known: Modes) -> tuple[list[Ref], list[Reason]]:
    def no(code: str, text: str) -> Reason:
        return reason("paper", code, text, mode=m.key)

    t = _trade_of(f, m.key, known.trades)
    if t is not None and t.taken:
        return [{"kind": "mode_trade", "id": t.id, "mode": m.key}], []
    out: list[Reason] = []
    if mo.row_key(m) not in known.reports:
        out.append(no("test_failed", "Modenya belum lolos uji histori."))
    elif m.key not in known.chosen:
        out.append(no("spare", "Versi lain dari mode ini yang dipakai sekarang."))
    if m.market_filter and known.strong is not None and known.strong != (m.regime > 0):
        weak = "BTC di bawah rata-rata 200 hari, mode ini menunggu pasar sehat."
        out.append(no("market_filter", weak if m.regime > 0 else "BTC di atas rata-rata 200 hari."))
    if m.key in known.coins and f.symbol not in known.coins[m.key]:
        size = f"{m.coins} koin paling ramai" if m.coins else "koin yang dihitung"
        out.append(no("not_liquid", f"Bukan bagian dari {size} bulan ini."))
    if m.term == "trend":
        if f.features.get(LATE_TREND_FACT, 0) > tr.JOIN_DAYS:
            out.append(no("late_trend", f"Trendnya sudah jalan lebih dari {tr.JOIN_DAYS} hari."))
        if f.features.get("held_back"):
            out.append(no("held_back", "Baru kena stop di arah yang sama, menunggu trend baru."))
    if any(x.mode in group and x.symbol == f.symbol and _runs(x, f.signal_ms) for x in known.trades):
        out.append(no("pair_busy", "Mode ini masih punya trade yang jalan di koin ini."))
    if t is not None:
        out.append(no("no_room", "Akun PAPER mode ini penuh, jadi sinyalnya tidak dikirim."))
    if not out:
        note = known.notes.get(m.key)
        out.append(no("not_issued", note or "Lolos semua syarat, tapi worker tidak sempat memprosesnya."))
    return [], out
