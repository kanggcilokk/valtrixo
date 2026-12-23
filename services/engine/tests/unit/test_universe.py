from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx

from tests.factories import D
from tests.unit.test_binance_rest import make_client
from valtrixo.core.models import BookTicker, SymbolInfo, Ticker24h
from valtrixo.core.timeframes import DAY_MS
from valtrixo.market.binance_rest import BinanceRestClient
from valtrixo.market.universe import ExclusionReason, UniverseParams, build_universe, prefilter

NOW = 1_766_000_000_000

PARAMS = UniverseParams(
    quote_asset="USDT",
    size=2,
    min_quote_volume=D(1_000_000),
    max_spread_bps=D(20),
    min_history_days=200,
    excluded_base_assets=frozenset({"USDC", "FDUSD"}),
    excluded_symbols=frozenset({"BANNEDUSDT"}),
)


def info(
    symbol: str, base: str, quote: str = "USDT", status: str = "TRADING", spot: bool = True
) -> SymbolInfo:
    return SymbolInfo(symbol, base, quote, status, spot, None, None, None, None, 8, 8)


def ticker(symbol: str, qv: int, price: str = "1") -> Ticker24h:
    return Ticker24h(symbol, D(price), D("1.5"), D(price), D(price), D(1), D(qv), 0, 0, 10)


def book(symbol: str, bid: str, ask: str) -> BookTicker:
    return BookTicker(symbol, D(bid), D(1), D(ask), D(1))


SYMBOLS = [
    info("BTCUSDT", "BTC"),
    info("ETHUSDT", "ETH"),
    info("SOLUSDT", "SOL"),
    info("NEWUSDT", "NEW"),
    info("USDCUSDT", "USDC"),
    info("OLDUSDT", "OLD", status="BREAK"),
    info("THINUSDT", "THIN"),
    info("WIDEUSDT", "WIDE"),
    info("BANNEDUSDT", "BANNED"),
    info("NOBOOKUSDT", "NOBOOK"),
    info("ETHBTC", "ETH", quote="BTC"),
]
TICKERS = [
    ticker("BTCUSDT", 900_000_000),
    ticker("ETHUSDT", 500_000_000),
    ticker("SOLUSDT", 100_000_000),
    ticker("NEWUSDT", 800_000_000),
    ticker("USDCUSDT", 2_000_000_000),
    ticker("THINUSDT", 10_000),
    ticker("WIDEUSDT", 50_000_000),
    ticker("BANNEDUSDT", 50_000_000),
    ticker("NOBOOKUSDT", 50_000_000),
]
BOOKS = [
    book("BTCUSDT", "99999.99", "100000.00"),
    book("ETHUSDT", "3000.00", "3000.01"),
    book("SOLUSDT", "150.00", "150.02"),
    book("NEWUSDT", "1.000", "1.001"),
    book("WIDEUSDT", "1.00", "1.01"),  # ~99.5 bps
    book("USDCUSDT", "0.9999", "1.0000"),
    book("NOBOOKUSDT", "0", "0"),
]


def test_spread_bps_expected_value() -> None:
    assert book("X", "100", "101").spread_bps == Decimal(1) / Decimal("100.5") * 10_000  # ~99.50 bps
    assert book("X", "0", "1").spread_bps is None
    assert book("X", "2", "1").spread_bps is None  # crossed book


def test_prefilter_reasons_and_ranking() -> None:
    ranked, excluded = prefilter(SYMBOLS, TICKERS, BOOKS, PARAMS)
    assert [c.symbol for c in ranked] == ["BTCUSDT", "NEWUSDT", "ETHUSDT", "SOLUSDT"]
    assert excluded == {
        "USDCUSDT": ExclusionReason.STABLECOIN,
        "OLDUSDT": ExclusionReason.INACTIVE,
        "THINUSDT": ExclusionReason.LOW_LIQUIDITY,
        "WIDEUSDT": ExclusionReason.WIDE_SPREAD,
        "BANNEDUSDT": ExclusionReason.MANUAL,
        "NOBOOKUSDT": ExclusionReason.NO_BOOK,
    }
    assert "ETHBTC" not in excluded


async def test_build_universe_applies_history_filter_and_size_cutoff() -> None:
    listing = {"BTCUSDT": NOW - 3000 * DAY_MS, "NEWUSDT": NOW - 30 * DAY_MS, "ETHUSDT": NOW - 2900 * DAY_MS}

    def body_for(path: str, params: dict[str, str]) -> Any:
        if path.endswith("/exchangeInfo"):
            return {
                "rateLimits": [
                    {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 6000}
                ],
                "symbols": [
                    {
                        "symbol": s.symbol,
                        "baseAsset": s.base_asset,
                        "quoteAsset": s.quote_asset,
                        "status": s.status,
                        "isSpotTradingAllowed": s.is_spot_trading_allowed,
                        "filters": [],
                    }
                    for s in SYMBOLS
                ],
            }
        if path.endswith("/ticker/24hr"):
            return [
                {
                    "symbol": t.symbol,
                    "lastPrice": "1",
                    "priceChangePercent": "1.5",
                    "highPrice": "1",
                    "lowPrice": "1",
                    "volume": "1",
                    "quoteVolume": str(t.quote_volume),
                    "openTime": 0,
                    "closeTime": 0,
                    "count": 1,
                }
                for t in TICKERS
            ]
        if path.endswith("/bookTicker"):
            return [
                {
                    "symbol": b.symbol,
                    "bidPrice": str(b.bid_price),
                    "bidQty": "1",
                    "askPrice": str(b.ask_price),
                    "askQty": "1",
                }
                for b in BOOKS
            ]
        if path.endswith("/klines"):
            t = listing[params["symbol"]]
            return [[t, "1", "1", "1", "1", "1", t + DAY_MS - 1, "1", 1, "0", "0", "0"]]
        raise AssertionError(path)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body_for(req.url.path, dict(req.url.params)))

    client, _ = make_client(handler)
    cache: dict[str, int | None] = {}
    sel = await build_universe(client, PARAMS, cache, NOW)
    assert sel.symbols == ["BTCUSDT", "ETHUSDT"]  # NEWUSDT is too young; SOLUSDT is past the cutoff
    assert sel.excluded["NEWUSDT"] is ExclusionReason.INSUFFICIENT_HISTORY
    assert sel.excluded["SOLUSDT"] is ExclusionReason.BELOW_RANK_CUTOFF
    assert sel.weight_limit_per_minute == 6000
    assert cache == {
        "BTCUSDT": listing["BTCUSDT"],
        "NEWUSDT": listing["NEWUSDT"],
        "ETHUSDT": listing["ETHUSDT"],
    }
    await client.aclose()


async def test_held_coins_are_watched_without_a_rank() -> None:
    class Client:
        async def exchange_info(self) -> tuple[list[SymbolInfo], int]:
            return SYMBOLS, 6000

        async def tickers_24h(self) -> list[Ticker24h]:
            return TICKERS

        async def book_tickers(self) -> list[BookTicker]:
            return BOOKS

    listing: dict[str, int | None] = {s.symbol: NOW - 900 * DAY_MS for s in SYMBOLS}
    held = frozenset({"BTCUSDT", "THINUSDT", "OLDUSDT", "GONEUSDT"})
    fake: Any = Client()
    client: BinanceRestClient = fake
    sel = await build_universe(client, replace(PARAMS, held_symbols=held), listing, NOW)
    assert "THINUSDT" not in sel.ranked_symbols and sel.held == [
        "THINUSDT"
    ]  # too thin to rank, still watched
    assert sel.symbols == [*sel.ranked_symbols, "THINUSDT"]  # BTC is ranked anyway; OLD and GONE do not trade
    assert sel.excluded["THINUSDT"] is ExclusionReason.LOW_LIQUIDITY
