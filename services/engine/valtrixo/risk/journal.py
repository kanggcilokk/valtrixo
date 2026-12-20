"""Trading-journal arithmetic for Spot longs and futures longs and shorts. Pure Decimal, no I/O.

realized P/L = side x (exit - entry) x quantity - fees - funding     (side +1 long, -1 short)
R multiple   = realized P/L / (|entry - stop| x quantity)            (needs a stop on the losing side)
win rate     = winning trades / closed trades
profit factor = gross profit / |gross loss|
expectancy   = net P/L / closed trades (and the mean R of trades that have one)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal(0)
CENT = Decimal("0.01")


def _q(value: Decimal, places: Decimal = CENT) -> Decimal:
    return value.quantize(places, rounding=ROUND_HALF_UP)


def realized_pnl(
    entry: Decimal,
    exit_price: Decimal,
    quantity: Decimal,
    fees: Decimal,
    side: str = "long",
    funding: Decimal = ZERO,
) -> Decimal:
    s = 1 if side == "long" else -1
    return s * (exit_price - entry) * quantity - fees - funding


def initial_risk(
    entry: Decimal, stop: Decimal | None, quantity: Decimal, side: str = "long"
) -> Decimal | None:
    s = 1 if side == "long" else -1
    if stop is None or s * (entry - stop) <= 0:
        return None
    return s * (entry - stop) * quantity


def r_multiple(pnl: Decimal, risk: Decimal | None) -> Decimal | None:
    if risk is None or risk <= 0:
        return None
    return _q(pnl / risk)


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    entry_time: datetime
    exit_time: datetime
    pnl: Decimal
    r: Decimal | None


@dataclass(frozen=True, slots=True)
class JournalStats:
    closed_trades: int
    wins: int
    losses: int
    breakeven: int
    win_rate_pct: Decimal | None
    gross_profit: Decimal
    gross_loss: Decimal  # negative or zero
    net_pnl: Decimal
    profit_factor: Decimal | None  # None when there are no losing trades
    average_win: Decimal | None
    average_loss: Decimal | None
    expectancy: Decimal | None  # mean P/L per closed trade
    average_r: Decimal | None  # mean R over trades with a stop
    average_holding_hours: Decimal | None
    current_loss_streak: int
    longest_loss_streak: int


def compute_stats(trades: list[ClosedTrade]) -> JournalStats:
    ordered = sorted(trades, key=lambda t: t.exit_time)
    wins = [t.pnl for t in ordered if t.pnl > 0]
    losses = [t.pnl for t in ordered if t.pnl < 0]
    gross_profit = sum(wins, ZERO)
    gross_loss = sum(losses, ZERO)
    net = gross_profit + gross_loss
    n = len(ordered)
    rs = [t.r for t in ordered if t.r is not None]

    longest = current = 0
    for t in ordered:
        current = current + 1 if t.pnl < 0 else 0
        longest = max(longest, current)

    hours = [Decimal((t.exit_time - t.entry_time).total_seconds()) / 3600 for t in ordered]
    return JournalStats(
        closed_trades=n,
        wins=len(wins),
        losses=len(losses),
        breakeven=n - len(wins) - len(losses),
        win_rate_pct=_q(Decimal(len(wins)) / n * 100) if n else None,
        gross_profit=_q(gross_profit),
        gross_loss=_q(gross_loss),
        net_pnl=_q(net),
        profit_factor=_q(gross_profit / -gross_loss) if losses else None,
        average_win=_q(gross_profit / len(wins)) if wins else None,
        average_loss=_q(gross_loss / len(losses)) if losses else None,
        expectancy=_q(net / n) if n else None,
        average_r=_q(sum(rs, ZERO) / len(rs)) if rs else None,
        average_holding_hours=_q(sum(hours, ZERO) / n, Decimal("0.1")) if n else None,
        current_loss_streak=current,
        longest_loss_streak=longest,
    )
