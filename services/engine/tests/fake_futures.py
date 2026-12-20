"""A stand-in for Binance USDT-M futures public endpoints, served through httpx.MockTransport."""

from __future__ import annotations

from typing import Any

import httpx

from valtrixo.market.binance_futures import FuturesClient

HOUR_MS = 3_600_000


class FakeFutures:
    def __init__(self) -> None:
        self.contracts: dict[str, dict[str, str]] = {
            "ETHUSDT": {"step": "0.001", "min_qty": "0.001", "min_notional": "5", "tick": "0.01"}
        }
        self.marks: dict[str, float] = {}
        self.funding_rate = 0.0001
        self.bars: dict[str, dict[int, tuple[float, float, float, float]]] = {}
        self.refuse: int | None = None  # e.g. 451 to simulate a restricted location
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, request.url.params
        self.requests.append(path)
        if self.refuse:
            return httpx.Response(self.refuse, json={"code": 0, "msg": "restricted location"})
        if path == "/fapi/v1/exchangeInfo":
            return httpx.Response(
                200, json={"symbols": [self._symbol(s, c) for s, c in self.contracts.items()]}
            )
        if path == "/fapi/v1/premiumIndex":
            rows = [
                {
                    "symbol": s,
                    "markPrice": str(p),
                    "lastFundingRate": str(self.funding_rate),
                    "nextFundingTime": 0,
                }
                for s, p in self.marks.items()
            ]
            return httpx.Response(200, json=rows)
        if path == "/fapi/v1/klines":
            start, end = int(q["startTime"]), int(q["endTime"])
            rows = [
                [t, str(o), str(h), str(lo), str(c), "1", t + 899_999, "0", 0, "0", "0", "0"]
                for t, (o, h, lo, c) in sorted(self.bars.get(q["symbol"], {}).items())
                if start <= t <= end
            ]
            return httpx.Response(200, json=rows)
        if path == "/fapi/v1/fundingRate":
            start, end = int(q["startTime"]), int(q["endTime"])
            first = -(-start // HOUR_MS) * HOUR_MS
            rows = [
                {
                    "symbol": q["symbol"],
                    "fundingTime": t,
                    "fundingRate": str(self.funding_rate),
                    "markPrice": "",
                }
                for t in range(first, end + 1, HOUR_MS)
            ]
            return httpx.Response(200, json=rows)
        return httpx.Response(404, json={"msg": "not found"})

    @staticmethod
    def _symbol(symbol: str, c: dict[str, str]) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "contractType": "PERPETUAL",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": c["tick"]},
                {"filterType": "LOT_SIZE", "stepSize": c["step"], "minQty": c["min_qty"]},
                {"filterType": "MIN_NOTIONAL", "notional": c["min_notional"]},
            ],
        }

    def client(self) -> FuturesClient:
        return FuturesClient("http://fapi", httpx.AsyncClient(transport=httpx.MockTransport(self.handler)))
