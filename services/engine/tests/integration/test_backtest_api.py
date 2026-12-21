"""Backtest API and worker job runner against PostgreSQL, with a fake historical archive."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.synthetic import trending_15m
from tests.unit.test_archive import FakeArchive
from tests.unit.test_backtest_runner import publish
from valtrixo.api.main import create_app
from valtrixo.backtest.archive import BinanceArchive
from valtrixo.backtest.jobs import BacktestJobs, json_safe
from valtrixo.core.config import Settings
from valtrixo.db import backtest_repo as brepo

pytestmark = pytest.mark.integration
READ, WRITE = "r" * 32, "w" * 32
START = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1000)
BODY: dict[str, Any] = {
    "strategy": "pullback",
    "symbols": ["ETHUSDT"],
    "start": "2024-03-15",
    "end": "2024-06-30",
    "preset": "standard",
    "risk": {"initial_equity": 2000, "risk_per_trade_pct": 1},
}


@pytest.fixture(scope="module")
def fake_archive() -> FakeArchive:
    srv = FakeArchive()
    n = 96 * 185
    publish(srv, "BTCUSDT", trending_15m(n, seed=21, start=START))
    publish(srv, "ETHUSDT", trending_15m(n, seed=22, start=START))
    return srv


@pytest.fixture
async def setup(
    sessions: async_sessionmaker[AsyncSession], fake_archive: FakeArchive, tmp_path: Path
) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs]]:
    settings = Settings(API_READ_TOKEN=READ, API_WRITE_TOKEN=WRITE, API_WS_TICKET_SECRET="s" * 32)
    app = create_app(settings, sessions)
    jobs = BacktestJobs(
        settings,
        sessions,
        archive_factory=lambda: BinanceArchive(
            "https://data.binance.vision",
            tmp_path,
            client=httpx.Client(transport=httpx.MockTransport(fake_archive.handler)),
        ),
    )

    def make(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://t",
            headers={"Authorization": f"Bearer {token}"},
        )

    async with make(READ) as r, make(WRITE) as w:
        yield r, w, jobs


async def test_strategies_listing(setup: tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs]) -> None:
    r, _, _ = setup
    data = (await r.get("/api/strategies")).json()
    keys = {s["key"] for s in data["strategies"]}
    assert keys == {
        "pullback",
        "breakout",
        "pullback_1h",
        "mean_reversion",
        "candle",
        "candle_trend",
        "pullback_1h_short",
        "mean_reversion_short",
        "trend_4h",
        "trend_1d",
        "trend_4h_short",
        "trend_1d_short",
        "golden_cross",
        "breakout_55d",
        "dip_long",
    }
    groups: dict[str, set[str]] = {}
    for st in data["strategies"]:
        groups.setdefault(st["category"], set()).add(st["key"])
    assert groups["spot_long"] == {"golden_cross", "breakout_55d", "dip_long"}
    assert groups["futures"] == {
        "pullback_1h_short",
        "mean_reversion_short",
        "trend_4h_short",
        "trend_1d_short",
    }
    assert next(st for st in data["strategies"] if st["key"] == "dip_long")["markets"] == ["spot"]
    shorts = {s["key"]: s for s in data["strategies"] if s["side"] == "short"}
    assert set(shorts) == {"pullback_1h_short", "mean_reversion_short", "trend_4h_short", "trend_1d_short"}
    assert all(s["markets"] == ["futures"] for s in shorts.values())
    trend = next(s for s in data["strategies"] if s["key"] == "trend_4h")
    assert trend["default_preset"] == "trend" and trend["grid"]["tp1_rs"] == [None]
    assert data["preset_labels"]["trend"] == "stop 2x ATR, trail 3x ATR, maks 14 hari"
    assert {"quick", "standard", "patient", "atr", "structure", "reversion"} <= set(data["presets"])
    assert "walk_forward" in data["modes"] and "pattern_report" in data["modes"]
    by_key = {s["key"]: s for s in data["strategies"]}
    assert (
        by_key["candle_trend"]["entry_timeframe"] == "1h"
        and by_key["candle_trend"]["default_preset"] == "structure"
    )


async def test_queue_run_and_read_results(
    setup: tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs],
) -> None:
    r, w, jobs = setup
    assert (await r.post("/api/backtest/run", json=BODY)).status_code == 403  # read token cannot queue
    res = await w.post("/api/backtest/run", json=BODY)
    assert res.status_code == 202, res.text
    run = res.json()
    assert run["status"] == "queued" and run["strategy"] == "pullback"

    await jobs.tick()
    assert jobs.busy
    await jobs.wait()

    detail = (await r.get(f"/api/backtest/results/{run['id']}")).json()
    assert detail["status"] == "completed", detail.get("error")
    assert detail["metrics"]["trades"] == detail["trades_total"] > 0
    assert detail["headline"]["trades"] == detail["metrics"]["trades"]
    assert len(detail["data_fingerprint"]) == 64
    assert detail["equity_curve"][0][1] == pytest.approx(2000, rel=0.05)
    t = detail["trades"][0]
    assert t["symbol"] == "ETHUSDT" and t["details"]["fills"] and t["exit_reason"]
    assert detail["report"]["config"]["exit_plan"]["stop_pct"] == 0.05
    bench = detail["report"]["benchmarks"]
    assert bench["strategy"]["trades"] == detail["metrics"]["trades"]
    assert bench["random"]["runs"] == 10 and bench["basket_hold"]["symbols"] == ["ETHUSDT"]
    assert "return_pct" in bench["btc_hold"]

    runs = (await r.get("/api/backtest/runs")).json()["runs"]
    assert runs[0]["id"] == run["id"]
    assert (await w.delete(f"/api/backtest/runs/{run['id']}")).status_code == 204
    assert (await r.get(f"/api/backtest/results/{run['id']}")).status_code == 404


async def test_validation_failures_and_queue_limit(
    setup: tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs],
) -> None:
    _, w, _jobs = setup
    bad = await w.post("/api/backtest/run", json=BODY | {"end": "2024-01-01"})
    assert bad.status_code == 422 and "tanggal akhir" in bad.json()["error"]["message"]
    bad_grid = await w.post(
        "/api/backtest/run",
        json=BODY | {"mode": "grid", "grid": {"stop_pcts": [x / 100 for x in range(1, 40)]}},
    )
    assert bad_grid.status_code == 422 and "kombinasi" in bad_grid.json()["error"]["message"]
    for _ in range(3):
        assert (await w.post("/api/backtest/run", json=BODY)).status_code == 202
    full = await w.post("/api/backtest/run", json=BODY)
    assert full.status_code == 409


async def test_missing_data_fails_cleanly(
    setup: tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs],
) -> None:
    r, w, jobs = setup
    run = (await w.post("/api/backtest/run", json=BODY | {"symbols": ["DOGEUSDT"]})).json()
    await jobs.tick()
    await jobs.wait()
    detail = (await r.get(f"/api/backtest/results/{run['id']}")).json()
    assert detail["status"] == "failed" and "tidak ada pair yang punya data" in detail["error"]


async def test_interrupted_runs_are_failed_on_boot(
    setup: tuple[httpx.AsyncClient, httpx.AsyncClient, BacktestJobs],
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    r, w, jobs = setup
    run = (await w.post("/api/backtest/run", json=BODY)).json()
    async with sessions() as s, s.begin():
        claimed = await brepo.claim_next(s, datetime.now(UTC))
        assert claimed is not None and claimed.id == run["id"]
    await jobs.tick()  # first tick after boot
    detail = (await r.get(f"/api/backtest/results/{run['id']}")).json()
    assert detail["status"] == "failed" and "worker stopped" in detail["error"]
    assert json_safe({"a": float("inf"), "b": [float("nan"), 1.0]}) == {"a": None, "b": [None, 1.0]}
