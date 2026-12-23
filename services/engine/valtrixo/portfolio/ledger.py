"""Spot portfolio ledger: holdings, weighted average cost, realized P/L and the USDT balance, replayed
from the owner's recorded transactions in time order. Pure functions on Decimal; no database, no network.

Rules (docs/PORTFOLIO.md):

- BUY adds quantity and cost. A fee in USDT adds to the cost; a fee in the bought coin reduces the quantity
  received; a fee in another coin (BNB) adds its USDT value to the cost and, when that coin is held in the
  ledger, is taken from that holding at its average cost (the difference is realized P/L on that coin).
- SELL never changes the average cost. Realized P/L = proceeds after the fee - the sold quantity's share of
  the cost.
- DEPOSIT and WITHDRAW move the USDT balance only. BUY spends and SELL returns USDT. The balance may go below
  zero (a deposit not recorded yet); that is a warning, not an error.
- A SELL, or a fee taken from a holding, larger than the quantity held at that moment is refused.

Signals never call this module with anything but the owner's own transactions.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from enum import StrEnum

QUOTE = "USDT"
ZERO = Decimal(0)
HUNDRED = Decimal(100)
PRECISION = 40  # significant digits for intermediate arithmetic
OUT = Decimal("1e-12")  # money and quantities are reported to 12 decimal places
WIB = timezone(timedelta(hours=7), "WIB")  # messages use the owner's clock (Indonesia, no DST)


class Kind(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    DEPOSIT = "DEPOSIT"
    WITHDRAW = "WITHDRAW"


@dataclass(frozen=True, slots=True)
class Tx:
    """One recorded transaction. ``fee_usdt`` is the fee's USDT value; it is required for a fee paid in a coin
    other than USDT or the traded coin (the API fills it from the price at the trade's time, or the owner's
    correction)."""

    id: int | None
    kind: Kind
    asset: str
    quantity: Decimal
    executed_at: datetime
    price: Decimal | None = None
    fee: Decimal = ZERO
    fee_asset: str | None = None
    fee_usdt: Decimal | None = None


class LedgerError(ValueError):
    """A transaction that cannot be applied at its place in time. ``tx`` is the offending transaction."""

    def __init__(self, message: str, tx: Tx) -> None:
        super().__init__(message)
        self.tx = tx


@dataclass(slots=True)
class Holding:
    asset: str
    quantity: Decimal = ZERO
    cost: Decimal = ZERO  # cost of the quantity still held, fees included
    realized_pnl: Decimal = ZERO
    fees_usdt: Decimal = ZERO
    bought: Decimal = ZERO
    sold: Decimal = ZERO
    buys: int = 0
    sells: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None

    @property
    def avg_cost(self) -> Decimal | None:
        return self.cost / self.quantity if self.quantity > 0 else None


@dataclass(slots=True)
class LedgerState:
    holdings: dict[str, Holding] = field(default_factory=dict)
    usdt_balance: Decimal = ZERO
    deposited: Decimal = ZERO
    withdrawn: Decimal = ZERO
    fees_usdt: Decimal = ZERO
    first_negative_usdt_at: datetime | None = None
    skipped: list[LedgerError] = field(default_factory=list)  # only when replayed with strict=False


def _fmt(d: Decimal) -> str:
    text = format(d.quantize(Decimal("1e-8")).normalize(), "f")
    return text.replace(".", ",")


def _when(tx: Tx) -> str:
    return tx.executed_at.astimezone(WIB).strftime("%Y-%m-%d %H:%M WIB")


def check_fields(tx: Tx) -> None:
    """Shape rules that do not depend on other transactions."""
    if tx.quantity <= 0:
        raise LedgerError("Quantity harus lebih dari 0.", tx)
    if tx.fee < 0:
        raise LedgerError("Fee tidak boleh negatif.", tx)
    if tx.fee > 0 and not tx.fee_asset:
        raise LedgerError("Isi mata uang fee.", tx)
    if tx.fee_usdt is not None and tx.fee_usdt < 0:
        raise LedgerError("Nilai fee dalam USDT tidak boleh negatif.", tx)
    if tx.kind in (Kind.DEPOSIT, Kind.WITHDRAW):
        if tx.asset != QUOTE:
            raise LedgerError("DEPOSIT dan WITHDRAW hanya untuk USDT.", tx)
        if tx.fee > 0 and tx.fee_asset != QUOTE:
            raise LedgerError("Fee DEPOSIT atau WITHDRAW harus dalam USDT.", tx)
        return
    if tx.asset == QUOTE:
        raise LedgerError("BUY dan SELL untuk koin lawan USDT; untuk USDT pakai DEPOSIT atau WITHDRAW.", tx)
    if tx.price is None or tx.price <= 0:
        raise LedgerError("Harga per unit harus lebih dari 0.", tx)
    if tx.fee > 0 and tx.fee_asset not in (QUOTE, tx.asset) and tx.fee_usdt is None:
        raise LedgerError(f"Isi nilai fee {tx.fee_asset} dalam USDT.", tx)
    if tx.kind is Kind.BUY and tx.fee_asset == tx.asset and tx.fee >= tx.quantity:
        raise LedgerError("Fee dalam koin yang dibeli harus lebih kecil dari quantity.", tx)


def fee_value_usdt(tx: Tx) -> Decimal:
    """The fee in USDT, for reporting."""
    if tx.fee == 0:
        return ZERO
    if tx.fee_asset == QUOTE:
        return tx.fee
    if tx.fee_asset == tx.asset and tx.price is not None:
        return tx.fee * tx.price
    return tx.fee_usdt or ZERO


def order(tx: Tx) -> tuple[datetime, int, int]:
    """Sort key. Same timestamp: saved transactions by id, then a new one not saved yet."""
    return (tx.executed_at, 0 if tx.id is not None else 1, tx.id or 0)


def _holding(state: LedgerState, asset: str, at: datetime) -> Holding:
    h = state.holdings.get(asset)
    if h is None:
        h = state.holdings[asset] = Holding(asset)
    h.first_at = h.first_at or at
    h.last_at = at
    return h


def _take(h: Holding, quantity: Decimal) -> Decimal:
    """Remove ``quantity`` from a holding at its average cost; returns the cost removed."""
    if quantity == h.quantity:
        cost_out = h.cost
        h.quantity = ZERO
        h.cost = ZERO
    else:
        cost_out = h.cost * quantity / h.quantity
        h.quantity -= quantity
        h.cost -= cost_out
    return cost_out


def _fee_from_other_holding(state: LedgerState, tx: Tx) -> None:
    """A fee paid in a third coin (BNB) leaves that coin's holding when the ledger has one."""
    assert tx.fee_asset is not None
    other = state.holdings.get(tx.fee_asset)
    if other is None:
        return  # that coin is not tracked here: the fee is only counted in USDT
    if tx.fee > other.quantity:
        raise LedgerError(
            f"Fee {_fmt(tx.fee)} {tx.fee_asset} pada {_when(tx)} melebihi saldo {tx.fee_asset} saat itu "
            f"({_fmt(other.quantity)}). Catat dulu pembelian {tx.fee_asset}-nya.",
            tx,
        )
    cost_out = _take(other, tx.fee)
    value = tx.fee_usdt or ZERO
    other.realized_pnl += value - cost_out
    other.sold += tx.fee
    other.last_at = tx.executed_at


def _apply(state: LedgerState, tx: Tx) -> None:
    check_fields(tx)
    fee_usdt = fee_value_usdt(tx)
    state.fees_usdt += fee_usdt
    if tx.kind is Kind.DEPOSIT:
        state.deposited += tx.quantity
        state.usdt_balance += tx.quantity - tx.fee
        return
    if tx.kind is Kind.WITHDRAW:
        state.withdrawn += tx.quantity
        state.usdt_balance -= tx.quantity + tx.fee
        return

    assert tx.price is not None
    gross = tx.quantity * tx.price
    if tx.kind is Kind.BUY:
        h = _holding(state, tx.asset, tx.executed_at)
        quantity_in, cost_in = tx.quantity, gross
        state.usdt_balance -= gross
        if tx.fee > 0:
            if tx.fee_asset == QUOTE:
                cost_in += tx.fee
                state.usdt_balance -= tx.fee
            elif tx.fee_asset == tx.asset:
                quantity_in -= tx.fee
            else:
                cost_in += fee_usdt
                _fee_from_other_holding(state, tx)
        h.quantity += quantity_in
        h.cost += cost_in
        h.bought += quantity_in
        h.buys += 1
        h.fees_usdt += fee_usdt
        return

    # SELL
    found = state.holdings.get(tx.asset)
    leaving = tx.quantity + (tx.fee if tx.fee_asset == tx.asset else ZERO)
    held = found.quantity if found else ZERO
    if found is None or leaving > held:
        raise LedgerError(
            f"SELL {_fmt(tx.quantity)} {tx.asset} pada {_when(tx)} melebihi saldo saat itu "
            f"({_fmt(held)} {tx.asset}).",
            tx,
        )
    h = found
    h.last_at = tx.executed_at
    proceeds = gross
    state.usdt_balance += gross
    if tx.fee > 0:
        if tx.fee_asset == QUOTE:
            proceeds -= tx.fee
            state.usdt_balance -= tx.fee
        elif tx.fee_asset != tx.asset:
            proceeds -= fee_usdt
            _fee_from_other_holding(state, tx)
    cost_out = _take(h, leaving)
    h.realized_pnl += proceeds - cost_out
    h.sold += leaving
    h.sells += 1
    h.fees_usdt += fee_usdt


def replay(transactions: Iterable[Tx], *, strict: bool = True) -> LedgerState:
    """Apply active transactions in time order. With ``strict`` the first invalid one raises LedgerError;
    otherwise it is skipped and kept in ``state.skipped``."""
    state = LedgerState()
    with localcontext() as ctx:
        ctx.prec = PRECISION
        for tx in sorted(transactions, key=order):
            try:
                _apply(state, tx)
            except LedgerError as exc:
                if strict:
                    raise
                state.skipped.append(exc)
                continue
            if state.usdt_balance < 0 and state.first_negative_usdt_at is None:
                state.first_negative_usdt_at = tx.executed_at
    return state


# ------------------------------------------------------------------------------------------ valuation
@dataclass(frozen=True, slots=True)
class ValuedHolding:
    asset: str
    quantity: Decimal
    avg_cost: Decimal | None
    cost: Decimal
    price: Decimal | None
    market_value: Decimal | None
    unrealized_pnl: Decimal | None
    unrealized_pct: Decimal | None
    realized_pnl: Decimal
    fees_usdt: Decimal
    allocation_pct: Decimal | None
    buys: int
    sells: int
    first_at: datetime | None
    last_at: datetime | None


@dataclass(frozen=True, slots=True)
class PortfolioValue:
    holdings: list[ValuedHolding]  # open holdings, largest value first
    closed: list[ValuedHolding]  # fully sold, with their realized P/L
    invested: Decimal  # cost of what is still held ("modal tertanam")
    market_value: Decimal  # priced holdings only
    usdt_balance: Decimal
    total_value: Decimal  # market value + USDT balance
    realized_pnl: Decimal
    unrealized_pnl: Decimal  # priced holdings only
    unrealized_pct: Decimal | None
    fees_usdt: Decimal
    deposited: Decimal
    withdrawn: Decimal
    usdt_allocation_pct: Decimal | None
    missing_prices: list[str]
    complete: bool  # every open holding has a price


def _q(d: Decimal) -> Decimal:
    return d.quantize(OUT).normalize() if d != 0 else ZERO


def _pct(part: Decimal, whole: Decimal) -> Decimal | None:
    return (part / whole * HUNDRED).quantize(Decimal("0.01")) if whole > 0 else None


def value(state: LedgerState, prices: Mapping[str, Decimal]) -> PortfolioValue:
    """Mark open holdings to ``prices`` (asset -> USDT price). Holdings without a price are counted at cost
    nowhere: they are left out of market value and listed in ``missing_prices``."""
    with localcontext() as ctx:
        ctx.prec = PRECISION
        open_rows = [h for h in state.holdings.values() if h.quantity > 0]
        closed_rows = [h for h in state.holdings.values() if h.quantity == 0]
        market = sum((h.quantity * prices[h.asset] for h in open_rows if h.asset in prices), ZERO)
        base = market + max(state.usdt_balance, ZERO)
        missing = sorted(h.asset for h in open_rows if h.asset not in prices)

        def row(h: Holding) -> ValuedHolding:
            price = prices.get(h.asset) if h.quantity > 0 else None
            mv = h.quantity * price if price is not None else None
            unreal = mv - h.cost if mv is not None else None
            avg = h.avg_cost
            return ValuedHolding(
                asset=h.asset,
                quantity=_q(h.quantity),
                avg_cost=_q(avg) if avg is not None else None,
                cost=_q(h.cost),
                price=price,
                market_value=_q(mv) if mv is not None else None,
                unrealized_pnl=_q(unreal) if unreal is not None else None,
                unrealized_pct=_pct(unreal, h.cost) if unreal is not None else None,
                realized_pnl=_q(h.realized_pnl),
                fees_usdt=_q(h.fees_usdt),
                allocation_pct=_pct(mv, base) if mv is not None else None,
                buys=h.buys,
                sells=h.sells,
                first_at=h.first_at,
                last_at=h.last_at,
            )

        holdings = sorted((row(h) for h in open_rows), key=lambda v: v.market_value or v.cost, reverse=True)
        closed = sorted(
            (row(h) for h in closed_rows),
            key=lambda v: v.last_at.timestamp() if v.last_at else 0.0,
            reverse=True,
        )
        priced_cost = sum((h.cost for h in open_rows if h.asset in prices), ZERO)
        unrealized = market - priced_cost
        return PortfolioValue(
            holdings=holdings,
            closed=closed,
            invested=_q(sum((h.cost for h in open_rows), ZERO)),
            market_value=_q(market),
            usdt_balance=_q(state.usdt_balance),
            total_value=_q(market + state.usdt_balance),
            realized_pnl=_q(sum((h.realized_pnl for h in state.holdings.values()), ZERO)),
            unrealized_pnl=_q(unrealized),
            unrealized_pct=_pct(unrealized, priced_cost),
            fees_usdt=_q(state.fees_usdt),
            deposited=_q(state.deposited),
            withdrawn=_q(state.withdrawn),
            usdt_allocation_pct=_pct(state.usdt_balance, base) if state.usdt_balance > 0 else None,
            missing_prices=missing,
            complete=not missing,
        )
