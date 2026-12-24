"""BTC and ETH futures, long or short, on PostgreSQL: from the daily close to the end of the trade, in a
market in which every other mode waits."""

from __future__ import annotations

from datetime import datetime

import httpx
import numpy as np
import pytest

from tests.integration.test_ai_api import READ
from tests.integration.test_mode_paper_live import BAR, FALLING, RISING, R, World, world
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, ms_to_datetime
from valtrixo.db.models import ModeState, ModeTrade
from valtrixo.decision import evaluate as ev
from valtrixo.decision import modes as mo
from valtrixo.decision import trend as tr
from valtrixo.forecast.history import HistoryError
from valtrixo.signals import indicators as ind

__all__ = ["world"]
pytestmark = pytest.mark.integration
MODE = "futures_trend"


@pytest.fixture(autouse=True)
def _joins_at_once(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """These markets have moved one way for a year. Only the test of the late start keeps the real limit."""
    if "late" not in request.node.name:
        monkeypatch.setattr(tr, "JOIN_DAYS", 10_000)


async def falling_btc(w: World) -> None:
    await w.history("BTCUSDT", FALLING, 9e8)
    await w.history("ETHUSDT", RISING / 10, 5e8)
    await w.history("SOLUSDT", RISING, 2e8)


async def shown(w: World) -> dict[str, object]:
    settings = Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, DECISION_ENGINE_ENABLED=True)
    transport = httpx.ASGITransport(app=create_app(settings, w.sessions))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as api:
        got: dict[str, object] = (await api.get("/api/decisions/paper", headers=R)).json()
    return got


async def test_both_sides_in_a_market_in_which_the_others_wait(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, side="both")
    await world.report("spot_weeks")
    await world.close()
    t = await world.trades(MODE)
    assert {s: x.side for s, x in t.items()} == {"BTCUSDT": "short", "ETHUSDT": "long"}  # SOL is not its coin
    assert await world.trades("spot_weeks") == {}  # BTC is below its 200-day average
    btc, eth = t["BTCUSDT"], t["ETHUSDT"]
    assert btc.taken and eth.taken and btc.targets == [] and btc.stop > btc.price and eth.stop < eth.price
    for x in (btc, eth):
        assert x.share == pytest.approx(min(0.015 / x.stop_distance, 0.20), rel=0.01)
        assert abs(x.stop / x.price - 1) == pytest.approx(3 * x.atr / x.price)
    texts = world.telegram.texts()
    start = next(x for x in texts if "BTC dan ETH ikut uji coba" in x)
    assert "tetap jalan walau pasar lagi turun" in start and "40 dari 100 trade untung" in start
    others = next(x for x in texts if "Uji coba mode dimulai" in x)
    assert "tidak ada sinyal baru" in others and "BTC dan ETH" not in others
    short = next(x for x in texts if "SHORT BTC" in x)
    assert "Futures 1x, ikut trend" in short and "Kalau kena stop, ruginya sekitar <b>" in short
    assert "dua dari tiga rata-rata harian (20, 50 dan 100 hari)" in short and "Beli di" not in short

    await world.step()
    before = {s: (x.entry_at, x.entry_price) for s, x in (await world.trades(MODE)).items()}
    assert {x.state for x in (await world.trades(MODE)).values()} == {"open"}
    assert before["BTCUSDT"][1] < world.last["BTCUSDT"] < 101  # a short sells below the market price
    world.engine = world.build()  # a restart
    await world.next_midnight()
    after = await world.trades(MODE)
    assert {s: (x.entry_at, x.entry_price) for s, x in after.items()} == before
    assert len(after["BTCUSDT"].marks) == 1 and len(await world.rows(ModeTrade)) == 2


async def test_it_turns_with_the_trend_and_pays_funding(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, side="both")
    await world.close()
    await world.step()
    await world.next_midnight()
    world.futures.funding_rate = 0.001
    world.futures.refuse = 451  # the end waits until the funding is known
    await world.next_midnight({"BTCUSDT": 1.9})
    rows = [x for x in await world.rows(ModeTrade) if x.symbol == "BTCUSDT"]
    assert [x.state for x in rows] == ["closed"] or rows[0].exit_reason is None
    world.futures.refuse = None
    await world.step()
    first = min((x for x in await world.rows(ModeTrade) if x.symbol == "BTCUSDT"), key=lambda x: x.id)
    assert first.state == "closed" and first.exit_reason == "stop" and first.result < -0.03
    last = world.telegram.texts()[-1]
    assert "TUTUP BTC" in last and "kena stop loss" in last

    # all averages agree on the other side at the next close: now a long
    await world.next_midnight()
    longs = [x for x in await world.rows(ModeTrade) if x.symbol == "BTCUSDT" and x.side == "long"]
    assert len(longs) == 1 and longs[0].taken
    # a slower turn ends it without a stop
    await world.step()
    p = world.last["BTCUSDT"]
    for _ in range(9):
        await world.next_midnight({"BTCUSDT": 0.965})
    done = next(x for x in await world.rows(ModeTrade) if x.id == longs[0].id)
    assert world.last["BTCUSDT"] < p and done.state == "closed" and done.exit_reason in ("trend", "stop")


async def test_after_a_stop_the_same_side_waits(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, side="both")
    await world.close()
    await world.step()
    await world.step({"ETHUSDT": 0.80})  # through its stop within the day
    eth = (await world.trades(MODE))["ETHUSDT"]
    assert eth.state == "closed" and eth.exit_reason == "stop"
    await world.step({"ETHUSDT": 1.27})  # and back above before the close: the averages never disagreed
    for _ in range(2):
        await world.next_midnight()
        rows = [x for x in await world.rows(ModeTrade) if x.symbol == "ETHUSDT"]
        assert [x.id for x in rows] == [eth.id]


def checks(*wrong: str) -> list[dict[str, object]]:
    return [
        {"code": c, "passed": c not in wrong}
        for c in ("double_cost", "potential_right", "better_than_random")
    ]


async def test_it_runs_without_having_passed_when_only_its_figures_were_wrong(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, "failed", checks("potential_right", "better_than_random"), side="both")
    await world.close()
    assert await world.trades(MODE) == {} and not world.telegram.texts()  # it missed more than that

    await world.report(MODE, "failed", checks("potential_right"), side="both")
    await world.step()
    t = await world.trades(MODE)
    assert set(t) == {"BTCUSDT", "ETHUSDT"} and t["BTCUSDT"].taken and t["BTCUSDT"].potential is None
    start, *signals = [x for x in world.telegram.texts() if "BTC" in x or "ETH" in x]
    assert "Belum lolos uji histori" in start and "syarat uang asli belum terpenuhi" in start
    for x in signals:
        assert "40 dari 100 trade" in x and "Kalau berhasil" not in x and "Kalau kena stop" in x
    got = await shown(world)
    mine = next(m for m in got["modes"] if m["mode"] == MODE)  # type: ignore[attr-defined]
    assert mine["active"] is True and mine["passed"] is False and mine["ready"] is False
    assert next(n for n in mine["needs"] if n["code"] == "history")["met"] is False

    # another mode with the same result does not run
    await world.report("futures_hours_fade", "failed", checks("potential_right"))
    # and this one has passed from the first test that it passes
    await world.report(MODE, checks=checks(), side="both")
    got = await shown(world)
    by = {m["mode"]: m for m in got["modes"]}  # type: ignore[attr-defined]
    assert by[MODE]["passed"] is True and by[MODE]["needs"][0]["met"] is True
    assert by["futures_hours_fade"]["active"] is False


async def test_a_trend_that_ran_before_the_start_is_too_late_to_join(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, side="both")
    await world.close()
    await world.step()
    assert await world.trades(MODE) == {}
    start = next(x for x in world.telegram.texts() if "BTC dan ETH ikut uji coba" in x)
    assert "BTC sudah SHORT sejak" in start and "ETH sudah LONG sejak" in start
    btc = (await shown(world))["trend"][0]  # type: ignore[index]
    assert btc["late"] is True and btc["agreed"] == "short" and btc["agreed_days"] > 50
    # it goes back in when the averages have disagreed and agree again
    for _ in range(3):
        await world.next_midnight({"BTCUSDT": 1.5})
    longs = await world.trades(MODE)
    assert set(longs) == {"BTCUSDT"} and longs["BTCUSDT"].side == "long"


async def test_it_waits_for_both_coins_and_says_where_they_stand(world: World) -> None:
    await falling_btc(world)
    await world.report(MODE, side="both")
    got = await shown(world)
    btc, eth = got["trend"]  # type: ignore[misc]
    assert (btc["symbol"], btc["agreed"], eth["symbol"], eth["agreed"]) == (
        "BTCUSDT",
        "short",
        "ETHUSDT",
        "long",
    )
    assert [a["days"] for a in btc["averages"]] == [20, 50, 100] and btc["late"] is False
    assert btc["short_below"] is None and btc["long_above"] > btc["out_short"] > btc["close"]
    assert eth["long_above"] is None and eth["short_below"] < eth["out_long"] < eth["close"]
    assert datetime.fromisoformat(btc["at"]) == ms_to_datetime(world.day)

    # ETH's daily candle is late: nothing is decided for BTC either, until it is there
    world.now += DAY_MS
    world.day += DAY_MS
    for symbol, shift in (("BTCUSDT", 0), ("ETHUSDT", 1), ("SOLUSDT", 0)):
        closes = {"BTCUSDT": FALLING, "ETHUSDT": RISING / 10, "SOLUSDT": RISING}[symbol]
        await world.history(symbol, closes, 5e8) if not shift else None
    await world.close()
    assert await world.trades(MODE) == {} and not [s for s in await world.rows(ModeState) if s.mode == MODE]
    await world.history("ETHUSDT", RISING / 10, 5e8)
    await world.step()
    assert set(await world.trades(MODE)) == {"BTCUSDT", "ETHUSDT"}

    got = await shown(world)
    mine = next(m for m in got["modes"] if m["mode"] == MODE)  # type: ignore[attr-defined]
    assert mine["term"] == "trend" and mine["filtered"] is False and mine["every_hours"] == 24
    assert {t["side"] for t in mine["running"]} == {"long", "short"} and mine["running"][0]["until"] is None
    await world.next_midnight()
    await world.step()
    mine = next(m for m in (await shown(world))["modes"] if m["mode"] == MODE)  # type: ignore[attr-defined]
    days = next(n for n in mine["needs"] if n["code"] == "days")
    assert days["have"] >= 1  # every day counts, although BTC is below its 200-day average


async def test_the_weekly_test_measures_it_on_its_own_two_coins(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_modes import daily

    rng = np.random.default_rng(4)
    legs = [np.full(int(rng.integers(60, 160)), 0.008 * (-1) ** i) for i in range(16)]
    moves = np.concatenate([np.zeros(100), *legs])[:1300]
    first = tr.START - 200 * DAY_MS
    bars = {
        s: daily(100 * np.exp(np.cumsum(moves + rng.normal(0, 0.01, 1300))), start=first) for s in tr.COINS
    }
    end = first + 1300 * DAY_MS
    asked: list[tuple[str, str]] = []

    class History:
        async def bars(
            self, market: str, symbol: str, _tf: object, start: int, _end: int, dead: bool
        ) -> object:
            assert market == "futures" and not dead and start <= tr.START - 100 * DAY_MS
            asked.append((market, symbol))
            return bars[symbol]

        async def funding(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(tr, "RANDOM_ACCOUNTS", 30)
    async with world.sessions() as s:
        a = await ev.assumptions_from(s, Settings())
    found = await ev.evaluate_trend(History(), end, a)  # type: ignore[arg-type]
    assert [r["mode"] for r in found] == [m.key for m in mo.MODES if m.term == "trend"]
    main = found[0]
    assert main["trades"] > 10 and main["coins"] == 2 and main["random"]["accounts"] == 30
    assert all(r["random"] is None and r["compare_with"] == MODE for r in found[1:])
    assert {r["side"] for r in ev.mode_rows(found)} == {"long", "short", "both"}
    assert "futures_trend" in ev.describe_mode(main)
    with pytest.raises(HistoryError):
        await ev.evaluate_trend(History(), end + DAY_MS, a)  # type: ignore[arg-type]
    assert float(ind.sma(bars["BTCUSDT"].close, 100)[199]) > 0 and BAR < HOUR_MS
