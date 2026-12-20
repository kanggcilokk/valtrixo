from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from valtrixo.risk.journal import ClosedTrade, compute_stats, initial_risk, r_multiple, realized_pnl

T = datetime(2026, 1, 5, tzinfo=UTC)


def test_trade_arithmetic() -> None:
    pnl = realized_pnl(D(100), D(110), D(2), D("0.5"))
    assert pnl == D("19.5")  # (110 − 100) × 2 − 0.5
    risk = initial_risk(D(100), D(95), D(2))
    assert risk == D(10)  # (100 − 95) × 2
    assert r_multiple(pnl, risk) == D("1.95")
    assert initial_risk(D(100), None, D(2)) is None
    assert initial_risk(D(100), D(101), D(2)) is None  # a stop above entry is not a long's risk
    assert r_multiple(pnl, None) is None


def test_stats_expected_values() -> None:
    trades = [
        ClosedTrade(T, T + timedelta(hours=2), D("19.5"), D("1.95")),  # win
        ClosedTrade(T, T + timedelta(hours=4), D("-10.5"), D("-1.05")),  # loss
        ClosedTrade(T, T + timedelta(hours=6), D("-5"), None),  # loss without a stop
        ClosedTrade(T, T + timedelta(hours=8), D("0"), D("0")),  # breakeven
    ]
    s = compute_stats(list(reversed(trades)))  # input order must not matter
    assert (s.closed_trades, s.wins, s.losses, s.breakeven) == (4, 1, 2, 1)
    assert s.win_rate_pct == D("25.00")
    assert (s.gross_profit, s.gross_loss, s.net_pnl) == (D("19.50"), D("-15.50"), D("4.00"))
    assert s.profit_factor == D("1.26")  # 19.5 ÷ 15.5 = 1.258
    assert (s.average_win, s.average_loss) == (D("19.50"), D("-7.75"))
    assert s.expectancy == D("1.00")  # 4 ÷ 4
    assert s.average_r == D("0.30")  # (1.95 − 1.05 + 0) ÷ 3
    assert s.average_holding_hours == D("5.0")
    assert (s.current_loss_streak, s.longest_loss_streak) == (0, 2)


def test_current_streak_and_no_losses() -> None:
    losing = [ClosedTrade(T, T + timedelta(hours=h), D(-1), None) for h in (1, 2, 3)]
    assert compute_stats(losing).current_loss_streak == 3
    winning = compute_stats([ClosedTrade(T, T + timedelta(hours=1), D(5), D(1))])
    assert winning.profit_factor is None and winning.average_loss is None


def test_empty_journal() -> None:
    s = compute_stats([])
    assert s.closed_trades == 0 and s.win_rate_pct is None and s.expectancy is None and s.net_pnl == 0
