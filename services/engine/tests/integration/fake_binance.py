"""A deterministic, in-process stand-in for Binance's public REST and WebSocket APIs.

Test fixture only: prices come from a closed-form generator so every timeframe is internally
consistent (higher-timeframe klines equal the aggregate of their 1m klines), which lets tests verify
the aggregation and reconciliation paths exactly. Never used at runtime.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import httpx
from websockets.asyncio.server import ServerConnection

from tests.factories import rest_row, ws_event
from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import DAY_MS, MINUTE_MS, Timeframe


class Clock:
    def __init__(self, now_ms: int) -> None:
        self.now = now_ms

    def __call__(self) -> int:
        return self.now


def gen_1m(symbol: str, open_time: int) -> Candle:
    i = open_time // MINUTE_MS
    base = Decimal(sum(ord(ch) for ch in symbol))
    o = base + Decimal((i * 37) % 101) / 10
    c = base + Decimal(((i + 1) * 37) % 101) / 10
    h = max(o, c) + Decimal((i * 13) % 7) / 10 + Decimal("0.1")
    lo = min(o, c) - Decimal((i * 17) % 5) / 10 - Decimal("0.1")
    v = Decimal(1 + i % 9)
    return Candle(
        symbol=symbol,
        timeframe=Timeframe.M1,
        open_time=open_time,
        close_time=open_time + MINUTE_MS - 1,
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=v,
        quote_volume=v * c,
        trades=10 + i % 50,
        taker_buy_base=v / 2,
        taker_buy_quote=v * c / 2,
        is_closed=True,
        source=CandleSource.REST,
    )


def native(symbol: str, tf: Timeframe, open_time: int) -> Candle:
    if tf is Timeframe.M1:
        return gen_1m(symbol, open_time)
    ms = [gen_1m(symbol, open_time + k * MINUTE_MS) for k in range(tf.base_candles)]
    return Candle(
        symbol=symbol,
        timeframe=tf,
        open_time=open_time,
        close_time=tf.close_time(open_time),
        open=ms[0].open,
        high=max(m.high for m in ms),
        low=min(m.low for m in ms),
        close=ms[-1].close,
        volume=sum((m.volume for m in ms), Decimal(0)),
        quote_volume=sum((m.quote_volume for m in ms), Decimal(0)),
        trades=sum(m.trades for m in ms),
        taker_buy_base=sum((m.taker_buy_base for m in ms), Decimal(0)),
        taker_buy_quote=sum((m.taker_buy_quote for m in ms), Decimal(0)),
        is_closed=True,
        source=CandleSource.REST,
    )


@dataclass
class FakeBinance:
    clock: Clock
    listings: dict[str, int]  # symbol -> first daily open time
    stable: set[str] = field(default_factory=set)
    overrides: dict[tuple[str, str, int], dict[str, Any]] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    ws_paths: list[str] = field(default_factory=list)
    outbox: asyncio.Queue[str] = field(default_factory=asyncio.Queue)

    # ------------------------------------------------------------------ REST
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        params = dict(req.url.params)
        self.requests.append((req.url.path, params))
        path = req.url.path
        if path == "/api/v3/exchangeInfo":
            return httpx.Response(200, json=self._exchange_info())
        if path == "/api/v3/ticker/24hr":
            return httpx.Response(200, json=[self._ticker(s) for s in self.listings])
        if path == "/api/v3/ticker/bookTicker":
            return httpx.Response(200, json=[self._book(s) for s in self.listings])
        if path == "/api/v3/klines":
            return httpx.Response(200, json=self._klines(params), headers={"X-MBX-USED-WEIGHT-1M": "10"})
        return httpx.Response(404, json={"code": -1, "msg": "unknown path"})

    def _exchange_info(self) -> dict[str, Any]:
        return {
            "rateLimits": [
                {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 6000}
            ],
            "symbols": [
                {
                    "symbol": s,
                    "baseAsset": s.removesuffix("USDT"),
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                    "isSpotTradingAllowed": True,
                    "baseAssetPrecision": 8,
                    "quoteAssetPrecision": 8,
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {"filterType": "LOT_SIZE", "stepSize": "0.0001", "minQty": "0.0001"},
                        {"filterType": "NOTIONAL", "minNotional": "5"},
                    ],
                }
                for s in self.listings
            ],
        }

    def _ticker(self, s: str) -> dict[str, Any]:
        last = gen_1m(s, Timeframe.M1.last_closed_open_time(self.clock.now)).close
        return {
            "symbol": s,
            "lastPrice": str(last),
            "priceChangePercent": "1.25",
            "highPrice": str(last + 5),
            "lowPrice": str(last - 5),
            "volume": "1000",
            "quoteVolume": "50000000",
            "openTime": self.clock.now - DAY_MS,
            "closeTime": self.clock.now,
            "count": 12345,
        }

    def _book(self, s: str) -> dict[str, Any]:
        last = gen_1m(s, Timeframe.M1.last_closed_open_time(self.clock.now)).close
        return {
            "symbol": s,
            "bidPrice": str(last - Decimal("0.01")),
            "bidQty": "3",
            "askPrice": str(last + Decimal("0.01")),
            "askQty": "4",
        }

    def _klines(self, p: dict[str, str]) -> list[list[Any]]:
        sym, tf = p["symbol"], Timeframe(p["interval"])
        limit = int(p.get("limit", 500))
        start = int(p.get("startTime", 0))
        if tf is Timeframe.D1 and start == 0 and limit == 1:
            t = self.listings[sym]
            return [[t, "1", "1", "1", "1", "1", t + DAY_MS - 1, "1", 1, "0", "0", "0"]]
        end = int(p.get("endTime", self.clock.now))
        cursor = tf.bucket_start(start)
        if cursor < start:
            cursor = tf.next_open(cursor)
        rows: list[list[Any]] = []
        while cursor <= min(end, self.clock.now) and len(rows) < limit:
            c = native(sym, tf, cursor)
            override = self.overrides.get((sym, tf.value, cursor))
            if override:
                c = replace(c, **override)
            rows.append(rest_row(c))
            cursor = tf.next_open(cursor)
        return rows

    # ------------------------------------------------------------------ WebSocket
    async def ws_handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None
        self.ws_paths.append(ws.request.path)
        closed = asyncio.ensure_future(ws.wait_closed())
        try:
            while True:
                nxt = asyncio.ensure_future(self.outbox.get())
                done, _ = await asyncio.wait({nxt, closed}, return_when=asyncio.FIRST_COMPLETED)
                if closed in done:
                    nxt.cancel()
                    return
                await ws.send(nxt.result())
        finally:
            closed.cancel()

    async def push(self, c: Candle) -> None:
        stream = f"{c.symbol.lower()}@kline_1m"
        await self.outbox.put(json.dumps({"stream": stream, "data": ws_event(c)}))
