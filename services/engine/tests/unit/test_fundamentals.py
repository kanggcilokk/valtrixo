"""Coin Metrics: reading its answers, and what is said of a coin."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.fake_coinmetrics import FakeCoinMetrics, days_before
from valtrixo.decision import fundamentals as fu
from valtrixo.market.onchain import CoinDay, CoinMetrics, OnchainError, parse

TODAY = datetime(2026, 12, 24, tzinfo=UTC)


async def test_pages_are_joined_by_their_token_and_never_by_their_address() -> None:
    api = FakeCoinMetrics(page=4)
    for i, day in enumerate(days_before(TODAY, 5)):
        api.put("btc", "CapMVRVCur", day, 0.9 + i / 100)
        api.put("btc", "ReferenceRateUSD", day, 70_000)
        api.put("sol", "CapMrktEstUSD", day, 3.5e10)
    got = await api.client().days(["BTC", "SOL", "NOPE"], TODAY - timedelta(days=30))
    assert len(got) == 10 and len(api.requests) == 3
    btc, sol = got[0], got[-1]
    assert (btc.asset, btc.day, btc.mvrv, btc.price) == ("BTC", TODAY - timedelta(days=5), 0.9, 70_000)
    assert (sol.asset, sol.market_cap, sol.mvrv) == ("SOL", 3.5e10, None)
    assert api.requests[0]["ignore_unsupported_errors"] == "true" and "api_key" not in api.requests[0]


async def test_what_cannot_be_read_is_an_error_and_no_data() -> None:
    api = FakeCoinMetrics()
    start = TODAY - timedelta(days=3)
    api.status = 429
    with pytest.raises(OnchainError, match="HTTP 429"):
        await api.client().days(["BTC"], start)
    api.status = 200
    for body in ([], {"data": "x"}, {"error": {}}, {"data": [{"asset": "btc"}]}):
        api.body = body
        with pytest.raises(OnchainError):
            await api.client().days(["BTC"], start)

    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    broken = CoinMetrics("https://x.test", client=httpx.AsyncClient(transport=httpx.MockTransport(down)))
    with pytest.raises(OnchainError, match="tidak bisa dihubungi"):
        await broken.days(["BTC"], start)


def test_nonsense_values_are_left_out() -> None:
    row = {"asset": "btc", "time": "2026-12-22T00:00:00.000000000Z"}
    assert parse([row | {"CapMVRVCur": x} for x in ("NaN", "-1", "0", None, "inf", "abc")]) == []
    (d,) = parse([row | {"CapMVRVCur": "0.97", "AdrActCnt": None}])
    assert d.mvrv == 0.97 and d.active_addresses is None


def history(days: int = 420, **over: float | None) -> list[CoinDay]:
    out = []
    for i, day in enumerate(days_before(TODAY, days)):
        # 5% more coins and 20% fewer addresses than a year before
        late = max(0, i - (days - 365)) / 365
        values = {
            "price": 10.0,
            "market_cap": 10.0 * 2e8 * (1 + 0.05 * late),
            "mvrv": 0.8,
            "active_addresses": 1000 * (1 - 0.2 * (i >= days - 60)),
        }
        out.append(CoinDay("LINK", day, **(values | over)))
    return out


def closes(price: float = 10.02) -> dict[datetime, float]:
    return dict.fromkeys(days_before(TODAY, 420), price)


def test_a_coin_is_described_against_a_year_ago() -> None:
    f = fu.look(history(), closes(), TODAY)
    assert f is not None and f.as_of == TODAY - timedelta(days=1)
    assert f.market_cap == pytest.approx(2.1e9, rel=0.01) and f.size == "medium" and f.mvrv == 0.8
    assert f.supply_change_pct == pytest.approx(5, abs=0.2)
    assert f.active_addresses == 800 and f.active_change_pct == pytest.approx(-20)
    young = fu.look(history(200), closes(), TODAY)
    assert young is not None and young.supply_change_pct is None and young.active_change_pct is None
    few = fu.look(history(mvrv=None, active_addresses=None), closes(), TODAY)
    assert few is not None and few.mvrv is None and few.active_addresses is None and few.market_cap


def test_another_coin_with_the_same_name_or_old_data_is_not_shown() -> None:
    assert fu.look(history(), closes(3.0), TODAY) is None
    assert fu.look(history(), {}, TODAY) is None
    assert fu.look(history(), closes(), TODAY + timedelta(days=9)) is None
    assert fu.look([], closes(), TODAY) is None


def test_sizes() -> None:
    for cap, size in ((3.5e10, "large"), (2e9, "medium"), (4e8, "small")):
        f = fu.look(history(market_cap=cap), closes(), TODAY)
        assert f is not None and f.size == size
