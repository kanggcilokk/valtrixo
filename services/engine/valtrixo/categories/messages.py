"""Telegram messages of the signal categories. Every one has to be enough to decide on without the dashboard,
and says that an OPPORTUNITY is not proven. No number is a chance of winning."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from valtrixo.alerts import layout
from valtrixo.alerts.layout import esc
from valtrixo.categories.rules import EARNED, HIGH, OPPORTUNITY
from valtrixo.core.text import price_text
from valtrixo.decision.messages import coin, pct, shares
from valtrixo.signals.exits import ExitPlan

NAMES = {HIGH: "HIGH CONVICTION", OPPORTUNITY: "OPPORTUNITY"}
UNPROVEN = "belum terbukti"
REGIME = {
    "bullish": "naik",
    "bearish": "turun",
    "sideways": "datar",
    "high": "bergejolak",
    "normal": "volatilitas biasa",
    "low": "tenang",
}
MISSED = {
    "enough": "contohnya cukup",
    "double_cost": "tetap untung kalau biayanya dobel",
    "both_halves": "untung di dua paruh waktu",
    "better_than_random": "lebih baik dari masuk acak",
    "older_years": "untung juga di 2020 sampai 2023",
    "not_luck": "bukan kebetulan, walau yang diuji banyak",
}
VERDICT = {
    "passed": "Lolos semua syarat.",
    "failed": "Belum meyakinkan.",
    "few": "Contohnya masih sedikit.",
}
ENDS = {
    "stop": "kena stop loss",
    "breakeven": "kena stop di harga entry",
    "trail": "kena trailing stop",
    "time": "sudah batas waktunya",
    "gone": "koinnya berhenti diperdagangkan",
}
CANCELLED = {
    "zone": "Harga tidak masuk zona entry sampai batas waktunya.",
    "invalid": "Harga menyentuh stop sebelum entry.",
    "no_data": "Datanya hilang, jadi hasilnya tidak bisa dihitung.",
}
ORDERS = "Valtrixo tidak memasang order apa pun."
NOT_YET = f"Belum terbukti untung. Jangan pakai uang asli. {ORDERS}"
NO_PROMISE = f"Lolos semua syarat uji dan PAPER, tapi bukan jaminan untung. {ORDERS}"


@dataclass(frozen=True, slots=True)
class Card:
    """One setup as it is told."""

    category: str
    symbol: str
    market: str
    side: str  # long or short
    strategy_name: str
    rules: Sequence[str]
    trend: str
    volatility: str
    price: float
    zone: tuple[float, float]
    stop: float
    targets: Sequence[float]
    plan: ExitPlan | None  # None: a daily rule, which has a stop and closes when its trend breaks
    until: datetime | None  # entry
    close_by: datetime | None
    evidence: Mapping[str, Any]  # ``Proof.to_dict()``, and what is still missing
    sizing: Mapping[str, Any]
    capital: Decimal
    risk: Sequence[str] = field(default_factory=tuple)  # the Risk Engine's lines
    from_paper: bool = False  # the owner has had the PAPER message of this very trade

    @property
    def word(self) -> str:
        return "BUY" if self.market == "spot" else self.side.upper()


def market_words(trend: str, volatility: str) -> str:
    """ "Pasar turun dan bergejolak"."""
    return f"Pasar {REGIME[trend]} dan {REGIME[volatility]}"


def _sign(side: str) -> str:
    return layout.BUY if side == "long" else layout.SHORT


def _where(market: str) -> str:
    return "Spot" if market == "spot" else "Futures"


def _verb(market: str) -> str:
    return "Jual" if market == "spot" else "Tutup"


def _levels(c: Card) -> str:
    rows = [
        ("Entry", f"{price_text(c.zone[0])} - {price_text(c.zone[1])}", "")
        if c.plan is not None
        else ("Harga", price_text(c.price), ""),
        ("Stop", price_text(c.stop), pct(c.stop, c.price)),
        *((f"TP{n}", price_text(x), pct(x, c.price)) for n, x in enumerate(c.targets, 1)),
    ]
    return layout.levels(rows)


def _share(amount: str | None, capital: Decimal) -> str:
    if amount is None or capital <= 0:
        return ""
    return f" ({Decimal(amount) / capital * 100:.1f}% modal)"


def size_lines(c: Card) -> list[str]:
    s = c.sizing
    amount = f"{s['quantity']} {coin(c.symbol)}, sekitar {Decimal(s['notional']):.2f} USDT"
    if c.market == "futures":
        first = (
            f"{amount}. Leverage {s['leverage']}x isolated, margin {Decimal(s['margin']):.2f} USDT"
            f"{_share(s['margin'], c.capital)}."
        )
    else:
        first = f"{amount}{_share(s['notional'], c.capital)}."
    lost = (
        f"Kalau kena stop, ruginya {Decimal(s['risk_amount']):.2f} USDT{_share(s['risk_amount'], c.capital)}."
    )
    return [first, lost]


def evidence_lines(e: Mapping[str, Any]) -> list[str]:
    """How the strategy did in the past in the two kinds of market that it is now, the better one first."""
    lines = []
    for cell in sorted(e["cells"], key=lambda c: (c["verdict"] in EARNED, c["low_r"] or 0.0), reverse=True):
        won = f"{cell['win_rate'] * 100:.0f} dari 100 untung, " if cell["win_rate"] is not None else ""
        average = f"rata-rata {cell['mean_r']:+.2f}R"
        if cell["verdict"] == "candidate":
            still = f"Belum lolos: {'; '.join(MISSED[m] for m in cell['missed'])}."
        else:
            still = VERDICT[cell["verdict"]]
        market = REGIME[cell["regime"]]
        lines.append(f"<b>Pasar {market}</b>: {cell['trades']:,} trade, {won}{average}. {still}")
    if "paper" in e.get("missing", ()):
        lines.append("Uji historinya lolos, tapi syarat PAPER buat uang asli belum.")
    return lines


def new_text(c: Card) -> str:
    """A new HIGH CONVICTION or OPPORTUNITY."""
    high = c.category == HIGH
    how, end = [], "Ditutup saat trend-nya patah atau stop-nya kena, sama seperti di pesan PAPER-nya."
    if c.plan is not None and c.until is not None and c.close_by is not None:
        how = [
            f"Masuk paling lambat {layout.clock(c.until)}. Lewat itu jangan dikejar.",
            shares(c.plan, _verb(c.market)),
            "Batal kalau harga kena stop sebelum masuk.",
        ]
        end = (
            f"Ditutup paling lambat {layout.clock(c.close_by)}. Kalau TP atau stop kena, kamu dikabari "
            "paling lama sekitar satu jam setelahnya."
        )
    return layout.message(
        layout.title(
            _sign(c.side),
            f"{NAMES[c.category]}: {c.word} {coin(c.symbol)}",
            "" if high else UNPROVEN,
            f"{_where(c.market)}, {esc(c.strategy_name)}. {market_words(c.trend, c.volatility)}.",
        ),
        "Ini sinyal PAPER yang tadi. Sekarang naik kategori." if c.from_paper else "",
        "\n".join([_levels(c), *(x for x in how if x)]),
        layout.section("Ukuran", *size_lines(c)),
        layout.section("Hasilnya di histori", *evidence_lines(c.evidence)),
        layout.section("Risk Engine", *map(esc, c.risk)),
        layout.section("Sampai kapan", end),
        layout.fold("\n".join(["Syarat strateginya, semuanya terpenuhi:", *(f"• {esc(r)}" for r in c.rules)]))
        if c.rules
        else "",
        layout.small("R itu besarnya risikomu per trade. " + (NO_PROMISE if high else NOT_YET)),
    )


def group_text(cards: Sequence[Card]) -> str:
    """More than a few in the same direction at once: one message, because it is one bet."""
    first = cards[0]
    lost = sum((Decimal(c.sizing["risk_amount"]) for c in cards), Decimal(0))
    blocks = []
    for c in cards:
        assert c.until is not None and c.close_by is not None
        blocks.append(
            f"<b>{coin(c.symbol)}</b>, {_where(c.market)}, {esc(c.strategy_name)}\n{_levels(c)}\n"
            f"{size_lines(c)[0]}\nMasuk paling lambat {layout.clock(c.until)}, ditutup paling lambat "
            f"{layout.clock(c.close_by)}."
        )
    return layout.message(
        layout.title(
            _sign(first.side),
            f"{NAMES[OPPORTUNITY]}: {len(cards)} {first.side.upper()} sekaligus",
            UNPROVEN,
            f"{market_words(first.trend, first.volatility)}.",
        ),
        f"<b>Semuanya searah, jadi risikonya menumpuk.</b> Kalau semua kena stop, ruginya {lost:.2f} USDT"
        f"{_share(str(lost), first.capital)}.",
        *blocks,
        layout.small(NOT_YET),
    )


# -------------------------------------------------------------------------------------- what happened since
def _follow(sign: str, what: str, category: str, market: str, strategy_name: str) -> str:
    return layout.title(sign, what, NAMES[category], f"{_where(market)}, {esc(strategy_name)}")


def entry_text(
    category: str, symbol: str, market: str, side: str, name: str, price: float, stop: float
) -> str:
    word = "BUY" if market == "spot" else side.upper()
    return layout.message(
        _follow(_sign(side), f"{word} {coin(symbol)}: entry kena", category, market, name),
        f"Harga masuk zona entry di {price_text(price)}. Stop {price_text(stop)}.",
    )


def target_text(
    category: str, symbol: str, market: str, name: str, plan: ExitPlan, label: str, price: float | None
) -> str:
    n = int(label[2:])
    part = plan.take_profits[n - 1].fraction * 100 if n <= len(plan.take_profits) else 0
    last = n >= len(plan.take_profits)
    rest = []
    if n == 1 and plan.breakeven_after_tp1:
        rest.append("stop sisanya dipindah ke harga entry")
    elif last and plan.trails:
        rest.append("sisanya ikut trailing stop")
    do = ", ".join([f"{_verb(market)} {part:g}%", *rest]) + "."
    at = f"Harga {price_text(price)}. " if price is not None else ""
    return layout.message(
        _follow(layout.GOOD, f"{coin(symbol)}: TP{n} tercapai", category, market, name), at + do
    )


def closed_text(
    category: str,
    symbol: str,
    market: str,
    name: str,
    *,
    price: float | None,
    reason: str | None,
    result: float,
    result_r: float | None,
    hits: Sequence[str],
) -> str:
    said = f"{result * 100:+.1f}%"
    flat = float(said[:-1]) == 0
    sign = layout.OFF if flat else layout.GOOD if result > 0 else layout.BAD
    reached = f" Sebelumnya {', '.join(h.upper() for h in hits)} tercapai." if hits else ""
    in_r = f" ({result_r:+.2f}R)" if result_r is not None else ""
    kind = "Harga keluar rata-rata" if hits else "Harga"
    at = f"{kind} {price_text(price)}. " if price is not None else ""
    why = "semua target tercapai" if (reason or "").startswith("tp") else ENDS.get(reason or "", "selesai")
    return layout.message(
        _follow(
            sign,
            f"{_verb(market).upper()} {coin(symbol)}, hasil {'0%' if flat else said}",
            category,
            market,
            name,
        ),
        f"{at}Alasannya: {why}.{reached}",
        layout.small(f"Hasil setelah biaya{in_r}, kalau diikuti dari awal."),
    )


def missed_text(category: str, symbol: str, market: str, side: str, name: str, reason: str | None) -> str:
    word = "BUY" if market == "spot" else side.upper()
    return layout.message(
        _follow(layout.OFF, f"{word} {coin(symbol)} batal", category, market, name),
        CANCELLED.get(reason or "", "Setup-nya tidak berlaku lagi."),
    )


def changed_text(
    category: str, symbol: str, market: str, side: str, name: str, *, why: str, entered: bool, to: str
) -> str:
    """The market or the weekly test changed, and the category with it."""
    word = "BUY" if market == "spot" else side.upper()
    if to == OPPORTUNITY:
        what, do = "turun jadi OPPORTUNITY", "Belum terbukti lagi, jadi jangan tambah posisi."
    elif entered:
        what = "tidak cocok lagi dengan pasar"
        do = "Stop dan target yang sudah dipasang tetap berlaku. Jangan tambah posisi."
    else:
        what, do = "batal", "Jangan masuk lagi."
    return layout.message(
        _follow(layout.OFF, f"{word} {coin(symbol)}: {what}", category, market, name), f"{esc(why)} {do}"
    )


# ------------------------------------------------------------------------------------------------ watchlist
@dataclass(frozen=True, slots=True)
class Line:
    symbol: str
    market: str
    side: str
    timeframe: str
    level: float
    up: bool  # the price has to rise to the level
    away_pct: float


SHOWN = 15


def watch_text(lines: Sequence[Line], at: datetime) -> str:
    """Setups that lack only the price, at 07:00 and 19:00 WIB."""
    rows = [
        (
            f"{'BUY' if x.market == 'spot' else x.side.upper()} {x.symbol.removesuffix('USDT')}",
            f"{'>' if x.up else '<'} {price_text(x.level)}",
            f"{x.away_pct:.1f}%",
            x.timeframe.upper(),
        )
        for x in sorted(lines, key=lambda x: x.away_pct)[:SHOWN]
    ]
    more = f"Dan {len(lines) - SHOWN} lagi yang lebih jauh." if len(lines) > SHOWN else ""
    return layout.message(
        layout.title(layout.NOTED, f"WATCHLIST: {len(lines)} koin", under=f"{layout.clock(at)}"),
        "Belum ada entry, cuma dipantau. Setup-nya lengkap kalau candle-nya tutup lewat harga pemicu ini.",
        layout.table(rows),
        more,
        layout.small("Koin, harga pemicu, jaraknya dari harga sekarang, dan candle yang dipakai."),
    )
