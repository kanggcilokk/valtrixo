"""What a coin is held for, from the page to the advice: fundamentals fetched once a day, the long-term rule
on held coins, its messages, the sheet of a coin, and the weekly test."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fake_coinmetrics import FakeCoinMetrics, days_before
from tests.integration.conftest import ENGINE_ROOT
from tests.integration.test_ai_api import READ, WRITE, to_candles
from tests.integration.test_decision_evaluation import History
from tests.integration.test_decisions import World, buy, world  # noqa: F401
from tests.integration.test_forecast_models import MIDNIGHT, settings
from tests.integration.test_portfolio_api import FakePrices
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, Timeframe, ms_to_datetime
from valtrixo.db import decision_repo as drepo
from valtrixo.db import onchain_repo as orepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import AssetDecision, CoinDay, CoinSource, PortfolioAsset, SetupRecord
from valtrixo.db.session import create_engine
from valtrixo.decision import evaluate as ev
from valtrixo.decision import longterm as lt
from valtrixo.market.onchain import CoinDay as Day
from valtrixo.market.onchain import OnchainError, OnchainService
from valtrixo.signals.bars import Bars
from valtrixo.worker import Supervisor

pytestmark = pytest.mark.integration
R, W = ({"Authorization": f"Bearer {x}"} for x in (READ, WRITE))


# ------------------------------------------------------------------------------------------ the source
class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> int:
        return int(self.at.timestamp() * 1000)


TODAY = datetime(2026, 12, 24, tzinfo=UTC)


def filled(until: datetime, days: int = 30) -> FakeCoinMetrics:
    api = FakeCoinMetrics()
    for day in days_before(until, days):
        api.put("btc", "CapMVRVCur", day, 0.95)
        for coin, cap in (("btc", 1.3e12), ("eth", 2e11)):
            api.put(coin, "CapMrktEstUSD", day, cap)
            api.put(coin, "ReferenceRateUSD", day, 3000)
    return api


async def test_fundamentals_are_fetched_when_a_finished_day_is_missing(world: World) -> None:  # noqa: F811
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="OLDCOIN"))  # Coin Metrics does not have it
    api, clock = filled(TODAY - timedelta(days=1)), Clock(TODAY + timedelta(hours=1))
    service = OnchainService(Settings(), world.sessions, api.client(), clock)
    assert await service.tick() > 0
    # always the whole universe, so that the request says nothing about what is held
    assert [r["assets"] for r in api.requests] == ["btc", "eth,oldcoin"]
    async with world.sessions() as s:
        assert max((await orepo.mvrv(s, "BTC", TODAY - timedelta(days=9))).values()) == 0.95
        assert await orepo.asked(s) == {"BTC", "ETH", "OLDCOIN"}
    assert await service.tick() == 0 and len(api.requests) == 2  # not more often than every half hour

    # yesterday's values come out later in the day; from then on nothing is asked until the next one
    clock.at += timedelta(hours=1)
    await service.tick()
    assert [r["assets"] for r in api.requests[2:]] == ["btc,eth,oldcoin"]
    assert api.requests[-1]["start_time"] == f"{TODAY - timedelta(days=9):%Y-%m-%d}"
    api.values = filled(TODAY).values
    clock.at += timedelta(hours=1)
    assert await service.tick() > 0
    n = len(api.requests)
    clock.at += timedelta(hours=5)
    assert await service.tick() == 0 and len(api.requests) == n
    assert service.status()["newest"].startswith("2026-12-23") and service.status()["error"] is None


async def test_a_source_that_fails_is_asked_less_often_and_keeps_what_there_is(world: World) -> None:  # noqa: F811
    api, clock = filled(TODAY), Clock(TODAY + timedelta(hours=1))
    service = OnchainService(Settings(), world.sessions, api.client(), clock)
    await service.tick()
    clock.at += timedelta(days=1)
    api.status = 503
    assert await service.tick() == 0 and "503" in service.status()["error"]
    n = len(api.requests)
    clock.at += timedelta(minutes=5)
    await service.tick()
    assert len(api.requests) == n
    clock.at += timedelta(minutes=6)
    await service.tick()
    assert len(api.requests) == n + 1
    async with world.sessions() as s:
        assert len(await orepo.days(s, "BTC", TODAY - timedelta(days=60))) == 30
    off = OnchainService(Settings(ONCHAIN_ENABLED=False), world.sessions, api.client(), clock)
    assert await off.tick() == 0 and len(api.requests) == n + 1


async def test_a_slow_or_broken_source_never_holds_up_the_worker(migrated_db: str) -> None:
    sup = Supervisor(Settings(DATABASE_URL=migrated_db))
    calls, go = [], asyncio.Event()

    async def tick() -> int:
        calls.append(1)
        await go.wait()
        raise RuntimeError("database gone")

    sup.onchain.tick = tick  # type: ignore[method-assign]
    for _ in range(3):
        sup._fetch_onchain()
        await asyncio.sleep(0)
    assert len(calls) == 1  # one at a time, and the loop went on
    go.set()
    assert sup._onchain_task is not None
    await sup._onchain_task  # its error is logged, not raised
    sup._fetch_onchain()
    await asyncio.sleep(0)
    assert len(calls) == 2
    await asyncio.gather(sup._onchain_task)
    await sup.onchain.aclose()
    await sup.db.dispose()


async def test_a_missing_value_does_not_remove_the_one_there_is(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as s, s.begin():
        await orepo.store(s, [Day("BTC", TODAY, 1.0, 2.0, 0.9, 5.0)])
        await orepo.store(s, [Day("BTC", TODAY, 1.1, None, None, 6.0)])
    async with sessions() as s:
        (d,) = await orepo.days(s, "BTC", TODAY)
        assert (d.price, d.market_cap, d.mvrv, d.active_addresses) == (1.1, 2.0, 0.9, 6.0)


# ------------------------------------------------------------------------------------- held coins
async def btc(w: World, closes: Any, mvrv: Any) -> None:
    """BTC's daily closes up to yesterday, and its MVRV on the same days."""
    c = np.asarray(closes, dtype=float)
    today = w.now // DAY_MS * DAY_MS
    t = today - DAY_MS * np.arange(len(c), 0, -1, dtype=np.int64)
    b = Bars(Timeframe.D1, t, c, c * 1.01, c * 0.99, c, np.ones(len(c)))
    async with w.sessions() as s, s.begin():
        await repo.upsert_closed_candles(s, to_candles("BTCUSDT", b), await repo.asset_ids(s))
        values = np.broadcast_to(np.asarray(mvrv, dtype=float), len(c))
        days = [Day("BTC", ms_to_datetime(int(x)), mvrv=float(v)) for x, v in zip(t, values, strict=True)]
        await orepo.store(s, days)


async def report(w: World, verdict: str = "passed", **details: Any) -> None:
    ways = {k: {"won": 0.5} for k in lt.WAYS}
    ranges = [{"days": d, "inside": 0.84, "passed": d != 180, "cases": 900} for d in lt.RANGE_DAYS]
    row = {
        "buys": 900,
        "from": 0,
        "to": w.now,
        "ways": ways,
        "verdict": verdict,
        "ranges": ranges,
        "spells": [],
    }
    async with w.sessions() as s, s.begin():
        await drepo.add_records(s, [ev.holding_row(row | details)])


async def purpose(w: World, value: str | None, asset: str = "ETH") -> None:
    async with w.sessions() as s, s.begin():
        await s.execute(update(PortfolioAsset).where(PortfolioAsset.asset == asset).values(purpose=value))


async def held(w: World) -> Any:
    d = await w.decision("spot", "ETHUSDT", "holding")
    assert d is not None
    return d


FALLING = np.linspace(200, 100, 420)


async def test_what_a_coin_is_held_for_decides_its_advice(world: World) -> None:  # noqa: F811
    """Bought far above today's price: the general advice sells, the long-term rule looks at BTC."""
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="ETH"))
        s.add(buy(world, "2", world.price() * 2.5, 60))
    await btc(world, FALLING, 0.95)
    await report(world)
    await world.engine.process(world.last)
    d = await held(world)
    assert d.decision == "FULL_SELL" and d.details["purpose"] is None
    assert any("Tujuan koin ini belum kamu pilih" in x for x in d.risks)

    await purpose(world, "long")
    await world.step()
    d = await held(world)
    assert d.decision == "HOLD" and d.details["market"] == "cheap" and "pegang, bukan jual" in d.reasons[1]
    assert "Saran JUAL SEMUA sebelumnya tidak berlaku lagi" in world.telegram.texts()[-1]
    sent = len(world.telegram.texts())
    async with world.sessions() as s, s.begin():  # as if on another day: the same advice is sent once a day
        await s.execute(text("DELETE FROM notification_log"))

    # BTC is not cheap any more, but still below its average
    await btc(world, FALLING, np.concatenate([np.full(400, 0.95), np.full(20, 1.3)]))
    await world.step()
    d = await held(world)
    assert d.decision == "FULL_SELL" and d.details["sell_pct"] == 1.0
    assert "JUAL SEMUA ETH" in world.telegram.texts()[-1] and len(world.telegram.texts()) == sent + 1

    await purpose(world, "keep")
    await world.step()
    d = await held(world)
    assert d.decision == "HOLD" and "Kamu pilih Simpan" in d.reasons[0]
    await purpose(world, "short")
    await world.step()
    d = await held(world)
    assert d.decision == "FULL_SELL" and d.details["purpose"] == "short"
    assert not any("belum kamu pilih" in x for x in d.risks)


async def test_a_rule_without_a_passed_test_only_informs(world: World) -> None:  # noqa: F811
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="ETH", purpose="long"))
        s.add(buy(world, "2", world.price(), 60))
    mvrv = np.full(420, 1.3)
    mvrv[-30:-2] = 0.95
    await btc(world, FALLING, mvrv)  # cheap for a month until yesterday's close
    await report(world, "failed")
    await world.engine.process(world.last)
    d = await held(world)
    assert d.decision == "HOLD" and "belum lolos uji" in d.risks[0]
    (told,) = world.telegram.texts()
    assert "Jangka panjang: di luar pasar dulu" in told and "ini info, bukan saran" in told and "ETH" in told
    await world.step()
    assert len(world.telegram.texts()) == 1


async def test_who_sold_hears_when_to_come_back(world: World) -> None:  # noqa: F811
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="ETH", purpose="long"))
        s.add(PortfolioAsset(asset="BTC", purpose="keep"))
        s.add(buy(world, "2", world.price(), 60))
        s.add(buy(world, "2", world.price(), 30, kind="SELL"))
    mvrv = np.full(420, 1.3)
    mvrv[-2:] = 0.95
    await btc(world, FALLING, mvrv)
    await report(world)
    await world.engine.process(world.last)
    (told,) = world.telegram.texts()
    assert "Jangka panjang: boleh pegang lagi" in told and "ETH" in told and "harga masih bisa turun" in told
    await world.step()
    assert len(world.telegram.texts()) == 1

    # an old change is no news: nothing is sent when the engine sees it for the first time
    async with world.sessions() as s, s.begin():
        await s.execute(text("DELETE FROM notification_log"))
    await btc(world, FALLING, 0.95)
    await world.step()
    assert len(world.telegram.texts()) == 1


async def test_late_data_keeps_the_advice_there_is(world: World) -> None:  # noqa: F811
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="ETH", purpose="long"))
        s.add(buy(world, "2", world.price(), 60))
    await report(world)
    await btc(world, FALLING, 1.3)
    await world.engine.process(world.last)
    assert (await held(world)).decision == "FULL_SELL"
    async with world.sessions() as s, s.begin():
        await s.execute(text("DELETE FROM coin_days"))
    out = await world.step()
    assert (await held(world)).decision == "FULL_SELL"
    assert "data BTC telat" in str(out["decisions"]["holdings"]["stale"])
    # chosen while nothing is known: no advice to sell is made up, and none of another rule stays
    await purpose(world, "short")
    await world.step()
    await purpose(world, "long")
    async with world.sessions() as s, s.begin():
        await s.execute(update(AssetDecision).values(details={"purpose": "short"}))
    await world.step()
    d = await held(world)
    assert d.decision == "HOLD" and "tidak ada saran jual" in d.reasons[1]


# -------------------------------------------------------------------------------------------------- api
async def test_the_page_sets_the_purpose_and_reads_the_long_view(world: World) -> None:  # noqa: F811
    async with world.sessions() as s, s.begin():
        s.add(PortfolioAsset(asset="ETH"))
        s.add(buy(world, "2", world.price(), 60))
        now = ms_to_datetime(world.now // DAY_MS * DAY_MS)
        price = 0.0
        d1 = await repo.get_closed_candles(s, "ETHUSDT", Timeframe.D1, limit=400, end_ms=world.now - DAY_MS)
        price = float(d1[-1].close)
        days = [
            Day("ETH", ms_to_datetime(c.open_time), float(c.close), 2e11, 0.8, 5e5)
            for c in d1  # Binance's own closes: the same coin
        ]
        await orepo.store(s, days)
    await btc(world, FALLING, 0.95)
    api_settings = Settings(API_READ_TOKEN=READ, API_WRITE_TOKEN=WRITE, API_WS_TICKET_SECRET="s" * 32)
    app = create_app(api_settings, world.sessions, FakePrices())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        path = "/api/portfolio/assets/ETH"
        assert (await api.get(path, headers=R)).json()["holding"]["purpose"] is None
        assert (await api.patch(path, headers=W, json={"purpose": "forever"})).status_code == 422
        assert (await api.patch(path, headers=R, json={"purpose": "long"})).status_code == 403
        got = await api.patch(path, headers=W, json={"purpose": "long"})
        assert got.json()["holding"]["purpose"] == "long"
        noted = await api.patch(path, headers=W, json={"note": "simpanan"})
        assert noted.json()["holding"]["purpose"] == "long"  # left out: kept
        early = (await api.get(f"{path}/outlook", headers=R)).json()
        await report(world)
        o = (await api.get(f"{path}/outlook", headers=R)).json()
        assert (await api.get("/api/portfolio/assets/NOPE/outlook", headers=R)).status_code == 404
        assert (await api.get(f"{path}/outlook")).status_code == 401
    assert early["ranges"] == [] and early["test"] is None and early["market"]["kind"] == "cheap"
    assert o["market"]["hold"] and o["market"]["mvrv"] == 0.95 and o["market"]["distance_pct"] < 0
    # only ranges whose accuracy was measured and good enough
    assert o["price"] == pytest.approx(price) and o["test"]["verdict"] == "passed"
    if o["volatility_pct"] is not None:
        assert [x["days"] for x in o["ranges"]] == [90, 365]
        assert all(x["low"] < o["price"] < x["high"] and x["inside"] == 0.84 for x in o["ranges"])
    f = o["fundamentals"]
    assert f["size"] == "large" and f["mvrv"] == 0.8 and f["supply_change_pct"] is None
    assert datetime.fromisoformat(f["as_of"]) == now - timedelta(days=1)


# ----------------------------------------------------------------------------------------- the weekly test
async def test_the_rule_is_tested_every_week_and_a_failed_download_keeps_the_last_result(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = MIDNIGHT - 500 * DAY_MS
    monkeypatch.setattr(ev.mo, "WEEKS_START", start)
    monkeypatch.setattr(ev.mo, "MARKET_DAYS", 20)
    monkeypatch.setattr(ev, "DAILY_WARMUP_DAYS", 40)
    s = settings(tmp_path, FUTURES_ENABLED=False, ONCHAIN_ENABLED=True)
    async with sessions() as session:
        a = await ev.assumptions_from(session, s)
    history: Any = History(0.5, MIDNIGHT)

    async def mvrv() -> dict[int, float]:
        return {start + i * DAY_MS: 1.5 for i in range(-60, 500)}

    options: dict[str, Any] = {"assumptions": a, "end": MIDNIGHT, "history": history, "only": "holdings"}
    assert await ev.evaluate(s, sessions, **options, mvrv=mvrv) == ([], [])

    async def rows() -> list[SetupRecord]:
        async with sessions() as session:
            return list((await session.execute(select(SetupRecord))).scalars())

    (row,) = await rows()
    assert (row.strategy_key, row.engine_version, row.tier) == (lt.KEY, lt.VERSION, "report")
    assert row.details["coins"] == 12 and row.details["delisted_coins"] == 1 and row.details["buys"] > 0
    assert row.details["ways"] and "pembelian" in ev.describe_holding(row.details)
    await ev.evaluate(s, None, **options, mvrv=mvrv)  # a dry run stores nothing

    async def down() -> dict[int, float]:
        raise OnchainError("Coin Metrics menjawab HTTP 503")

    await ev.evaluate(s, sessions, **options, mvrv=down)
    assert [r.id for r in await rows()] == [row.id]


# ---------------------------------------------------------------------------------------------- database
def test_the_downgrade_removes_only_what_it_added(migrated_db: str) -> None:
    async def run(sql: str) -> list[Any]:
        engine = create_engine(Settings(DATABASE_URL=migrated_db))
        try:
            async with engine.begin() as c:
                result = await c.execute(text(sql))
                return [tuple(r) for r in result.all()] if result.returns_rows else []
        finally:
            await engine.dispose()

    asyncio.run(run("DELETE FROM portfolio_assets"))
    asyncio.run(run("INSERT INTO portfolio_assets (asset, purpose, note) VALUES ('ETH','long','x')"))
    cfg = Config(str(ENGINE_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = migrated_db
    try:
        command.downgrade(cfg, "0015")
        assert asyncio.run(run("SELECT asset, note FROM portfolio_assets")) == [("ETH", "x")]
        assert asyncio.run(run("SELECT to_regclass('coin_days'), to_regclass('coin_sources')")) == [
            (None, None)
        ]
    finally:
        command.upgrade(cfg, "head")
    assert asyncio.run(run("SELECT purpose FROM portfolio_assets")) == [(None,)]  # not chosen again
    asyncio.run(run("DELETE FROM portfolio_assets"))
    assert CoinDay.__tablename__ == "coin_days" and CoinSource.__tablename__ == "coin_sources"
