"""Deterministic test-data builders. Test fixtures only; never used as market data at runtime."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import Timeframe

# 2024-01-01 00:00:00 UTC, a Monday.
T0 = 1_704_067_200_000


def D(v: str | int | float) -> Decimal:
    return Decimal(str(v))


def candle(
    open_time: int,
    o: str = "100",
    h: str = "110",
    low: str = "90",
    c: str = "105",
    v: str = "10",
    *,
    symbol: str = "BTCUSDT",
    tf: Timeframe = Timeframe.M1,
    qv: str | None = None,
    trades: int = 5,
    tbb: str = "4",
    tbq: str | None = None,
    closed: bool = True,
    source: CandleSource = CandleSource.REST,
) -> Candle:
    vol = D(v)
    quote = D(qv) if qv is not None else vol * D(c)
    return Candle(
        symbol=symbol,
        timeframe=tf,
        open_time=open_time,
        close_time=tf.close_time(open_time),
        open=D(o),
        high=D(h),
        low=D(low),
        close=D(c),
        volume=vol,
        quote_volume=quote,
        trades=trades,
        taker_buy_base=D(tbb),
        taker_buy_quote=D(tbq) if tbq is not None else D(tbb) * D(c),
        is_closed=closed,
        source=source,
    )


def rest_row(c: Candle) -> list[Any]:
    """Serialise a candle in Binance ``/api/v3/klines`` array format."""
    return [
        c.open_time,
        str(c.open),
        str(c.high),
        str(c.low),
        str(c.close),
        str(c.volume),
        c.close_time,
        str(c.quote_volume),
        c.trades,
        str(c.taker_buy_base),
        str(c.taker_buy_quote),
        "0",
    ]


def ws_event(c: Candle, event_time: int | None = None) -> dict[str, Any]:
    """Serialise a candle in Binance ``<symbol>@kline_<interval>`` event format."""
    return {
        "e": "kline",
        "E": event_time if event_time is not None else c.close_time,
        "s": c.symbol,
        "k": {
            "t": c.open_time,
            "T": c.close_time,
            "s": c.symbol,
            "i": c.timeframe.value,
            "f": 1,
            "L": 1 + c.trades,
            "o": str(c.open),
            "c": str(c.close),
            "h": str(c.high),
            "l": str(c.low),
            "v": str(c.volume),
            "n": c.trades,
            "x": c.is_closed,
            "q": str(c.quote_volume),
            "V": str(c.taker_buy_base),
            "Q": str(c.taker_buy_quote),
            "B": "0",
        },
    }
