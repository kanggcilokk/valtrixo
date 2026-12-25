"""The Risk Engine: holds back live signals that no longer fit the owner's limits (docs/RISK_MANAGEMENT.md).

It stands between a live signal and its message. The signal itself is made, written down and followed to its
end exactly as without it, PAPER trade included; only the owner is not told to enter. Why it was held back is
kept with the signal (``signals.sizing -> risk_engine``), so that its outcome can be judged later.

Live signals are the rows of ``signals``: those of strategies the owner switched on and of the decision
engine. The PAPER trades of the trading modes (``decision.paper_service``) never come here.

It only reads the journal and the Portfolio. An error in here never undoes the worker's step: the signal is
held back and says so.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import Timeframe, ms_to_datetime
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    Asset,
    LiveStrategy,
    PortfolioTransaction,
    RiskSettings,
    Signal,
    TradingJournal,
)
from valtrixo.decision.modes import term_of
from valtrixo.portfolio.ledger import QUOTE, replay
from valtrixo.portfolio.lots import Coin, split
from valtrixo.risk import limits as rl
from valtrixo.risk.sizing import CostModel

if TYPE_CHECKING:
    from valtrixo.paper.live import _Run

log = logging.getLogger("valtrixo.risk.engine")
KEY = "risk_engine"  # in ``signals.sizing``
ENTRY_WINDOW = timedelta(hours=4)  # as long as a signal may be entered; then only what was recorded counts
EARLY = timedelta(minutes=5)  # clocks differ
PRICE_AGE = timedelta(hours=2)
RUNNING = ("PENDING_ENTRY", "ACTIVE", "TRIGGERED", "TP1", "TP2", "TP3")
FAILED = "Risk Engine gagal menghitung batas risikonya, jadi sinyal ini ditahan."


def verdict_of(signal: Signal) -> dict[str, Any] | None:
    """What the Risk Engine said of a signal; None when it did not look at it."""
    found = (signal.sizing or {}).get(KEY)
    return found if isinstance(found, dict) else None


def is_held(signal: Signal) -> bool:
    return bool((verdict_of(signal) or {}).get("held"))


def held_words(signal: Signal) -> str:
    said = " ".join(r["text"] for r in (verdict_of(signal) or {}).get("reasons", []))
    return f"Ditahan Risk Engine. {said}".strip()


def note(signal: Signal) -> list[str]:
    """What the message of a signal that may go out says about the limits."""
    v = verdict_of(signal)
    if v is None or v.get("held") or v.get("after_pct") is None:
        return []
    return [
        f"Total risiko {signal.side.upper()} jadi {v['after_pct']}% modal, batasnya {v['limit_pct']}%.",
        *v.get("warnings", [])[:3],
    ]


# ---------------------------------------------------------------------------------------------- the book
def limits_of(settings: Settings, risk: RiskSettings) -> rl.Limits:
    return rl.Limits(
        capital=risk.trading_capital,
        direction_pct=Decimal(str(settings.risk_direction_limit_pct)),
        daily_loss_pct=risk.daily_loss_limit_pct,
        exposure_pct=risk.max_portfolio_exposure_pct,
    )


async def load_book(
    session: AsyncSession, settings: Settings, now: datetime, *, skip: int | None = None
) -> rl.Book:
    """The owner's money now. ``skip`` is the signal that is being judged."""
    risk = await trepo.active_risk_settings(session)
    state, _ = await trepo.portfolio_state(session, now)
    book = rl.Book(limits_of(settings, risk), realized_today=state.realized_pnl_today)
    spot = CostModel.from_settings(risk.fee_rate_pct, risk.slippage_bps, None).per_fill
    futures = CostModel.from_settings(risk.futures_fee_rate_pct, risk.slippage_bps, None).per_fill
    coins = await _portfolio(session, book, spot, now)
    await _journal(session, book, {"spot": spot, "futures": futures}, coins, now)
    await _sent(session, book, settings, now, skip)
    if (warning := rl.open_loss_warning(book)) is not None:
        book.warnings.insert(0, warning)
    return book


async def _portfolio(session: AsyncSession, book: rl.Book, cost: Decimal, now: datetime) -> set[str]:
    """Adds the coins that are held, and returns the pairs that count as short-term positions."""
    rows = await prepo.active_transactions(session)
    state = replay([prepo.to_tx(r) for r in rows], strict=False)
    held = {a: h for a, h in state.holdings.items() if h.quantity > 0 and a != QUOTE}
    if not held:
        return set()
    parts = split(((prepo.to_tx(r), r.mode_trade_id) for r in rows), strict=False)
    trades = await mrepo.by_id(session, {x.trade_id for c in parts.values() for x in c.open_lots})
    known = await prepo.assets(session)
    closes = await prepo.latest_closes(session, [f"{a}{QUOTE}" for a in held])
    found: set[str] = set()
    for coin, h in sorted(held.items()):
        symbol, info = f"{coin}{QUOTE}", known.get(coin)
        close, at = closes.get(symbol, (None, now))
        price = close if close is not None and now - at <= PRICE_AGE else None
        average = h.avg_cost if h.avg_cost else price
        if average is None or h.quantity * (price or average) < rl.SMALL:
            continue
        purpose = info.purpose if info else None
        stop = info.invalidation_price if info else None
        # of a coin for the long term, what was bought for a short-term signal is for the short term
        lots = [x for x in parts.get(coin, Coin()).open_lots if term_of(trades[x.trade_id].mode) == "days"]
        long_term = purpose in ("long", "keep")
        short = min(h.quantity, sum((x.left for x in lots), rl.ZERO)) if long_term else h.quantity
        if rest := h.quantity - short:
            value = rest * (price or average)
            book.positions.append(
                rl.Position("portfolio", symbol, "spot", "long", value, None, long_term=True)
            )
        if short * (price or average) < rl.SMALL:
            continue
        found.add(symbol)
        entry = average
        if long_term:
            entry = sum((x.left * x.entry for x in lots), rl.ZERO) / sum((x.left for x in lots), rl.ZERO)
        lost = None
        if stop is not None:
            level = rl.worst("long", stop, price)
            lost = rl.loss_at("long", entry, level, short, cost, None if long_term else rl.ZERO)
            if price is not None and price < stop:
                book.warnings.append(f"Harga {coin} sudah di bawah harga invalidasinya di Portfolio.")
        else:
            book.warnings.append(
                f"{coin} di Portfolio belum punya harga invalidasi, jadi risikonya belum ikut dihitung."
            )
        if purpose is None:
            book.warnings.append(f"{coin} belum dipilih tujuannya di Portfolio, jadi dihitung jangka pendek.")
        value = short * (price or average)
        book.positions.append(rl.Position("portfolio", symbol, "spot", "long", value, lost))
    return found


async def _journal(
    session: AsyncSession, book: rl.Book, costs: dict[str, Decimal], coins: set[str], now: datetime
) -> None:
    q = (
        select(TradingJournal, Asset.symbol)
        .join(Asset, Asset.id == TradingJournal.asset_id)
        .where(TradingJournal.is_paper.is_(False), TradingJournal.exit_time.is_(None))
        .order_by(TradingJournal.id)
    )
    rows = [(e, s) for e, s in (await session.execute(q)).all()]
    closes = await prepo.latest_closes(session, [s for e, s in rows if e.market == "spot"])
    for e, symbol in rows:
        if e.market == "spot" and symbol in coins:
            name = symbol.removesuffix(QUOTE)
            book.warnings.append(
                f"{name} Spot tercatat di Jurnal dan Portfolio. Dihitung sekali, dari Portfolio."
            )
            continue
        side: rl.Side = "long" if e.side == "long" else "short"
        price: Decimal | None = None
        if e.market == "spot":
            close, at = closes.get(symbol, (None, now))
            price = close if close is not None and now - at <= PRICE_AGE else None
        else:
            newest = await frepo.closed_candles(session, symbol, Timeframe.M15, limit=1)
            if newest and now - ms_to_datetime(newest[-1].close_time) <= PRICE_AGE:
                price = newest[-1].close
        lost = None
        if e.stop_loss is not None:
            level = rl.worst(side, e.stop_loss, price)
            lost = rl.loss_at(side, e.entry_price, level, e.quantity, costs[e.market])
            if level != e.stop_loss:
                name = symbol.removesuffix(QUOTE)
                book.warnings.append(f"Harga {name} sudah lewat stop loss-nya di Jurnal.")
        s = 1 if side == "long" else -1
        book.positions.append(
            rl.Position(
                "journal",
                symbol,
                e.market,
                side,
                e.entry_price * e.quantity / (e.leverage or 1),
                lost,
                ref=e.id,
                open_pnl=s * (price - e.entry_price) * e.quantity - e.fees - e.funding if price else None,
            )
        )


async def _sent(
    session: AsyncSession, book: rl.Book, settings: Settings, now: datetime, skip: int | None
) -> None:
    """Live signals the owner was told of and may still enter. Several can come at once, long before any of
    them is in the journal. One that has been recorded counts there instead."""
    q = (
        select(Signal, Asset.symbol)
        .join(Asset, Asset.id == Signal.asset_id)
        .where(Signal.state.in_(RUNNING), Signal.data_as_of > now - ENTRY_WINDOW)
        .order_by(Signal.id)
    )
    rows = [(s, x) for s, x in (await session.execute(q)).all() if s.id != skip and not is_held(s)]
    if not rows:
        return
    alerts = {r.strategy_key: r.alerts for r in (await session.execute(select(LiveStrategy))).scalars().all()}
    for s, symbol in rows:
        said = verdict_of(s)
        if said is not None:
            told = bool(said.get("told"))
        elif s.source == "engine":
            told = settings.old_engine_messages_enabled
        else:
            told = alerts.get(s.setup_key.split(":")[0], False)
        if told and not await _recorded(session, s, symbol):
            risk, value = figures(s)
            if risk is not None and value is not None:
                side: rl.Side = "long" if s.side == "long" else "short"
                book.positions.append(rl.Position("signal", symbol, s.market, side, value, risk, ref=s.id))


async def _recorded(session: AsyncSession, s: Signal, symbol: str) -> bool:
    since = s.data_as_of - EARLY
    q = select(TradingJournal.id).where(
        TradingJournal.is_paper.is_(False),
        or_(
            TradingJournal.signal_id == s.id,
            (TradingJournal.asset_id == s.asset_id)
            & (TradingJournal.market == s.market)
            & (TradingJournal.side == s.side)
            & (TradingJournal.entry_time >= since),
        ),
    )
    if (await session.execute(q.limit(1))).first() is not None:
        return True
    if s.market != "spot":
        return False
    bought = select(PortfolioTransaction.id).where(
        PortfolioTransaction.status == "active",
        PortfolioTransaction.kind == "BUY",
        PortfolioTransaction.asset == symbol.removesuffix(QUOTE),
        PortfolioTransaction.executed_at >= since,
    )
    return (await session.execute(bought.limit(1))).first() is not None


def figures(signal: Signal) -> tuple[Decimal | None, Decimal | None]:
    """(what a signal's suggested size loses at its stop, what it ties up)."""
    s = signal.sizing or {}
    if not s.get("quantity") or Decimal(s["quantity"]) <= 0:
        return None, None
    value = s.get("margin") if signal.market == "futures" else s.get("notional")
    return Decimal(s["risk_amount"]), Decimal(value) if value is not None else None


# --------------------------------------------------------------------------------------------- the check
class RiskEngine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def holds(
        self, session: AsyncSession, run: _Run, signal: Signal, symbol: str, *, told: bool
    ) -> bool:
        """Judges a new live signal, writes the verdict with it, and returns whether it is held back.
        ``told``: whether the owner gets messages about signals like this. One without them takes nothing of
        the limits."""
        now = signal.data_as_of
        side: rl.Side = "long" if signal.side == "long" else "short"
        risk, value = figures(signal)
        if (signal.sizing or {}).get("nominal_capital"):
            risk = value = None  # sized on an example amount, not on the owner's money
        try:
            async with session.begin_nested():  # an error in here leaves the worker's step as it was
                if run.book is None:
                    run.book = await load_book(session, self.settings, now, skip=signal.id)
            book: rl.Book = run.book
            v = rl.judge(book, side, risk, value, " ".join((signal.sizing or {}).get("reasons") or []))
            reasons = [{"code": r.code, "text": r.text} for r in v.reasons]
            said: dict[str, Any] = {
                "before_pct": rl.plain(v.before_pct),
                "after_pct": rl.plain(v.after_pct) if v.after_pct is not None else None,
                "limit_pct": rl.plain(book.limits.direction_pct),
                "warnings": [*v.warnings, *book.warnings],
            }
        except Exception as exc:
            log.exception("risk_engine.failed", extra=ctx(symbol=symbol))
            run.summary.setdefault(KEY, {})["error"] = f"{type(exc).__name__}: {exc}"[:200]
            reasons, said = [{"code": "error", "text": FAILED}], {"warnings": []}
        held = bool(reasons)
        signal.sizing = (signal.sizing or {}) | {
            KEY: {"version": rl.VERSION, "held": held, "told": told and not held, "reasons": reasons} | said
        }
        if not held and told and risk is not None and value is not None:
            run.book.positions.append(
                rl.Position("signal", symbol, signal.market, side, value, risk, ref=signal.id)
            )
        counts = run.summary.setdefault(KEY, {})
        counts["checked"] = counts.get("checked", 0) + 1
        counts["held"] = counts.get("held", 0) + held
        if held:
            log.info(
                "risk_engine.held",
                extra=ctx(symbol=symbol, side=side, why=[r["code"] for r in reasons]),
            )
        return held
