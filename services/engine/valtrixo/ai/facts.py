"""What the AI is told when it has to explain something: finished sentences with finished figures.

Built from the same answers the pages show, so an explanation cannot rest on anything the owner does not see.
Quantities, balances and the portfolio's value are left out: they are not needed to explain a rule and stay on
the server. Pure functions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from valtrixo.core.text import price_text
from valtrixo.decision import modes as mo
from valtrixo.decision import rules as dr
from valtrixo.portfolio.ledger import WIB

WORDS = {
    "HOLD": "HOLD",
    "PARTIAL_SELL": "JUAL SEBAGIAN",
    "FULL_SELL": "JUAL SEMUA",
    "HOLD_LONG": "HOLD LONG",
    "HOLD_SHORT": "HOLD SHORT",
    "CLOSE_LONG": "TUTUP LONG",
    "CLOSE_SHORT": "TUTUP SHORT",
}
NEEDS = {
    "days": "hari yang terhitung sejak PAPER mulai",
    "trades": "trade PAPER yang selesai",
}
ONLY_HEALTHY = (
    "Mode yang cuma beli hanya membuka trade baru kalau harga penutupan harian BTC di atas rata-rata 200 "
    "harinya. Di bawah itu mode-mode itu diam dan uangnya tetap USDT."
)


@dataclass(frozen=True, slots=True)
class Facts:
    subject: str
    question: str
    lines: tuple[str, ...]

    def text(self) -> str:
        return "\n".join(f"- {x}" for x in self.lines)


def _pct(x: float, digits: int = 1) -> str:
    return f"{x:+.{digits}f}%"


def _away(x: float, base: float) -> str:
    return _pct((x / base - 1) * 100)


def _clock(at: datetime) -> str:
    return f"{at.astimezone(WIB):%d/%m %H:%M} WIB"


def _coin(symbol: str) -> str:
    return symbol.removesuffix("USDT")


def mode_name(mode: str) -> str:
    m = next((x for x in mo.MODES if x.key == mode), None)
    if m is None:
        return mode
    if m.term == "trend":
        return "LONG atau SHORT di Futures BTC dan ETH"
    where = "Spot" if m.market == "spot" else f"Futures {'LONG' if m.side > 0 else 'SHORT'}"
    return f"{where} jangka {'pendek' if m.term == 'days' else 'panjang'}"


def entry_rule(mode: str) -> str:
    m = next((x for x in mo.MODES if x.key == mode), None)
    if m is None:
        return ""
    if m.term == "trend":
        return (
            "Aturan masuk mode ini: LONG kalau harga penutupan harian di atas rata-rata 20, 50 dan 100 "
            "harinya, SHORT kalau di bawah ketiganya, dan tunggu kalau ketiganya tidak sepakat. Mode ini "
            "tidak melihat rata-rata 200 hari BTC."
        )
    if m.term == "weeks":
        rule = "harga penutupan harian di atas harga 10, 20, 40 dan 80 hari sebelumnya"
    elif m.side > 0:
        rule = "harga tembus di atas harga tertinggi 20 hari terakhir"
    else:
        rule = "koin yang turun lebih dari 25% dalam 30 hari dan sedang mantul lebih dari 5% dalam 7 hari"
    return f"Aturan masuk mode ini: {rule}, dan BTC di atas rata-rata 200 harinya."


def exit_rule(mode: str) -> str:
    if mo.term_of(mode) == "trend":
        return (
            "Aturan keluar mode ini: ditutup kalau dua dari tiga rata-rata harian itu sudah balik arah, atau "
            "kalau kena stop loss 3 ATR harian dari entry. Tidak ada target dan tidak ada batas waktu."
        )
    if mo.term_of(mode) == "weeks":
        return (
            "Aturan keluar mode ini: dijual kalau paling banyak dua dari empat ukuran trend-nya masih naik, "
            "kalau BTC turun ke bawah rata-rata 200 harinya, atau kalau kena stop loss."
        )
    parts = [f"{tp.fraction * 100:g}%" for tp in dr.TREND_PLAN.take_profits]
    return (
        f"Aturan keluar mode ini: {parts[0]} ditutup di TP1 lalu stop digeser ke harga entry, {parts[1]} "
        "ditutup di TP2, sisanya ikut trailing stop, dan semuanya ditutup paling lama setelah 7 hari."
    )


def market(modes: Sequence[Mapping[str, Any]]) -> list[str]:
    """BTC against its average, as the modes saw it at the newest daily close."""
    m = next((x for x in modes if x["strong"] is not None and x["distance_pct"] is not None), None)
    if m is None:
        return ["Mode-nya belum mulai menilai pasar.", ONLY_HEALTHY]
    d = float(m["distance_pct"])
    side = "di atas" if m["strong"] else "di bawah"
    since = f", sejak {m['since'].astimezone(WIB):%d/%m/%Y}" if m["since"] else ""
    out = [f"BTC {abs(d):.0f}% {side} rata-rata 200 harinya{since}.", ONLY_HEALTHY]
    if not m["strong"]:
        climb = (100 / (100 + d) - 1) * 100
        out.append(
            f"Dengan rata-rata sekarang, BTC perlu naik sekitar {climb:.0f}% untuk melewatinya. Rata-ratanya "
            "sendiri ikut bergerak tiap hari, jadi waktunya tidak bisa ditentukan."
        )
    return out


UNPROVEN = (
    "Mode ini belum lolos uji histori: perkiraan untung per trade-nya belum cocok dengan kenyataan. Ia tetap "
    "dicatat di PAPER buat dinilai, dan belum boleh diikuti pakai uang asli."
)


def _paper_state(m: Mapping[str, Any]) -> str:
    if m["ready"]:
        return "Semua syarat uang asli untuk mode ini sudah terpenuhi. Itu bukan jaminan untung."
    missing = [
        f"baru {n['have']:.0f} dari {n['need']:.0f} {NEEDS[n['code']]}"
        for n in m["needs"]
        if n["code"] in NEEDS and not n["met"]
    ]
    why = f": {', '.join(missing)}" if missing else ""
    return f"Mode ini masih uji coba (PAPER) dan belum memenuhi syarat uang asli{why}."


def signal(t: Mapping[str, Any], m: Mapping[str, Any], modes: Sequence[Mapping[str, Any]]) -> Facts:
    """A PAPER trade of a mode."""
    spot = t["market"] == "spot"
    word = "BUY" if spot else t["side"].upper()
    base = float(t["entry_price"] or t["price"])
    lines = [
        f"Keputusan mesin: {word} {_coin(t['symbol'])}, {mode_name(m['mode'])}.",
        entry_rule(m["mode"]),
        f"Sinyalnya keluar {_clock(t['signal_at'])} di harga {price_text(float(t['price']))}.",
    ]
    if t["state"] == "waiting":
        until = f" paling lambat {_clock(t['until'])}" if t["until"] else ""
        lines.append(f"Statusnya masih menunggu harga di zona entry{until}.")
    elif t["entry_price"]:
        lines.append(f"PAPER masuk di harga {price_text(base)}.")
    if t["stop"] is not None:
        moved = " (sudah digeser ke atas karena TP1 tercapai)" if "tp1" in t["hits"] and spot else ""
        lines.append(f"Stop loss {price_text(t['stop'])}, {_away(t['stop'], base)} dari entry{moved}.")
    for n, x in enumerate(t["targets"], 1):
        done = ", sudah tercapai" if f"tp{n}" in t["hits"] else ""
        lines.append(f"TP{n} {price_text(x)}, {_away(x, base)} dari entry{done}.")
    lines.append(exit_rule(m["mode"]))
    if m["active"] and not m["passed"]:
        lines.append(UNPROVEN)
    if t["state"] in ("open", "closed") and t["result_pct"] is not None:
        lines.append(f"Hasil {'akhir' if t['state'] == 'closed' else 'sejauh ini'} {_pct(t['result_pct'])}.")
    p = t["potential"]
    if p:
        lines.append(
            f"Di uji histori, {p['win'] * 100:.0f} dari 100 trade seperti ini untung. Yang untung biasanya "
            f"{_pct(p['up_pct'][0], 0)} sampai {_pct(p['up_pct'][1], 0)}, yang rugi biasanya "
            f"{_pct(p['down_pct'][1], 0)} sampai {_pct(p['down_pct'][0], 0)}."
        )
    lines += [*market(modes)[:2], _paper_state(m)]
    question = f"Kenapa ada sinyal {word} {_coin(t['symbol'])}, dan apa yang harus diperhatikan?"
    return Facts(f"signal:{t['id']}", question, tuple(x for x in lines if x))


def held(d: Mapping[str, Any]) -> Facts:
    """Advice on a coin or a position the owner holds."""
    x, coin = d["details"], _coin(d["symbol"])
    where = "Spot" if d["kind"] == "holding" else f"Futures {x.get('side') or ''}".strip()
    lines = [
        f"Saran mesin: {WORDS.get(d['decision'], d['decision'])} untuk {coin} di {where}, sejak "
        f"{_clock(d['since'])}.",
        "Alasan mesin: " + " ".join(d["reasons"]),
    ]
    if d["risks"]:
        lines.append("Catatan mesin: " + " ".join(d["risks"]))
    if d["price"] is not None:
        lines.append(f"Harga terakhir {price_text(float(d['price']))}.")
    line = x.get("line") if x.get("line") is not None else x.get("stop")
    if line is not None:
        away = f", {_away(float(line), float(d['price']))} dari harga sekarang" if d["price"] else ""
        lines.append(f"Garis stop {price_text(float(line))}{away}. Kalau harga lewat situ, sarannya berubah.")
    if x.get("result_pct") is not None:
        lines.append(f"Hasil posisi ini sekarang {_pct(float(x['result_pct']))}.")
    if x.get("purpose") == "keep":
        lines.append(
            "Pemiliknya memilih Simpan: koin ini tidak pernah disarankan dijual, cuma diberi catatan."
        )
    elif x.get("purpose") == "long":
        lines.append(
            "Pemiliknya memilih jangka panjang. Aturannya cuma melihat BTC: pegang selama BTC di atas rata-"
            "rata 200 harinya atau lebih murah dari harga beli rata-rata pemiliknya (MVRV di bawah 1), dan "
            "di luar pasar kalau dua-duanya tidak terpenuhi."
        )
    elif x.get("mode"):
        lines += [f"Posisi ini ikut sinyal {mode_name(x['mode'])}.", exit_rule(x["mode"])]
    else:
        lines.append(
            "Posisi ini tidak ikut sinyal, jadi dinilai dengan garis stop umum yang longgar dan arah trend."
        )
    lines.append(
        "Valtrixo cuma memberi saran. Yang menjual atau menutup di Binance selalu pemiliknya sendiri."
    )
    question = f"Kenapa sarannya {WORDS.get(d['decision'], d['decision'])} untuk {coin}?"
    subject = f"held:{d['market']}:{d['symbol']}:{d['ref_id']}"
    return Facts(subject, question, tuple(lines))


def today(modes: Sequence[Mapping[str, Any]], holdings: Sequence[Mapping[str, Any]]) -> Facts:
    """The state of everything: why there are signals or why there are none."""
    lines = market(modes)
    active = [m for m in modes if m["active"]]
    for m in active:
        n = len(m["running"])
        running = ", ".join(_coin(t["symbol"]) for t in m["running"])
        now = f"{n} trade PAPER berjalan ({running})" if n else "tidak ada trade PAPER yang berjalan"
        lines.append(f"{mode_name(m['mode'])}: {now}. {entry_rule(m['mode'])} {_paper_state(m)}")
        if not m["passed"]:
            lines.append(UNPROVEN)
    failed = [mode_name(m["mode"]) for m in modes if not m["passed"] and not m["active"]]
    if failed:
        lines.append(f"Belum lolos uji histori, jadi tidak memberi sinyal: {', '.join(failed)}.")
    if not active:
        lines.append("Belum ada mode yang boleh memberi sinyal.")
    for d in holdings:
        result = d["details"].get("result_pct")
        so_far = f", hasil {_pct(float(result))}" if result is not None else ""
        where = "Spot" if d["kind"] == "holding" else "Futures"
        lines.append(
            f"Yang dipegang: {_coin(d['symbol'])} ({where}), saran {WORDS.get(d['decision'], d['decision'])}"
            f"{so_far}. {' '.join(d['reasons'])}"
        )
    if not holdings:
        lines.append("Tidak ada koin atau posisi futures yang sedang dinilai.")
    return Facts("today", "Bagaimana keadaan sekarang, dan kenapa ada atau tidak ada sinyal?", tuple(lines))
