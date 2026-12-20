"""Core typed domain models shared by the market-data pipeline, scanner and database layer."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from typing import Any

from valtrixo.core.timeframes import Timeframe


class CandleSource(StrEnum):
    REST = "rest"  # native Binance kline fetched over REST (source of truth for closed candles)
    WS = "ws"  # native Binance kline received over the WebSocket stream
    AGGREGATED = "aggregated"  # built locally from closed 1m candles


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    timeframe: Timeframe
    open_time: int  # ms, UTC
    close_time: int  # ms, UTC (open_time + interval - 1)
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal  # base asset volume
    quote_volume: Decimal
    trades: int
    taker_buy_base: Decimal
    taker_buy_quote: Decimal
    is_closed: bool
    source: CandleSource

    @property
    def key(self) -> tuple[str, Timeframe, int]:
        return (self.symbol, self.timeframe, self.open_time)

    def with_source(self, source: CandleSource) -> Candle:
        return replace(self, source=source)

    def same_values(self, other: Candle) -> bool:
        """True when OHLCV, trade count and taker volumes are identical."""
        return (
            self.open == other.open
            and self.high == other.high
            and self.low == other.low
            and self.close == other.close
            and self.volume == other.volume
            and self.quote_volume == other.quote_volume
            and self.trades == other.trades
            and self.taker_buy_base == other.taker_buy_base
            and self.taker_buy_quote == other.taker_buy_quote
        )

    @classmethod
    def from_rest_kline(cls, symbol: str, timeframe: Timeframe, row: list[Any], now_ms: int) -> Candle:
        """Parse one element of a ``GET /api/v3/klines`` response.

        Field order (Binance docs): open time, open, high, low, close, volume, close time,
        quote asset volume, number of trades, taker buy base volume, taker buy quote volume, ignore.
        A REST kline is closed only when its close time has passed.
        """
        if len(row) < 11:
            raise ValueError(f"kline row has {len(row)} fields, expected at least 11")
        open_time = int(row[0])
        close_time = int(row[6])
        return cls(
            symbol=symbol,
            timeframe=timeframe,
            open_time=open_time,
            close_time=close_time,
            open=Decimal(str(row[1])),
            high=Decimal(str(row[2])),
            low=Decimal(str(row[3])),
            close=Decimal(str(row[4])),
            volume=Decimal(str(row[5])),
            quote_volume=Decimal(str(row[7])),
            trades=int(row[8]),
            taker_buy_base=Decimal(str(row[9])),
            taker_buy_quote=Decimal(str(row[10])),
            is_closed=close_time < now_ms,
            source=CandleSource.REST,
        )

    @classmethod
    def from_ws_kline(cls, payload: dict[str, Any]) -> Candle:
        """Parse a ``<symbol>@kline_<interval>`` event (the object containing ``e``, ``E``, ``s``, ``k``)."""
        k = payload["k"]
        return cls(
            symbol=str(k["s"]).upper(),
            timeframe=Timeframe(k["i"]),
            open_time=int(k["t"]),
            close_time=int(k["T"]),
            open=Decimal(str(k["o"])),
            high=Decimal(str(k["h"])),
            low=Decimal(str(k["l"])),
            close=Decimal(str(k["c"])),
            volume=Decimal(str(k["v"])),
            quote_volume=Decimal(str(k["q"])),
            trades=int(k["n"]),
            taker_buy_base=Decimal(str(k["V"])),
            taker_buy_quote=Decimal(str(k["Q"])),
            is_closed=bool(k["x"]),
            source=CandleSource.WS,
        )


@dataclass(frozen=True, slots=True)
class SymbolInfo:
    """Subset of ``/api/v3/exchangeInfo`` needed for the universe and, later, exchange precision rules."""

    symbol: str
    base_asset: str
    quote_asset: str
    status: str
    is_spot_trading_allowed: bool
    tick_size: Decimal | None
    step_size: Decimal | None
    min_qty: Decimal | None
    min_notional: Decimal | None
    base_asset_precision: int
    quote_asset_precision: int


@dataclass(frozen=True, slots=True)
class Ticker24h:
    symbol: str
    last_price: Decimal
    price_change_percent: Decimal
    high_price: Decimal
    low_price: Decimal
    volume: Decimal
    quote_volume: Decimal
    open_time: int
    close_time: int
    trade_count: int


@dataclass(frozen=True, slots=True)
class BookTicker:
    symbol: str
    bid_price: Decimal
    bid_qty: Decimal
    ask_price: Decimal
    ask_qty: Decimal

    @property
    def spread_bps(self) -> Decimal | None:
        """Bid/ask spread in basis points of the mid price; None when the book is empty or crossed."""
        if self.bid_price <= 0 or self.ask_price <= 0 or self.ask_price < self.bid_price:
            return None
        mid = (self.bid_price + self.ask_price) / 2
        return (self.ask_price - self.bid_price) / mid * Decimal(10_000)
