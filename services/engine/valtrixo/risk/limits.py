"""The Risk Engine's rules: may a live signal still go to the owner? Pure functions, no I/O.

It looks at the owner's own money only: the journal, the Portfolio and the live signals they were just sent.
PAPER accounts are never in here. The rules, as the owner decided them on 25 December 2026:

- **Risk of a position** is what it loses when it is closed at its stop, after costs. When the price is
  already past the stop, it is what it loses at that price.
- **3% per direction.** All LONG together (Spot counts as LONG) and all SHORT together may each lose at
  most 3% of the trading capital. The two are not added up, and do not cancel each other out either.
- **Portfolio.** A coin held for the short term counts with its invalidation price as the stop. Without one
  its risk is unknown: that gives a warning and it does not count. A coin held for the long term or kept is
  written down as exposure only, and takes nothing of any limit.
- **Journal.** An open position without a stop holds back new signals in its direction, because nobody can
  say what it may lose.
- **Daily loss.** The net result of the journal trades closed since 00:00 UTC (07:00 WIB), after fees and
  funding. Open positions do not count; what they are losing is a warning.
- **Exposure.** Margin of futures and value of Spot, of the journal and the short-term coins together. At the
  limit in the settings nothing new is let through. Below it, a size that no longer fits is a warning, as in
  the position calculator, because the owner can take less of it.
- **Signals that were just sent** use up their direction's 3% as if they were taken, because nothing is in the
  journal yet when several come at once. They are no exposure until they are recorded.

What cannot be worked out holds a signal back: a limit that cannot be checked has not been kept.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

VERSION = "1.0"
ZERO, HUNDRED = Decimal(0), Decimal(100)
CENT = Decimal("0.01")
SMALL = Decimal(1)  # USDT: what is left of a coin after selling it, not a position
Side = Literal["long", "short"]
Source = Literal["journal", "portfolio", "signal"]


def loss_at(
    side: Side,
    entry: Decimal,
    level: Decimal,
    quantity: Decimal,
    cost: Decimal,
    entry_cost: Decimal | None = None,
) -> Decimal:
    """What a position loses when it is closed at ``level``; zero when that would be a gain. ``cost`` is the
    share of the price that a fill costs, ``entry_cost`` the same for the entry when it differs."""
    s = 1 if side == "long" else -1
    paid = entry * (cost if entry_cost is None else entry_cost) + level * cost
    return max(ZERO, quantity * (s * (entry - level) + paid))


def worst(side: Side, stop: Decimal, price: Decimal | None) -> Decimal:
    """Where a position would be closed: at its stop, or at the price that is already past it."""
    if price is None:
        return stop
    return min(stop, price) if side == "long" else max(stop, price)


@dataclass(frozen=True, slots=True)
class Position:
    """Something of the owner's that can lose money."""

    source: Source
    symbol: str  # the pair
    market: str
    side: Side
    value: Decimal  # what it ties up: the margin of futures, the value of Spot
    risk: Decimal | None  # None: unknown, there is no stop
    ref: int | None = None  # the journal entry or the signal
    long_term: bool = False  # recorded as exposure only
    open_pnl: Decimal | None = None  # at the newest price, of journal positions

    @property
    def coin(self) -> str:
        return self.symbol.removesuffix("USDT")


@dataclass(frozen=True, slots=True)
class Limits:
    capital: Decimal
    direction_pct: Decimal
    daily_loss_pct: Decimal
    exposure_pct: Decimal

    def share(self, amount: Decimal) -> Decimal:
        """In percent of the capital, as it is shown and compared."""
        if self.capital <= 0:
            return ZERO
        return (amount / self.capital * HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(slots=True)
class Book:
    """The owner's money at one moment."""

    limits: Limits
    realized_today: Decimal = ZERO
    positions: list[Position] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def risk(self, side: Side) -> Decimal:
        return sum((p.risk or ZERO for p in self._counted() if p.side == side), ZERO)

    def exposure(self) -> Decimal:
        """What the owner's recorded positions tie up."""
        return sum((p.value for p in self._counted() if p.source != "signal"), ZERO)

    def sent(self) -> Decimal:
        """What the signals that were just sent would tie up if all of them were taken."""
        return sum((p.value for p in self.positions if p.source == "signal"), ZERO)

    def room(self) -> Decimal:
        return self.limits.capital * self.limits.exposure_pct / HUNDRED - self.exposure()

    def long_term(self) -> Decimal:
        return sum((p.value for p in self.positions if p.long_term), ZERO)

    def without_stop(self, side: Side) -> list[Position]:
        return [p for p in self.positions if p.source == "journal" and p.side == side and p.risk is None]

    def lost_today(self) -> Decimal:
        return max(ZERO, -self.realized_today)

    def losing(self) -> Decimal:
        """What the open journal positions that are at a loss would lose if they were closed now."""
        return sum((-p.open_pnl for p in self.positions if p.open_pnl is not None and p.open_pnl < 0), ZERO)

    def daily_limit(self) -> Decimal:
        return self.limits.capital * self.limits.daily_loss_pct / HUNDRED

    def _counted(self) -> list[Position]:
        return [p for p in self.positions if not p.long_term]


@dataclass(frozen=True, slots=True)
class Reason:
    code: str
    text: str


@dataclass(frozen=True, slots=True)
class Verdict:
    reasons: tuple[Reason, ...]
    before_pct: Decimal  # risk in the signal's direction without it
    after_pct: Decimal | None  # and with it; None: its own risk is unknown
    warnings: tuple[str, ...] = ()

    @property
    def held(self) -> bool:
        return bool(self.reasons)


def plain(x: Decimal) -> str:
    """ "2.5" and "3", not "2.50" and "3.00"."""
    text = format(x.quantize(CENT, rounding=ROUND_HALF_UP), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def names(positions: Sequence[Position]) -> str:
    return ", ".join(sorted({p.coin for p in positions}))


def standing(book: Book, side: Side) -> list[Reason]:
    """What holds back every signal in this direction now, whatever its size."""
    limits, word = book.limits, side.upper()
    if limits.capital <= 0:
        text = "Modal trading belum diisi di Pengaturan, jadi batas risikonya tidak bisa dihitung."
        return [Reason("capital_missing", text)]
    reasons = []
    lost, most = book.lost_today(), book.daily_limit()
    if lost >= most:
        reasons.append(
            Reason(
                "daily_loss",
                f"Rugi hari ini di Jurnal {plain(lost)} USDT, batasnya {plain(most)} USDT. "
                "Sinyal entry ditahan sampai 07:00 WIB.",
            )
        )
    if open_ended := book.without_stop(side):
        reasons.append(
            Reason(
                "stop_missing",
                f"Posisi {word} {names(open_ended)} di Jurnal belum punya stop loss, jadi risikonya tidak "
                "bisa dihitung. Isi stop-nya dulu.",
            )
        )
    tied = limits.share(book.exposure())
    if tied >= limits.exposure_pct:
        reasons.append(
            Reason(
                "exposure",
                f"Eksposur di Jurnal dan Portfolio sudah {plain(tied)}% modal. "
                f"Batasnya {plain(limits.exposure_pct)}%.",
            )
        )
    return reasons


def judge(book: Book, side: Side, risk: Decimal | None, value: Decimal | None, why: str = "") -> Verdict:
    """Whether a live signal fits. ``risk`` and ``value`` are those of its suggested size; without a size
    ``why`` says what the calculator said. Every reason against the signal is given, not only the first."""
    limits, reasons = book.limits, standing(book, side)
    codes = {r.code for r in reasons}
    used = book.risk(side)
    before = limits.share(used)
    if "capital_missing" in codes:
        return Verdict(tuple(reasons), before, None)
    if risk is None or value is None or risk <= 0:
        if "exposure" not in codes:  # with nothing left to use the calculator gives no size either
            text = f"Ukuran posisinya tidak bisa dihitung. {why}".strip()
            reasons.append(Reason("size_unknown", text))
        return Verdict(tuple(reasons), before, None)
    after = limits.share(used + risk)
    if after > limits.direction_pct:
        reasons.append(
            Reason(
                "direction_limit",
                f"Total risiko {side.upper()} jadi {plain(after)}% modal dengan sinyal ini (sekarang "
                f"{plain(before)}%). Batasnya {plain(limits.direction_pct)}%.",
            )
        )
    warnings = []
    if "exposure" not in codes and value > book.room():
        warnings.append(
            f"Sisa eksposurmu {plain(book.room())} USDT, jadi ukuran yang disarankan perlu dikecilkan."
        )
    elif "exposure" not in codes and value + book.sent() > book.room():
        total = limits.share(book.exposure() + book.sent() + value)
        warnings.append(
            f"Kalau semua sinyal yang baru dikirim diambil, eksposurmu jadi {plain(total)}% modal. "
            f"Batasnya {plain(limits.exposure_pct)}%."
        )
    return Verdict(tuple(reasons), before, after, tuple(warnings))


def open_loss_warning(book: Book) -> str | None:
    """Open losses never hold a signal back. They are told when closing now would reach the daily limit."""
    lost, losing, most = book.lost_today(), book.losing(), book.daily_limit()
    if book.limits.capital <= 0 or losing <= 0 or lost >= most or lost + losing < most:
        return None
    return (
        f"Posisi di Jurnal sedang rugi {plain(losing)} USDT. Kalau ditutup sekarang, rugi hari ini jadi "
        f"{plain(lost + losing)} USDT dan melewati batas harian {plain(most)} USDT."
    )
