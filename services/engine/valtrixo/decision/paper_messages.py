"""Telegram messages of the modes' PAPER trades: what to do, how much it usually makes, and until when."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from valtrixo.alerts import layout
from valtrixo.core.text import price_text
from valtrixo.db.models import ModeTrade
from valtrixo.decision import rules as dr
from valtrixo.decision.messages import LABEL, coin, pct, shares

TERM = {"days": "jangka pendek", "weeks": "jangka panjang"}
REASONS = {
    "stop": "kena stop loss",
    "breakeven": "kena stop di harga entry",
    "trail": "kena trailing stop",
    "time": "sudah 7 hari",
    "trend": "trend-nya patah",
    "market": "BTC turun ke bawah rata-rata 200 harinya",
    "gone": "koinnya berhenti diperdagangkan",
}
NOTHING = "Masih uji coba, jangan pakai uang asli dulu. Valtrixo tidak membeli atau menjual apa pun."


def _pct(x: float, digits: int = 0) -> str:
    text = f"{x:+.{digits}f}%"
    return "0%" if float(text[:-1]) == 0 else text


def _between(a: float, b: float) -> str:
    low, high = _pct(a), _pct(b)
    return f"sekitar {low}" if low == high else f"{low} sampai {high}"


def _days(span: Sequence[float]) -> str:
    a, b = (max(1, round(x)) for x in span)
    return f"{a} hari" if a == b else f"{a} sampai {b} hari"


def _where(t: ModeTrade, term: str) -> str:
    return f"{'Spot' if t.market == 'spot' else 'Futures 1x'}, {TERM[term]}"


def _side(t: ModeTrade) -> str:
    return "BUY" if t.market == "spot" else t.side.upper()


def _title(t: ModeTrade, term: str, more: str = "") -> str:
    sign = layout.BUY if t.side == "long" else layout.SHORT
    return layout.title(sign, f"{_side(t)} {coin(t.symbol)}", LABEL, f"{_where(t, term)}.{more}")


def _sell(t: ModeTrade) -> str:
    return "Jual" if t.market == "spot" else "Tutup"


def potential_lines(p: Mapping[str, Any] | None) -> list[str]:
    if not p:
        return []
    up, down = p["up_pct"], p["down_pct"]
    return [
        f"Kalau berhasil: <b>{_between(up[0], up[1])}</b>, dalam {_days(p['up_days'])}",
        f"Kalau gagal: <b>{_between(down[1], down[0])}</b>, dalam {_days(p['down_days'])}",
        f"Di histori, {p['win'] * 100:.0f} dari 100 trade seperti ini untung. Bukan jaminan.",
    ]


def signal_text(t: ModeTrade, term: str, *, until: datetime | None, close_by: datetime | None) -> str:
    """A new trade. ``until`` ends the entry and ``close_by`` the trade, of a short-term one."""
    if until is not None:
        zone = dr.entry_zone(t.price, t.atr, 1 if t.side == "long" else -1)
        rows = [("Entry", f"{price_text(zone.low)} - {price_text(zone.high)}", "")]
        how = [
            f"Masuk paling lambat {layout.clock(until)}. Makin cepat makin bagus, lewat itu jangan dikejar."
        ]
    else:
        rows = [("Harga", price_text(t.price), "")]
        how = ["Beli di harga pasar."]
    if t.stop is not None:
        rows.append(("Stop", price_text(t.stop), pct(t.stop, t.price)))
    rows += [(f"TP{n}", price_text(x), pct(x, t.price)) for n, x in enumerate(t.targets, 1)]
    if t.targets:
        how.append(shares(dr.TREND_PLAN, _sell(t)))
    if close_by is not None:
        end = [f"Ditutup paling lambat {layout.clock(close_by)}."]
    else:
        end = [
            "Dijual saat trend-nya patah, atau saat BTC turun ke bawah rata-rata 200 harinya.",
            "Dicek tiap hari jam 07:00 WIB, nanti kamu dikabari.",
        ]
    return layout.message(
        _title(t, term, f" Ukuran {t.share * 100:.0f}% modal akun PAPER."),
        "\n".join([layout.levels(rows), *how]),
        layout.section("Potensi", *potential_lines(t.potential)),
        layout.section("Sampai kapan", *end),
        layout.small(NOTHING),
    )


def same_text(t: ModeTrade, term: str) -> str:
    """The futures version of a Spot signal that was just sent."""
    stop = f", stop {price_text(t.stop)}" if t.stop is not None else ""
    return layout.message(
        _title(t, term),
        f"Sinyalnya sama dengan BUY Spot yang sedang jalan: harga {price_text(t.price)}{stop}.",
        "<b>Pilih salah satu, Spot atau Futures.</b> Ambil dua-duanya berarti risikonya dobel.",
    )


def missed_text(t: ModeTrade, term: str, reason: str | None) -> str:
    why = (
        "Harga tidak masuk zona entry sampai batas waktunya."
        if reason == "zone"
        else "Harga menyentuh stop sebelum entry."
    )
    return layout.message(
        layout.title(layout.OFF, f"{_side(t)} {coin(t.symbol)} batal", LABEL, _where(t, term)), why
    )


def target_text(t: ModeTrade, term: str, label: str) -> str:
    n = int(label[2:])
    target = t.targets[n - 1] if n <= len(t.targets) else None
    part = dr.TREND_PLAN.take_profits[n - 1].fraction * 100
    rest = "stop sisanya dipindah ke harga entry" if n == 1 else "sisanya ikut trailing stop"
    return layout.message(
        layout.title(layout.GOOD, f"{coin(t.symbol)}: TP{n} tercapai", LABEL, _where(t, term)),
        (f"Harga {price_text(target)}. " if target else "") + f"{_sell(t)} {part:g}%, {rest}.",
    )


def closed_text(t: ModeTrade, term: str) -> str:
    result = _pct((t.result or 0) * 100, 1)
    sign = layout.OFF if result == "0%" else layout.GOOD if (t.result or 0) > 0 else layout.BAD
    return layout.message(
        layout.title(sign, f"{_sell(t).upper()} {coin(t.symbol)}, hasil {result}", LABEL, _where(t, term)),
        f"Harga {price_text(t.exit_price or 0)}. Alasannya: "
        f"{REASONS.get(t.exit_reason or '', 'semua target tercapai')}.",
        layout.small(f"Hasil setelah biaya, ukuran {t.share * 100:.0f}% modal akun PAPER."),
    )


def market_words(strong: bool, distance_pct: float) -> str:
    return f"BTC {abs(distance_pct):.0f}% di {'atas' if strong else 'bawah'} rata-rata 200 harinya"


def market_text(strong: bool, distance_pct: float) -> str:
    if strong:
        return layout.message(
            layout.title(layout.UP, "Pasar sehat lagi", LABEL, f"{market_words(strong, distance_pct)}."),
            "Mode boleh membuka trade baru. Sinyalnya datang kalau ada setup.",
        )
    return layout.message(
        layout.title(layout.DOWN, "Pasar melemah", LABEL, f"{market_words(strong, distance_pct)}."),
        "Semua mode berhenti membuka trade baru, dan trade jangka panjang yang masih jalan dijual.",
    )


def joined_text(name: str, replaces: str | None = None) -> str:
    """``replaces`` names the version that stops: "harian" or "per jam"."""
    more = f" Versi {replaces}nya tidak membuka trade baru lagi." if replaces else ""
    return layout.message(
        layout.title(layout.TRIAL, "Mode baru ikut uji coba", LABEL, f"{name}."),
        f"Lolos uji histori dan ikut uji coba mulai sekarang.{more}",
    )


def start_text(names: Sequence[str], strong: bool, distance_pct: float) -> str:
    now = (
        "Sinyal datang kalau ada setup."
        if strong
        else "Selama itu tidak ada sinyal baru. Kamu dikabari begitu pasarnya sehat lagi."
    )
    return layout.message(
        layout.title(layout.TRIAL, "Uji coba mode dimulai", LABEL),
        layout.points(names),
        f"{market_words(strong, distance_pct)}. {now}",
    )
