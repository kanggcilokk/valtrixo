"""Futures universe selection and candle fetch planning (pure functions)."""

from decimal import Decimal

from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.market.binance_futures import Contract, FuturesTicker, klines_weight
from valtrixo.market.futures_data import (
    KLINES_MAX,
    FuturesExclusion,
    FuturesUniverseParams,
    plan_fetches,
    select_futures_universe,
)

D = Decimal
NOW = 1_766_300_000_000
PARAMS = FuturesUniverseParams(
    size=2,
    min_quote_volume=D(20_000_000),
    max_spread_bps=D(10),
    min_history_days=30,
    excluded_base_assets=frozenset({"USDC"}),
    excluded_symbols=frozenset({"BANNEDUSDT"}),
)


def contract(sym: str, base: str, age_days: int = 400) -> Contract:
    return Contract(sym, D("0.001"), D("0.001"), D(5), D("0.01"), base, NOW - age_days * DAY_MS)


def test_ranks_by_volume_and_says_why_others_are_out() -> None:
    contracts = {
        "BTCUSDT": contract("BTCUSDT", "BTC"),
        "ETHUSDT": contract("ETHUSDT", "ETH"),
        "SOLUSDT": contract("SOLUSDT", "SOL"),
        "USDCUSDT": contract("USDCUSDT", "USDC"),
        "BANNEDUSDT": contract("BANNEDUSDT", "BANNED"),
        "THINUSDT": contract("THINUSDT", "THIN"),
        "WIDEUSDT": contract("WIDEUSDT", "WIDE"),
        "NEWUSDT": contract("NEWUSDT", "NEW", age_days=5),
        "NOBOOKUSDT": contract("NOBOOKUSDT", "NOBOOK"),
        "NOTICKUSDT": contract("NOTICKUSDT", "NOTICK"),
    }
    big = D(900_000_000)
    tickers = {s: FuturesTicker(D(10), D(1), big) for s in contracts if s != "NOTICKUSDT"}
    tickers["BTCUSDT"] = FuturesTicker(D(100000), D(1), D(5_000_000_000))
    tickers["ETHUSDT"] = FuturesTicker(D(3500), D(1), D(3_000_000_000))
    tickers["THINUSDT"] = FuturesTicker(D(1), D(1), D(1_000_000))
    books = {s: (D("9.999"), D("10.001")) for s in contracts if s != "NOBOOKUSDT"}
    books["WIDEUSDT"] = (D("9.9"), D("10.1"))  # 200 bps
    selected, excluded = select_futures_universe(contracts, tickers, books, PARAMS, NOW)
    assert [r.symbol for r in selected] == ["BTCUSDT", "ETHUSDT"]
    assert selected[0].spread_bps == D("2.0000")
    assert excluded == {
        "USDCUSDT": FuturesExclusion.STABLECOIN,
        "BANNEDUSDT": FuturesExclusion.MANUAL,
        "THINUSDT": FuturesExclusion.LOW_LIQUIDITY,
        "WIDEUSDT": FuturesExclusion.WIDE_SPREAD,
        "NEWUSDT": FuturesExclusion.TOO_NEW,
        "NOBOOKUSDT": FuturesExclusion.NO_BOOK,
        "NOTICKUSDT": FuturesExclusion.NO_TICKER,
        "SOLUSDT": FuturesExclusion.BELOW_RANK,
    }


def test_plan_backfills_new_symbols_and_fills_gaps_newest_timeframe_first() -> None:
    m15, h1 = Timeframe.M15, Timeframe.H1
    last15 = m15.last_closed_open_time(NOW)
    last1h = h1.last_closed_open_time(NOW)
    latest = {
        m15: {"BTCUSDT": last15, "ETHUSDT": last15 - 3 * m15.milliseconds},
        h1: {"BTCUSDT": last1h, "ETHUSDT": last1h},
        Timeframe.H4: {"BTCUSDT": Timeframe.H4.last_closed_open_time(NOW)},
        Timeframe.D1: {"BTCUSDT": Timeframe.D1.last_closed_open_time(NOW)},
    }
    plan = plan_fetches(["BTCUSDT", "ETHUSDT"], latest, NOW, backfill=1000)
    gap = plan[0]
    assert (gap.symbol, gap.timeframe, gap.count, gap.backfill) == ("ETHUSDT", m15, 3, False)
    assert gap.start == last15 - 2 * m15.milliseconds and gap.end == last15 and gap.weight == 1
    backfills = plan[1:]
    assert {(f.symbol, f.timeframe) for f in backfills} == {
        ("ETHUSDT", Timeframe.H4),
        ("ETHUSDT", Timeframe.D1),
    }
    assert all(f.backfill and f.count == 1000 and f.weight == klines_weight(1000) for f in backfills)


def test_long_gaps_fetch_the_newest_thousand() -> None:
    m15 = Timeframe.M15
    last = m15.last_closed_open_time(NOW)
    plan = plan_fetches(["XRPUSDT"], {m15: {"XRPUSDT": last - 5000 * m15.milliseconds}}, NOW, backfill=1000)
    f = next(p for p in plan if p.timeframe is m15)
    assert f.count == KLINES_MAX and f.end == last and f.start == last - 999 * m15.milliseconds


def test_klines_weight_follows_binance() -> None:
    assert [klines_weight(n) for n in (1, 99, 100, 499, 500, 1000, 1500)] == [1, 1, 2, 2, 5, 5, 10]
