"""Portfolio ledger: average cost, fees in USDT, the coin or BNB, oversell, USDT balance, valuation."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from valtrixo.portfolio.ledger import Kind, LedgerError, Tx, replay, value

D = Decimal
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def buy(asset: str, qty: str, price: str, h: float = 0, fee: str = "0", fee_asset: str | None = None,
        fee_usdt: str | None = None, id_: int | None = None) -> Tx:  # fmt: skip
    return Tx(id_, Kind.BUY, asset, D(qty), at(h), D(price), D(fee), fee_asset,
              D(fee_usdt) if fee_usdt is not None else None)  # fmt: skip


def sell(asset: str, qty: str, price: str, h: float = 0, fee: str = "0", fee_asset: str | None = None,
         fee_usdt: str | None = None, id_: int | None = None) -> Tx:  # fmt: skip
    return Tx(id_, Kind.SELL, asset, D(qty), at(h), D(price), D(fee), fee_asset,
              D(fee_usdt) if fee_usdt is not None else None)  # fmt: skip


def cash(kind: Kind, amount: str, h: float = 0, fee: str = "0") -> Tx:
    return Tx(None, kind, "USDT", D(amount), at(h), None, D(fee), "USDT" if D(fee) > 0 else None)


def test_weighted_average_cost_over_several_buys() -> None:
    s = replay([buy("BTC", "1", "40000", 0), buy("BTC", "1", "50000", 1), buy("BTC", "2", "45000", 2)])
    h = s.holdings["BTC"]
    assert h.quantity == 4
    assert h.cost == D(180000)
    assert h.avg_cost == D(45000)


def test_sell_keeps_average_and_realizes_profit() -> None:
    s = replay([buy("ETH", "2", "2000", 0), buy("ETH", "2", "3000", 1), sell("ETH", "1", "4000", 2)])
    h = s.holdings["ETH"]
    assert h.avg_cost == D(2500)  # unchanged by the sale
    assert h.quantity == 3
    assert h.realized_pnl == D(1500)  # 4000 - 2500


def test_fee_in_usdt_adds_to_cost_and_lowers_proceeds() -> None:
    s = replay(
        [buy("SOL", "10", "100", 0, fee="1", fee_asset="USDT"), sell("SOL", "10", "120", 1, "1.2", "USDT")]
    )
    h = s.holdings["SOL"]
    assert h.quantity == 0 and h.cost == 0
    assert h.realized_pnl == D("1198.8") - D("1001")  # (1200 - 1.2) - (1000 + 1)
    assert h.fees_usdt == D("2.2")
    assert s.usdt_balance == D(-1001) + D("1198.8")


def test_fee_in_the_bought_coin_reduces_quantity_not_cost() -> None:
    s = replay([buy("BTC", "1", "50000", fee="0.001", fee_asset="BTC")])
    h = s.holdings["BTC"]
    assert h.quantity == D("0.999")
    assert h.cost == D(50000)
    assert h.fees_usdt == D(50)  # 0.001 x 50000, for reporting
    assert s.usdt_balance == D(-50000)


def test_fee_in_the_sold_coin_leaves_with_the_sale() -> None:
    s = replay([buy("BTC", "1", "50000", 0), sell("BTC", "0.5", "60000", 1, fee="0.0005", fee_asset="BTC")])
    h = s.holdings["BTC"]
    assert h.quantity == D("0.4995")
    assert h.realized_pnl == D(30000) - D("25025")  # proceeds 0.5 x 60000; cost of 0.5005 BTC
    with pytest.raises(LedgerError, match="melebihi saldo"):
        replay([buy("BTC", "1", "50000", 0), sell("BTC", "1", "60000", 1, fee="0.001", fee_asset="BTC")])


def test_bnb_fee_without_bnb_in_the_ledger_counts_only_in_usdt() -> None:
    s = replay([buy("ETH", "1", "3000", fee="0.005", fee_asset="BNB", fee_usdt="3")])
    assert s.holdings["ETH"].cost == D(3003)
    assert "BNB" not in s.holdings
    assert s.usdt_balance == D(-3000)  # the fee was paid in BNB, not USDT


def test_bnb_fee_is_taken_from_the_bnb_holding_and_realizes_its_gain() -> None:
    s = replay(
        [
            buy("BNB", "1", "500", 0),
            buy("ETH", "1", "3000", 1, fee="0.004", fee_asset="BNB", fee_usdt="2.4"),  # BNB now worth 600
        ]
    )
    bnb = s.holdings["BNB"]
    assert bnb.quantity == D("0.996")
    assert bnb.avg_cost == D(500)
    assert bnb.realized_pnl == D("2.4") - D(2)  # value 2.4 - cost 0.004 x 500
    assert s.holdings["ETH"].cost == D("3002.4")


def test_bnb_fee_larger_than_the_bnb_held_is_refused() -> None:
    with pytest.raises(LedgerError, match="BNB"):
        replay([buy("BNB", "0.001", "500", 0), sell("BNB", "0.001", "600", 1),
                buy("ETH", "1", "3000", 2, fee="0.004", fee_asset="BNB", fee_usdt="2.4")])  # fmt: skip


def test_oversell_is_refused_with_the_moment_and_balance() -> None:
    with pytest.raises(LedgerError) as err:
        replay([buy("SOL", "5", "100", 0), sell("SOL", "6", "110", 1)])
    assert "SELL 6 SOL" in str(err.value) and "(5 SOL)" in str(err.value)
    assert "2026-12-01 17:00 WIB" in str(err.value)  # the owner's clock, not UTC
    with pytest.raises(LedgerError):
        replay([sell("DOGE", "1", "0.1", 0)])  # never bought


def test_order_is_by_time_so_editing_an_old_buy_recomputes_later_sales() -> None:
    txs = [
        sell("ADA", "100", "1", 2, id_=3),
        buy("ADA", "100", "0.5", 0, id_=1),
        buy("ADA", "50", "0.8", 1, id_=2),
    ]
    assert replay(txs).holdings["ADA"].realized_pnl == D(100) - D(100) * D(90) / D(150)
    edited = [buy("ADA", "40", "0.5", 0, id_=1), txs[0], txs[2]]  # old buy lowered: the sale no longer fits
    with pytest.raises(LedgerError) as err:
        replay(edited)
    assert err.value.tx.id == 3


def test_lenient_replay_skips_and_reports_invalid_rows() -> None:
    s = replay([buy("SOL", "1", "100", 0), sell("SOL", "2", "110", 1)], strict=False)
    assert s.holdings["SOL"].quantity == 1
    assert len(s.skipped) == 1


def test_usdt_balance_from_deposits_withdrawals_and_trades() -> None:
    s = replay(
        [
            cash(Kind.DEPOSIT, "1000", 0),
            buy("XRP", "100", "2", 1, fee="0.2", fee_asset="USDT"),
            sell("XRP", "50", "3", 2),
            cash(Kind.WITHDRAW, "100", 3, fee="1"),
        ]
    )
    assert s.usdt_balance == D(1000) - D("200.2") + D(150) - D(101)
    assert (s.deposited, s.withdrawn) == (D(1000), D(100))
    assert s.first_negative_usdt_at is None
    neg = replay([cash(Kind.DEPOSIT, "100", 0), buy("XRP", "100", "2", 1)])
    assert neg.usdt_balance == D(-100)
    assert neg.first_negative_usdt_at == at(1)


@pytest.mark.parametrize(
    ("tx", "message"),
    [
        (Tx(None, Kind.DEPOSIT, "BTC", D(1), T0), "hanya untuk USDT"),
        (Tx(None, Kind.BUY, "USDT", D(1), T0, D(1)), "DEPOSIT atau WITHDRAW"),
        (Tx(None, Kind.BUY, "BTC", D(1), T0, None), "Harga"),
        (Tx(None, Kind.BUY, "BTC", D(0), T0, D(1)), "Quantity"),
        (Tx(None, Kind.BUY, "BTC", D(1), T0, D(1), D("0.1")), "mata uang fee"),
        (Tx(None, Kind.BUY, "BTC", D(1), T0, D(1), D("0.1"), "BNB"), "BNB dalam USDT"),
        (Tx(None, Kind.BUY, "BTC", D(1), T0, D(1), D(1), "BTC"), "lebih kecil"),
        (Tx(None, Kind.WITHDRAW, "USDT", D(1), T0, None, D(1), "BNB"), "harus dalam USDT"),
    ],
)
def test_field_rules(tx: Tx, message: str) -> None:
    with pytest.raises(LedgerError, match=message):
        replay([tx])


def test_selling_everything_leaves_no_rounding_residue() -> None:
    s = replay([buy("LINK", "3", "10", 0), buy("LINK", "3", "20", 1), sell("LINK", "1", "30", 2),
                sell("LINK", "5", "30", 3)])  # fmt: skip
    h = s.holdings["LINK"]
    assert (h.quantity, h.cost) == (0, 0)
    assert h.realized_pnl == D(180) - D(90)


def test_valuation_keeps_the_numbers_apart() -> None:
    s = replay(
        [
            cash(Kind.DEPOSIT, "10000", 0),
            buy("BTC", "0.1", "50000", 1, fee="5", fee_asset="USDT"),
            buy("ETH", "1", "3000", 2),
            buy("DOT", "10", "5", 3),
            sell("ETH", "1", "3500", 4),
        ]
    )
    v = value(s, {"BTC": D(60000)})  # no price for DOT
    assert v.invested == D(5005) + D(50)  # BTC and DOT still held
    assert v.market_value == D(6000)
    assert v.usdt_balance == D(10000) - D(5005) - D(3000) - D(50) + D(3500)
    assert v.total_value == v.market_value + v.usdt_balance
    assert v.realized_pnl == D(500)
    assert v.unrealized_pnl == D(995)  # BTC only: 6000 - 5005
    assert v.missing_prices == ["DOT"] and not v.complete
    assert [h.asset for h in v.holdings] == ["BTC", "DOT"]
    assert [h.asset for h in v.closed] == ["ETH"]
    btc = v.holdings[0]
    assert btc.allocation_pct == (D(6000) / (D(6000) + v.usdt_balance) * 100).quantize(D("0.01"))
    assert v.holdings[1].market_value is None and v.holdings[1].unrealized_pnl is None
