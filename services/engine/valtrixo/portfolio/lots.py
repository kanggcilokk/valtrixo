"""Which part of a coin follows which signal. Pure functions on Decimal, next to ``ledger.py``.

The ledger knows one quantity and one average cost per coin. A coin can be held for two reasons at once,
though: some of it for years, some of it because of a signal that says when to sell. So a BUY may name the
PAPER trade it follows, and a SELL the one it closes. What names nothing is the free part. Costs, profit and
the average price stay the ledger's; this only says how much belongs to what, and always adds up to it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from valtrixo.portfolio.ledger import ZERO, Kind, LedgerError, Tx, order

DUST = Decimal("1e-12")


@dataclass(slots=True)
class Lot:
    """What was bought for one signal and what is left of it."""

    trade_id: int
    first_at: datetime
    bought: Decimal = ZERO  # received, after a fee in the coin itself
    left: Decimal = ZERO
    paid: Decimal = ZERO  # quantity times price of the buys, without fees
    ordered: Decimal = ZERO  # quantity of the buys, before such a fee

    @property
    def entry(self) -> Decimal:
        """Average price of its buys, as on the exchange: a stop is measured from it."""
        return self.paid / self.ordered

    @property
    def sold(self) -> Decimal:
        return self.bought - self.left


@dataclass(slots=True)
class Coin:
    free: Decimal = ZERO  # follows no signal
    last_free_buy: Tx | None = None
    lots: dict[int, Lot] = field(default_factory=dict)

    @property
    def open_lots(self) -> list[Lot]:
        return [x for x in self.lots.values() if x.left > DUST]

    def take(self, quantity: Decimal) -> None:
        """Quantity that leaves without naming a signal: the free part first, then the oldest lots."""
        part = min(self.free, quantity)
        self.free -= part
        quantity -= part
        for lot in sorted(self.lots.values(), key=lambda x: (x.first_at, x.trade_id)):
            part = min(lot.left, quantity)
            lot.left -= part
            quantity -= part


def split(rows: Iterable[tuple[Tx, int | None]], *, strict: bool = True) -> dict[str, Coin]:
    """Every coin's free part and lots after ``rows`` (a transaction and the signal it names), in time order.

    With ``strict`` a SELL larger than what is left of its signal raises LedgerError; otherwise the rest is
    taken like a sale that names nothing."""
    coins: dict[str, Coin] = {}
    for tx, trade_id in sorted(rows, key=lambda r: order(r[0])):
        if tx.fee > 0 and tx.fee_asset in coins and tx.fee_asset != tx.asset:
            coins[tx.fee_asset].take(tx.fee)
        if tx.kind not in (Kind.BUY, Kind.SELL):
            continue
        assert tx.price is not None
        coin = coins.setdefault(tx.asset, Coin())
        own_fee = tx.fee if tx.fee_asset == tx.asset else ZERO
        if tx.kind is Kind.BUY:
            received = tx.quantity - own_fee
            if trade_id is None:
                coin.free += received
                coin.last_free_buy = tx
                continue
            lot = coin.lots.setdefault(trade_id, Lot(trade_id, tx.executed_at))
            lot.bought += received
            lot.left += received
            lot.paid += tx.quantity * tx.price
            lot.ordered += tx.quantity
            continue
        leaving = tx.quantity + own_fee
        if trade_id is None:
            coin.take(leaving)
            continue
        found = coin.lots.get(trade_id)
        left = found.left if found is not None else ZERO
        if leaving > left + DUST and strict:
            raise LedgerError(
                f"SELL {tx.quantity:f} {tx.asset} melebihi sisa posisi dari sinyal itu "
                f"({left:f} {tx.asset}). "
                "Pilih 'Otomatis' untuk sisanya, atau cek lagi jumlahnya.",
                tx,
            )
        if found is not None:
            found.left -= min(left, leaving)
        coin.take(leaving - min(left, leaving))
    return coins
