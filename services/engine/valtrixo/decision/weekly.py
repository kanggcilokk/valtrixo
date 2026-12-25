"""The weekly recap on Telegram: what is left to do, the market, the PAPER trades and the portfolio.

A week runs from Monday 00:00 UTC (07:00 WIB) to the next, like Binance's weekly candle, so both ends fall
on a daily close. The recap goes out half an hour after that, when all candles are in, and at most a day and
a half later when the server was off. It only reads; nothing depends on it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.alerts import layout
from valtrixo.categories import recap
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.text import price_text
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime
from valtrixo.db import decision_repo as drepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import Asset, MarketCandle, ModeTrade, NotificationLog, TradingJournal
from valtrixo.decision import modes as mo
from valtrixo.decision import ready as rd
from valtrixo.decision.messages import DECISION_WORDS, coin
from valtrixo.decision.paper_messages import market_words
from valtrixo.decision.paper_service import PAPER_GROUPS
from valtrixo.decision.progress import Progress, progress, trials
from valtrixo.forecast.history import BTC
from valtrixo.portfolio.ledger import QUOTE, Kind, LedgerState, Tx, replay
from valtrixo.signals.bars import Bars

log = logging.getLogger("valtrixo.decision.weekly")
WEEK_MS = 7 * DAY_MS
SETTLE_MS = 30 * MINUTE_MS
LATEST_MS = 36 * HOUR_MS
SHOWN = 5  # coins listed by name
NAMES = {
    "futures_trend": "BTC dan ETH",
    "spot_orders": "Spot pendek",
    "spot_hours": "Spot pendek",
    "spot_days": "Spot pendek",
    "futures_hours_long": "LONG",
    "futures_days_long": "LONG",
    "spot_weeks": "Spot panjang",
    "futures_hours_fade": "SHORT",
    "futures_days_fade": "SHORT",
    "spot_hours_weak": "Spot pendek",
    "futures_hours_long_weak": "LONG",
}


def monday(at: int) -> int:
    """The newest Monday 00:00 UTC at or before ``at``."""
    day = at // DAY_MS
    return (day - (day + 3) % 7) * DAY_MS  # day 0 was a Thursday


@dataclass(frozen=True, slots=True)
class Money:
    """The Spot portfolio at both ends of the week, at the prices of those moments."""

    total: float | None  # None while a price is missing
    gain: float | None = None  # without what was deposited or withdrawn
    gain_pct: float | None = None
    coins_only: bool = False  # the recorded USDT balance is below zero: a deposit is missing
    moves: list[tuple[str, float]] = field(default_factory=list)  # price change of what is held, best first
    missing: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Row:
    """One mode since it started."""

    name: str
    passed: bool
    trades: int = 0
    return_pct: float = 0.0
    days: int = 0
    ready: bool = False
    unproven: bool = False  # it runs without having passed its test


@dataclass(frozen=True, slots=True)
class Week:
    start: datetime
    end: datetime
    todo: list[str] = field(default_factory=list)
    btc: tuple[float, float | None] | None = None  # price, change in the week
    market: dict[str, Any] | None = None  # ``modes.market_now``
    modes: list[Row] | None = None  # None: PAPER is switched off
    opened: int = 0
    ended: list[float] = field(default_factory=list)  # results in percent
    running: int = 0
    money: Money | None = None  # None: no transactions
    closed: list[float] = field(default_factory=list)  # USDT, the owner's own trades in the journal
    open: int = 0
    trials: list[Row] = field(default_factory=list)  # without the market filter; those that have started
    found: list[str] = field(default_factory=list)  # setups by category; empty while that is switched off


# ------------------------------------------------------------------------------------------------ words
def _signed(x: float, digits: int = 1, unit: str = "%") -> str:
    text = f"{x:+,.{digits}f}"
    return ("0" if float(text.replace(",", "")) == 0 else text) + unit


def _dates(w: Week) -> str:
    """The days it covers: "21 sampai 27 Des 2026". Both ends are 07:00 WIB, the last one not included."""
    first, last = w.start.date(), (w.end - timedelta(days=1)).date()
    month = "" if first.month == last.month else f" {layout.MONTHS[first.month - 1]}"
    return f"{first.day}{month} sampai {last.day} {layout.MONTHS[last.month - 1]} {last.year}"


def _market(w: Week) -> list[str]:
    lines = []
    if w.btc is not None:
        price, change = w.btc
        moved = f", <b>{_signed(change)}</b> dalam seminggu" if change is not None else ""
        lines.append(f"BTC {price_text(price)}{moved}.")
    if w.market is not None:
        words = market_words(w.market["strong"], w.market["distance_pct"]).removeprefix("BTC ")
        what = (
            "Mode boleh membuka trade baru."
            if w.market["strong"]
            else "Mode yang cuma beli tidak membuka trade baru dulu."
        )
        since = layout.day(ms_to_datetime(w.market["since"]))
        lines.append(f"{words[0].upper()}{words[1:]}, sejak {since}. {what}")
    return lines


def _paper(w: Week) -> list[str]:
    if not (w.opened or w.ended or w.running):
        if w.market is not None and not w.market["strong"]:
            return ["Tidak ada. Wajar, mode yang cuma beli diam selama BTC di bawah rata-rata 200 harinya."]
        return ["Tidak ada setup yang memenuhi syarat."]
    average = sum(w.ended) / len(w.ended) if w.ended else 0.0
    ended = f"{len(w.ended)} selesai" + (f" (rata-rata <b>{_signed(average)}</b>)" if w.ended else "")
    return [f"{w.opened} dibuka, {ended}, {w.running} masih jalan."]


def _since(rows: Sequence[Row]) -> str:
    """Every mode since the start, with how far it is from what real money asks for."""
    cells: list[Sequence[str]] = [("", "Trade", "Hasil")]
    for r in rows:
        if r.passed:
            cells.append((r.name, f"{r.trades}/{rd.MIN_TRADES}", _signed(r.return_pct)))
        else:
            cells.append((r.name, "belum lolos uji"))
    going = [r for r in rows if r.passed]
    lines = [layout.table(cells)]
    if not going:
        return layout.section("Sejak uji coba dimulai", "Belum ada mode yang lolos uji histori.")
    days = sorted({min(r.days, rd.MIN_DAYS) for r in going})
    seen = f"{days[0]}" if len(days) == 1 else f"{days[0]} sampai {days[-1]}"
    lines.append(f"Hari yang terhitung: {seen} dari {rd.MIN_DAYS}.")
    lines += [f"{r.name} belum lolos uji histori, jadi cuma buat dinilai." for r in going if r.unproven]
    done = [r.name for r in going if r.ready]
    if done:
        lines.append(f"<b>{', '.join(done)}</b> sudah memenuhi semua syarat uang asli. Cek Ringkasan dulu.")
    else:
        lines.append("Belum ada yang memenuhi semua syarat uang asli.")
    return layout.section("Sejak uji coba dimulai", *lines)


def _trials(rows: Sequence[Row]) -> str:
    cells: list[Sequence[str]] = [("", "Trade", "Hasil")]
    cells += [(r.name, f"{r.trades}", _signed(r.return_pct)) for r in rows]
    return layout.section(
        "Uji tanpa filter BTC", layout.table(cells), "Buat dilihat saja, tidak dihitung ke syarat uang asli."
    )


def _money(m: Money) -> str:
    lines = []
    if m.total is None:
        lines.append(f"Harga {', '.join(m.missing[:SHOWN])} belum ada, jadi nilainya belum bisa dihitung.")
    else:
        lines.append(f"{'Nilai koin' if m.coins_only else 'Nilai'} <b>{m.total:,.2f} USDT</b>")
        if m.gain is not None:
            part = f" ({_signed(m.gain_pct)})" if m.gain_pct is not None else ""
            lines.append(f"Minggu ini {_signed(m.gain, 2, ' USDT')}{part}, di luar deposit dan withdraw")
    moves = m.moves
    if len(moves) > SHOWN:
        moves = [*moves[:3], *moves[-2:]]
    if moves:
        lines.append(layout.table([(name, _signed(x)) for name, x in moves]))
    return layout.section("Portfolio Spot", *lines)


def _journal(w: Week) -> str:
    if not w.closed and not w.open:
        return ""
    total = f", hasil <b>{_signed(sum(w.closed), 2, ' USDT')}</b>" if w.closed else ""
    return layout.section("Jurnal", f"{len(w.closed)} trade ditutup{total}. {w.open} masih terbuka.")


def text(w: Week) -> str:
    return layout.message(
        layout.title(layout.WEEK, "Rekap mingguan", under=_dates(w)),
        layout.section("Perlu kamu kerjakan", *(w.todo or ["Tidak ada."])),
        layout.section("Pasar", *_market(w)),
        layout.section("Trade PAPER minggu ini", *_paper(w)) if w.modes is not None else "",
        layout.section("Setup yang ditemukan", *w.found),
        _since(w.modes) if w.modes else "",
        _trials(w.trials) if w.trials else "",
        _money(w.money) if w.money is not None else "",
        _journal(w),
        layout.small("PAPER artinya uji coba tanpa uang asli.") if w.modes is not None else "",
    )


# ---------------------------------------------------------------------------------------------- figures
def held(state: LedgerState) -> dict[str, float]:
    return {a: float(h.quantity) for a, h in state.holdings.items() if h.quantity > 0}


def worth(state: LedgerState, prices: dict[str, float]) -> float | None:
    """Coins at ``prices`` plus the USDT balance; None when a price is missing."""
    coins = held(state)
    if any(a not in prices for a in coins):
        return None
    return sum(q * prices[a] for a, q in coins.items()) + float(state.usdt_balance)


def money(txs: Sequence[Tx], start: datetime, end: datetime, prices: tuple[dict[str, float], ...]) -> Money:
    """``prices`` are the closes at ``start`` and at ``end``, by coin."""
    first, last = (replay((t for t in txs if t.executed_at <= at), strict=False) for at in (start, end))
    then, now = prices
    after = worth(last, now)
    moves = [(a, (now[a] / then[a] - 1) * 100) for a in held(last) if a in now and then.get(a)]
    moves.sort(key=lambda x: -x[1])
    if after is None:
        return Money(None, moves=moves, missing=sorted(a for a in held(last) if a not in now))
    coins_only = last.usdt_balance < 0
    total = after - float(last.usdt_balance) if coins_only else after
    before = worth(first, then)
    if before is None:
        return Money(total, coins_only=coins_only, moves=moves)
    added = sum(
        (t.quantity if t.kind is Kind.DEPOSIT else -t.quantity)
        for t in txs
        if start < t.executed_at <= end and t.kind in (Kind.DEPOSIT, Kind.WITHDRAW)
    )
    gain = after - before - float(added or Decimal(0))
    share = None
    if before > 0 and not coins_only and first.usdt_balance >= 0:
        share = gain / before * 100
    return Money(total, gain, share, coins_only, moves)


def _row(p: Progress) -> Row:
    days = next((x.have for x in p.needs if x.code == "days"), 0) or 0
    return Row(
        NAMES[p.mode.key],
        p.active,
        p.results.closed,
        p.results.return_pct,
        int(days),
        p.ready and p.active,
        p.active and not p.passed,
    )


async def _closes(session: AsyncSession, symbols: Sequence[str], at: datetime) -> dict[str, float]:
    """The daily close at ``at``, by coin."""
    q = (
        select(Asset.symbol, MarketCandle.close)
        .join(MarketCandle, MarketCandle.asset_id == Asset.id)
        .where(
            Asset.symbol.in_(symbols),
            MarketCandle.timeframe == Timeframe.D1.value,
            MarketCandle.open_time == at - timedelta(days=1),
        )
    )
    return {s.removesuffix(QUOTE): float(c) for s, c in (await session.execute(q)).all()}


async def collect(session: AsyncSession, settings: Settings, end_ms: int) -> Week:
    """The seven days up to ``end_ms``, a midnight UTC."""
    start, end = ms_to_datetime(end_ms - WEEK_MS), ms_to_datetime(end_ms)
    w: dict[str, Any] = {"start": start, "end": end}

    w["todo"] = [
        f"{layout.DO} <b>{DECISION_WORDS[d.decision]} {coin(d.symbol)}</b>"
        f" ({'Spot' if d.market == 'spot' else 'Futures'})"
        for d in await drepo.decisions(session)
        if d.kind in ("holding", "position") and not d.decision.startswith("HOLD")
    ]
    daily = await repo.get_closed_candles(
        session, BTC, Timeframe.D1, limit=mo.MARKET_DAYS + 100, end_ms=end_ms - DAY_MS
    )
    btc = Bars.from_candles(Timeframe.D1, daily)
    if len(btc) and int(btc.open_time[-1]) == end_ms - DAY_MS:
        before = float(btc.close[-8]) if len(btc) > 7 else None
        price = float(btc.close[-1])
        w["btc"] = (price, (price / before - 1) * 100 if before else None)
        w["market"] = mo.market_now(btc)

    if settings.modes_paper_enabled:
        found = await progress(session, settings, end)
        trades: list[ModeTrade] = [t for p in found for t in p.trades if t.taken and not t.only_order]
        w["modes"] = [
            _row(next((p for p in group if p.active), group[0]))
            for keys in PAPER_GROUPS
            if (group := [p for p in found if p.mode.key in keys])
        ]
        w["trials"] = [
            _row(p) for p in await trials(session, settings, end) if p.state is not None or p.trades
        ]
        w["opened"] = sum(t.state != "missed" and start < t.signal_at <= end for t in trades)
        w["ended"] = [
            t.result * 100
            for t in trades
            if t.state == "closed"
            and t.result is not None
            and t.exit_at is not None
            and start < t.exit_at <= end
        ]
        w["running"] = sum(t.state in ("waiting", "open") for t in trades)

    w["found"] = await recap.lines(session, start, end)

    txs = [prepo.to_tx(r) for r in await prepo.active_transactions(session)]
    if txs:
        symbols = sorted({f"{t.asset}{QUOTE}" for t in txs if t.asset != QUOTE})
        prices = (await _closes(session, symbols, start), await _closes(session, symbols, end))
        w["money"] = money(txs, start, end, prices)

    q = select(TradingJournal.exit_time, TradingJournal.realized_pnl).where(
        TradingJournal.is_paper.is_(False)
    )
    mine = (await session.execute(q)).all()
    w["closed"] = [float(pnl or 0) for at, pnl in mine if at is not None and start < at <= end]
    w["open"] = sum(at is None for at, _pnl in mine)
    return Week(**w)


class WeeklyRecap:
    """Runs in the signal engine's transaction, after everything else."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def run(self, session: AsyncSession, now: int) -> bool:
        """Queue the recap of the week that has just ended, once. An error in it undoes nothing else."""
        end = monday(now)
        if not SETTLE_MS <= now - end <= LATEST_MS:
            return False
        fingerprint = f"weekly:{ms_to_datetime(end):%Y-%m-%d}"
        there = select(NotificationLog.id).where(NotificationLog.fingerprint == fingerprint)
        if (await session.execute(there)).scalar_one_or_none() is not None:
            return False
        try:
            async with session.begin_nested():
                body = text(await collect(session, self.settings, end))
                return await drepo.queue_message(session, fingerprint, "weekly", body)
        except Exception as exc:
            log.exception("weekly.failed", extra=ctx(error=type(exc).__name__))
            return False
