"""Telegram messages of the modes' PAPER trades: what to do, how much it usually makes, and until when."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from valtrixo.core.text import price_text
from valtrixo.db.models import ModeTrade
from valtrixo.decision import rules as dr
from valtrixo.decision.messages import LABEL, pair
from valtrixo.portfolio.ledger import WIB

TERM = {"days": "JANGKA PENDEK", "weeks": "JANGKA PANJANG"}
REASONS = {
    "stop": "kena stop loss",
    "breakeven": "kena stop di harga entry",
    "trail": "kena trailing stop",
    "time": "sudah 7 hari",
    "trend": "trend-nya patah",
    "market": "BTC turun ke bawah rata-rata 200 harinya",
    "gone": "koinnya berhenti diperdagangkan",
}
NOTHING = "Valtrixo tidak membeli atau menjual apa pun. Ini masih uji coba, jangan pakai uang asli dulu."


def _pct(x: float, digits: int = 0) -> str:
    text = f"{x:+.{digits}f}%"
    return "0%" if float(text[:-1]) == 0 else text


def _between(a: float, b: float) -> str:
    low, high = _pct(a), _pct(b)
    return f"sekitar {low}" if low == high else f"{low} sampai {high}"


def _days(span: Sequence[float]) -> str:
    a, b = (max(1, round(x)) for x in span)
    return f"{a} hari" if a == b else f"{a} sampai {b} hari"


def _clock(at: datetime) -> str:
    return f"{at.astimezone(WIB):%d/%m %H:%M} WIB"


def _title(t: ModeTrade, term: str) -> str:
    word = "BUY" if t.market == "spot" else t.side.upper()
    where = "Spot" if t.market == "spot" else "Futures 1x"
    return f"<b>{LABEL} · {TERM[term]}\n{word} {pair(t.symbol)}</b> ({where})"


def _sell(t: ModeTrade) -> str:
    return "jual" if t.market == "spot" else "tutup"


def potential_lines(p: Mapping[str, Any] | None) -> list[str]:
    if not p:
        return []
    up, down = p["up_pct"], p["down_pct"]
    return [
        f"Potensi kalau berhasil: {_between(up[0], up[1])}, dalam {_days(p['up_days'])}",
        f"Kalau gagal: {_between(down[1], down[0])}, dalam {_days(p['down_days'])}",
        f"Di histori, {p['win'] * 100:.0f} dari 100 trade seperti ini untung. Bukan jaminan.",
    ]


def signal_text(t: ModeTrade, term: str, *, until: datetime | None, close_by: datetime | None) -> str:
    """A new trade. ``until`` ends the entry and ``close_by`` the trade, of a short-term one."""
    lines = [_title(t, term)]
    if until is not None:
        zone = dr.entry_zone(t.price, t.atr, 1 if t.side == "long" else -1)
        lines.append(
            f"Entry: {price_text(zone.low)} - {price_text(zone.high)}, sampai {_clock(until)}; "
            "lewat itu jangan dikejar. Makin cepat makin bagus."
        )
    else:
        lines.append(f"Beli di harga pasar, sekitar {price_text(t.price)}")
    if t.stop is not None:
        lines.append(f"Stop loss: {price_text(t.stop)} ({_pct((t.stop / t.price - 1) * 100, 1)})")
    if t.targets:
        shares = [tp.fraction * 100 for tp in dr.TREND_PLAN.take_profits]
        for n, (target, part) in enumerate(zip(t.targets, shares, strict=False), 1):
            gain = _pct((target / t.price - 1) * 100, 1)
            lines.append(f"TP{n}: {price_text(target)} ({gain}, {_sell(t)} {part:g}%)")
        lines.append("Sisanya ikut trailing stop.")
    lines += potential_lines(t.potential)
    if close_by is not None:
        lines.append(f"Ditutup paling lambat {_clock(close_by)}")
    else:
        lines.append(
            "Dijual saat trend-nya patah atau BTC turun ke bawah rata-rata 200 harinya. "
            "Dicek tiap hari jam 07:00 WIB, nanti kamu dikabari."
        )
    lines.append(f"Ukuran di akun PAPER: {t.share * 100:.0f}% modal")
    lines.append(NOTHING)
    return "\n".join(lines)


def same_text(t: ModeTrade, term: str) -> str:
    """The futures version of a Spot signal that was just sent."""
    stop = f", stop {price_text(t.stop)}" if t.stop is not None else ""
    return (
        f"{_title(t, term)}\n"
        f"Sinyalnya sama dengan BUY Spot yang sedang jalan: harga {price_text(t.price)}{stop}.\n"
        "Pilih salah satu, Spot atau Futures. Ambil dua-duanya berarti risikonya dobel di koin yang sama."
    )


def _head(t: ModeTrade, term: str) -> str:
    where = "Spot" if t.market == "spot" else "Futures"
    return f"{LABEL} · {TERM[term].capitalize()} · <b>{pair(t.symbol)}</b> ({where})"


def missed_text(t: ModeTrade, term: str, reason: str | None) -> str:
    why = (
        "harga tidak masuk zona entry sampai batas waktunya"
        if reason == "zone"
        else "harga menyentuh stop sebelum entry"
    )
    return f"{_head(t, term)} batal: {why}."


def target_text(t: ModeTrade, term: str, label: str) -> str:
    n = int(label[2:])
    target = t.targets[n - 1] if n <= len(t.targets) else None
    text = f"{_head(t, term)} TP{n} tercapai" + (f" di {price_text(target)}" if target else "") + "."
    part = dr.TREND_PLAN.take_profits[n - 1].fraction * 100
    text += f" {_sell(t).capitalize()} {part:g}%."
    return text + (" Stop dipindah ke harga entry." if n == 1 else " Sisanya ikut trailing stop.")


def closed_text(t: ModeTrade, term: str) -> str:
    reason = REASONS.get(t.exit_reason or "", "semua target tercapai")
    word = "TUTUP" if t.market == "futures" else "JUAL"
    return (
        f"{_head(t, term)}: <b>{word}</b>, {reason}.\n"
        f"Harga {price_text(t.exit_price or 0)}, hasil {_pct((t.result or 0) * 100, 1)} setelah biaya "
        f"({t.share * 100:.0f}% modal akun PAPER)."
    )


def market_words(strong: bool, distance_pct: float) -> str:
    return f"BTC {abs(distance_pct):.0f}% di {'atas' if strong else 'bawah'} rata-rata 200 harinya"


def market_text(strong: bool, distance_pct: float) -> str:
    if strong:
        return (
            f"<b>{LABEL} · Pasar sehat lagi</b>\n{market_words(strong, distance_pct)}. "
            "Mode-nya boleh membuka trade baru; sinyalnya datang kalau ada setup."
        )
    return (
        f"<b>{LABEL} · Pasar melemah</b>\n{market_words(strong, distance_pct)}. "
        "Semua mode berhenti membuka trade baru, dan trade jangka panjang yang masih jalan dijual."
    )


def joined_text(name: str, replaces: str | None = None) -> str:
    """``replaces`` names the version that stops: "harian" or "per jam"."""
    more = f" Versi {replaces}nya tidak membuka trade baru lagi." if replaces else ""
    return f"<b>{LABEL} · {name}</b> lolos uji histori dan ikut uji coba mulai sekarang.{more}"


def start_text(names: Sequence[str], strong: bool, distance_pct: float) -> str:
    now = (
        "Sinyal datang kalau ada setup."
        if strong
        else "Selama itu tidak ada sinyal baru. Kamu dikabari begitu pasarnya sehat lagi."
    )
    return (
        f"<b>{LABEL} · Uji coba mode dimulai</b>\n{', '.join(names)}.\n"
        f"{market_words(strong, distance_pct)}. {now}"
    )
