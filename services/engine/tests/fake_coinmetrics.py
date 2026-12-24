"""A stand-in for the Coin Metrics community API, served through httpx.MockTransport."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from valtrixo.market.onchain import CoinMetrics

URL = "https://coinmetrics.test/v4"


class FakeCoinMetrics:
    """``values``: coin -> Coin Metrics' name of the measure -> day -> value."""

    def __init__(self, page: int = 1000) -> None:
        self.values: dict[str, dict[str, dict[datetime, float]]] = {}
        self.page = page
        self.requests: list[dict[str, str]] = []
        self.status = 200
        self.body: Any = None

    def put(self, asset: str, metric: str, day: datetime, value: float) -> None:
        self.values.setdefault(asset, {}).setdefault(metric, {})[day] = value

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        self.requests.append(q)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"type": "too_many_requests"}})
        if self.body is not None:
            return httpx.Response(200, json=self.body)
        start = datetime.fromisoformat(q["start_time"]).replace(tzinfo=UTC)
        rows = []
        for asset in q["assets"].split(","):
            have = {m: self.values.get(asset, {}).get(m, {}) for m in q["metrics"].split(",")}
            for day in sorted({d for v in have.values() for d in v if d >= start}):
                row = {"asset": asset, "time": f"{day:%Y-%m-%dT%H:%M:%S}.000000000Z"}
                # a measure without a value on that day is null, one the coin does not have is left out
                rows.append(row | {m: str(v[day]) if day in v else None for m, v in have.items() if v})
        at = int(q.get("next_page_token", "0"))
        out: dict[str, Any] = {"data": rows[at : at + self.page]}
        if at + self.page < len(rows):
            out |= {"next_page_token": str(at + self.page), "next_page_url": "https://elsewhere.test/"}
        return httpx.Response(200, json=out)

    def client(self) -> CoinMetrics:
        async def no_wait(_s: float) -> None:
            return None

        return CoinMetrics(
            URL, client=httpx.AsyncClient(transport=httpx.MockTransport(self.handler)), sleep=no_wait
        )


def days_before(end: datetime, n: int) -> list[datetime]:
    return [end - timedelta(days=i) for i in range(n, 0, -1)]
