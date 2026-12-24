"""Telegram messages of the modes' PAPER trades: what to do, how much it usually makes, and until when."""

from __future__ import annotations

from collections.abc import Container, Mapping, Sequence
from datetime import datetime
from typing import Any

from valtrixo.alerts import layout
from valtrixo.core.text import price_text
from valtrixo.db.models import ModeTrade
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision.messages import LABEL, coin, pct, shares

TERM = {"days": "jangka pendek", "weeks": "jangka panjang", "trend": "ikut trend"}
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


TRIAL = f"{LABEL}, uji tanpa filter"
TRIAL_ONLY = "Ini uji filternya, bukan sinyal buat diikuti. Jangan pakai uang asli."


def _tag(t: ModeTrade) -> str:
    return TRIAL if t.mode in mo.TRIALS else LABEL


def usual_words(average_pct: float) -> str:
    """What a trade earned on average in history: "rata-ratanya kurang lebih impas (-0.1% per trade)"."""
    what = "kurang lebih impas" if abs(average_pct) < 0.5 else "untung" if average_pct > 0 else "rugi"
    return f"rata-ratanya {what} ({_pct(average_pct, 1)} per trade)"


def _where(t: ModeTrade, term: str) -> str:
    return f"{'Spot' if t.market == 'spot' else 'Futures 1x'}, {TERM[term]}"


def _side(t: ModeTrade) -> str:
    return "BUY" if t.market == "spot" else t.side.upper()


def _title(t: ModeTrade, term: str, more: str = "") -> str:
    sign = layout.BUY if t.side == "long" else layout.SHORT
    return layout.title(sign, f"{_side(t)} {coin(t.symbol)}", _tag(t), f"{_where(t, term)}.{more}")


def _sell(t: ModeTrade) -> str:
    return "Jual" if t.market == "spot" else "Tutup"


UNPROVEN = "Perkiraan untung per trade-nya belum cocok dengan kenyataan, jadi angkanya tidak ditulis."


def potential_lines(p: Mapping[str, Any] | None) -> list[str]:
    if not p:
        return []
    up, down = p["up_pct"], p["down_pct"]
    return [
        f"Kalau berhasil: <b>{_between(up[0], up[1])}</b>, dalam {_days(p['up_days'])}",
        f"Kalau gagal: <b>{_between(down[1], down[0])}</b>, dalam {_days(p['down_days'])}",
        f"Di histori, {p['win'] * 100:.0f} dari 100 trade seperti ini untung. Bukan jaminan.",
    ]


def signal_text(
    t: ModeTrade,
    term: str,
    *,
    until: datetime | None,
    close_by: datetime | None,
    usual: float | None = None,
    won: float | None = None,
) -> str:
    """A new trade. ``until`` ends the entry and ``close_by`` the trade, of a short-term one. ``usual`` is the
    average result in history, said of a trial only: a mode has passed its test, a trial has not. ``won`` is
    the share of winners in history of a mode that runs without having passed: what they earned is left
    out."""
    if t.mode in mo.TRIALS:
        return _trial_signal(t, term, close_by, usual)
    if until is not None:
        zone = dr.entry_zone(t.price, t.atr, 1 if t.side == "long" else -1)
        rows = [("Entry", f"{price_text(zone.low)} - {price_text(zone.high)}", "")]
        how = [
            f"Masuk paling lambat {layout.clock(until)}. Makin cepat makin bagus, lewat itu jangan dikejar."
        ]
    else:
        rows = [("Harga", price_text(t.price), "")]
        how = ["Beli di harga pasar." if t.market == "spot" else "Masuk di harga pasar, tanpa leverage (1x)."]
    if t.stop is not None:
        rows.append(("Stop", price_text(t.stop), pct(t.stop, t.price)))
    if term == "trend":
        lost = t.share * t.stop_distance * 100
        how.append(f"Kalau kena stop, ruginya sekitar <b>{lost:.1f}% modal</b>. Tidak ada target.")
    rows += [(f"TP{n}", price_text(x), pct(x, t.price)) for n, x in enumerate(t.targets, 1)]
    if t.targets:
        how.append(shares(dr.TREND_PLAN, _sell(t)))
    if close_by is not None:
        end = [f"Ditutup paling lambat {layout.clock(close_by)}."]
    elif term == "trend":
        end = [
            f"Ditutup saat dua dari tiga rata-rata harian ({_averages(t.mode)} hari) sudah balik arah.",
            "Dicek tiap hari jam 07:00 WIB, nanti kamu dikabari. Trade yang untung biasanya jalan berminggu-"
            "minggu, jadi jangan buru-buru ditutup.",
        ]
    else:
        end = [
            "Dijual saat trend-nya patah, atau saat BTC turun ke bawah rata-rata 200 harinya.",
            "Dicek tiap hari jam 07:00 WIB, nanti kamu dikabari.",
        ]
    return layout.message(
        _title(t, term, f" Ukuran {t.share * 100:.0f}% modal akun PAPER."),
        "\n".join([layout.levels(rows), *how]),
        layout.section("Potensi", *potential_lines(t.potential)),
        layout.section("Belum lolos uji histori", f"{UNPROVEN} Yang untung {won * 100:.0f} dari 100 trade.")
        if won is not None
        else "",
        layout.section("Sampai kapan", *end),
        layout.small(NOTHING),
    )


def _trial_signal(t: ModeTrade, term: str, close_by: datetime | None, usual: float | None) -> str:
    """Says what is being recorded, not what to do: the main mode leaves this trade out."""
    rows = [("Harga", price_text(t.price), "")]
    if t.stop is not None:
        rows.append(("Stop", price_text(t.stop), pct(t.stop, t.price)))
    rows += [(f"TP{n}", price_text(x), pct(x, t.price)) for n, x in enumerate(t.targets, 1)]
    how = "Mode utama tidak ambil ini, karena BTC di bawah rata-rata 200 harinya."
    if close_by is not None:
        how += f" Catatannya ditutup paling lambat {layout.clock(close_by)}."
    history = [f"Trade seperti ini di histori {usual_words(usual)}."] if usual is not None else []
    return layout.message(
        layout.title(layout.TRIAL, f"{_side(t)} {coin(t.symbol)}", _tag(t), f"{_where(t, term)}."),
        "\n".join([layout.levels(rows), how, *history]),
        layout.small(TRIAL_ONLY),
    )


def _percent_away(x: float, price: float) -> str:
    return f"{(x / price - 1) * 100:.1f}%"


def orders_text(
    orders: Sequence[ModeTrade],
    prices: Mapping[str, float],
    same: Container[str],
    gone: Sequence[str],
    *,
    strong: bool,
) -> str:
    """The morning's list. ``prices`` are the coins' prices now, ``same`` the coins whose order of yesterday
    still stands, ``gone`` those whose order has to be cancelled."""
    cancel = layout.section("Batalkan di Binance", f"{', '.join(coin(x) for x in gone)}.") if gone else ""
    if not orders:
        why = "tidak ada koin yang dekat level tembusnya" if strong else "pasarnya melemah"
        return layout.message(
            layout.title(layout.DO, "Batalkan order kemarin", LABEL, "Spot, jangka pendek."),
            f"Hari ini tidak ada order, karena {why}.",
            cancel,
            layout.small("Valtrixo tidak membatalkan apa pun di Binance."),
        )
    until = orders[0].order_until
    ends = f" Berlaku sampai {layout.clock(until)}." if until is not None else ""
    blocks = []
    for t in sorted(orders, key=lambda t: t.price / prices[t.symbol]):
        rows = [
            ("Pemicu", price_text(t.price), ""),
            ("Limit", price_text(rec.order_limit(t.price, t.atr)), ""),
        ]
        if t.stop is not None:
            rows.append(("Stop", price_text(t.stop), pct(t.stop, t.price)))
        rows += [(f"TP{n}", price_text(x), pct(x, t.price)) for n, x in enumerate(t.targets, 1)]
        note = f"naik {_percent_away(t.price, prices[t.symbol])} lagi, ukuran {t.share * 100:.0f}% modal"
        if t.symbol in same:
            note += ". Sama dengan kemarin, biarkan"
        blocks.append(f"<b>{coin(t.symbol)}</b>: {note}\n{layout.levels(rows)}")
    names = [coin(t.symbol) for t in orders]
    head = ", ".join(names) if len(names) <= 3 else f"{len(names)} koin"
    return layout.message(
        layout.title(layout.DO, f"Order pagi: {head}", LABEL, f"Spot, jangka pendek.{ends}"),
        "Di Binance Spot pilih Beli, jenis <b>Stop Limit</b>. Baru terbeli kalau harganya sampai di pemicu.",
        *blocks,
        cancel,
        "Begitu ada yang kena kamu dikabari, juga kalau kamu belum pasang. Stop dan TP dipasang setelah itu.",
        layout.small(NOTHING),
    )


def order_hit_text(
    t: ModeTrade, term: str, *, price: float | None, until: datetime, close_by: datetime
) -> str:
    """A morning order that was hit: what is left to do with it, and what to do without it."""
    entry = t.entry_price or t.price
    zone = dr.entry_zone(t.price, t.atr, 1)
    rows = [("Entry", price_text(entry), "")]
    if t.stop is not None:
        rows.append(("Stop", price_text(t.stop), pct(t.stop, entry)))
    rows += [(f"TP{n}", price_text(x), pct(x, entry)) for n, x in enumerate(t.targets, 1)]
    if price is not None and price > zone.high:
        late = (
            f"Harganya sudah {price_text(price)}, lewat dari batas {price_text(zone.high)}. Jangan dikejar."
        )
    else:
        now = f" Harga sekarang {price_text(price)}." if price is not None else ""
        late = (
            f"Masih boleh beli di {price_text(zone.low)} - {price_text(zone.high)}, paling lambat "
            f"{layout.clock(until)}. Makin cepat makin bagus.{now}"
        )
    return layout.message(
        layout.title(
            layout.BUY,
            f"BUY {coin(t.symbol)}, order pagi kena",
            _tag(t),
            f"{_where(t, term)}. Ukuran {t.share * 100:.0f}% modal akun PAPER.",
        ),
        "\n".join([layout.levels(rows), shares(dr.TREND_PLAN, _sell(t))]),
        layout.section("Sudah pasang order", "Cek sudah terisi, lalu pasang stop dan TP di atas."),
        layout.section("Belum pasang", late),
        layout.section("Potensi", *potential_lines(t.potential)),
        layout.section("Sampai kapan", f"Ditutup paling lambat {layout.clock(close_by)}."),
        layout.small(NOTHING),
    )


def same_text(t: ModeTrade, term: str) -> str:
    """The futures version of a Spot signal that was just sent."""
    if t.mode in mo.TRIALS:
        return layout.message(
            layout.title(layout.TRIAL, f"{_side(t)} {coin(t.symbol)}", _tag(t), f"{_where(t, term)}."),
            "Sama dengan BUY Spot dari uji ini yang sedang jalan, dicatat sendiri.",
            layout.small(TRIAL_ONLY),
        )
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
        layout.title(layout.OFF, f"{_side(t)} {coin(t.symbol)} batal", _tag(t), _where(t, term)), why
    )


def target_text(t: ModeTrade, term: str, label: str) -> str:
    n = int(label[2:])
    target = t.targets[n - 1] if n <= len(t.targets) else None
    part = dr.TREND_PLAN.take_profits[n - 1].fraction * 100
    rest = "stop sisanya dipindah ke harga entry" if n == 1 else "sisanya ikut trailing stop"
    return layout.message(
        layout.title(layout.GOOD, f"{coin(t.symbol)}: TP{n} tercapai", _tag(t), _where(t, term)),
        (f"Harga {price_text(target)}. " if target else "") + f"{_sell(t)} {part:g}%, {rest}.",
    )


def closed_text(t: ModeTrade, term: str) -> str:
    result = _pct((t.result or 0) * 100, 1)
    sign = layout.OFF if result == "0%" else layout.GOOD if (t.result or 0) > 0 else layout.BAD
    return layout.message(
        layout.title(sign, f"{_sell(t).upper()} {coin(t.symbol)}, hasil {result}", _tag(t), _where(t, term)),
        f"Harga {price_text(t.exit_price or 0)}. Alasannya: "
        f"{REASONS.get(t.exit_reason or '', 'semua target tercapai')}.",
        layout.small(f"Hasil setelah biaya, ukuran {t.share * 100:.0f}% modal akun PAPER."),
    )


def _averages(mode: str) -> str:
    *first, last = (str(n) for n in mo.rule_of(mode).days)
    return f"{', '.join(first)} dan {last}"


def trend_start_text(tested: Mapping[str, Any], late: Sequence[tuple[str, str, int]] = ()) -> str:
    """The BTC and ETH mode starts. ``tested`` is its history test; ``late`` the coins whose trend is too old
    to join: symbol, side and days."""
    account, win = tested.get("account") or {}, tested.get("win_rate")
    history = []
    if account and win is not None:
        history = [
            f"Di histori: {_pct(account['yearly_pct'])} per tahun sebelum pajak, penurunan terdalam "
            f"{account['max_drawdown_pct']:.0f}%, {win * 100:.0f} dari 100 trade untung. Bukan jaminan."
        ]
    return layout.message(
        layout.title(layout.TRIAL, "BTC dan ETH ikut uji coba", LABEL, "Futures 1x, LONG atau SHORT."),
        "Tiap hari jam 07:00 WIB dicek arahnya: LONG kalau harga di atas rata-rata 20, 50 dan 100 harinya, "
        "SHORT kalau di bawah ketiganya. Di antaranya tunggu.",
        "Mode ini tetap jalan walau pasar lagi turun. Sinyalnya jarang, sekitar 14 kali setahun.",
        *[
            f"{coin(symbol)} sudah {side.upper()} sejak {days} hari lalu. Itu dilewati, karena mode ini cuma "
            "masuk di awal trend."
            for symbol, side, days in late
        ],
        *history,
        f"<b>Belum lolos uji histori.</b> {UNPROVEN} Selama begitu, syarat uang asli belum terpenuhi."
        if mo.missed(tested)
        else "",
        layout.small(NOTHING),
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
        "Mode yang cuma beli berhenti membuka trade baru, dan trade jangka panjang yang masih jalan dijual. "
        "LONG/SHORT di BTC dan ETH tetap jalan.",
    )


def joined_text(name: str, replaces: str | None = None, *, orders: bool = False) -> str:
    """``replaces`` names the version that stops: "harian" or "per jam"."""
    more = f" Versi {replaces}nya tidak membuka trade baru lagi." if replaces else ""
    if orders:
        more += (
            "\n\nTiap pagi jam 07:00 WIB kamu dapat daftar order yang bisa dipasang duluan di Binance. Kalau "
            "lupa pasang, tetap ada kabar begitu harganya kena."
        )
    return layout.message(
        layout.title(layout.TRIAL, "Mode baru ikut uji coba", LABEL, f"{name}."),
        f"Lolos uji histori dan ikut uji coba mulai sekarang.{more}",
    )


def trial_text(tested: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    """The first message of the trials that start: name and history test of each."""
    points = []
    for name, d in tested:
        average = d.get("average_pct")
        points.append(
            f"{name}: {d.get('trades', 0)} trade di histori, {usual_words(average)}"
            if average is not None
            else f"{name}: belum ada trade di histori"
        )
    return layout.message(
        layout.title(layout.TRIAL, "Uji tanpa filter BTC dimulai", LABEL),
        "Selama BTC di bawah rata-rata 200 harinya, mode utama diam. Trade yang ditahan itu sekarang dicatat "
        "sendiri, supaya kelihatan apakah filternya memang berguna.",
        layout.points(points),
        "Hasilnya tidak dihitung ke syarat uang asli, dan mode utama tidak berubah.",
        layout.small(TRIAL_ONLY),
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
