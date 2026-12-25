"""The Risk Engine on PostgreSQL: which live signals the owner is still told of, what is kept of the others,
and that PAPER never notices it (docs/RISK_MANAGEMENT.md)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.factories import D
from tests.integration.conftest import clean
from tests.integration.test_ai_api import READ
from tests.integration.test_decisions import World, buy, journal
from tests.integration.test_decisions import world as world  # the fixture
from tests.integration.test_mode_paper_live import furnished, healthy
from tests.integration.test_signals import FiresAt as FiresOn
from tests.synthetic import trending_15m
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import HOUR_MS, Timeframe, ms_to_datetime
from valtrixo.db.models import (
    AssetDecision,
    FuturesCandle,
    LiveStrategy,
    MarketCandle,
    ModeState,
    ModeTrade,
    NotificationLog,
    PortfolioAsset,
    RiskSettings,
    Signal,
    SignalEvent,
    TradingJournal,
)
from valtrixo.decision import modes as mo
from valtrixo.decision import trend as tr
from valtrixo.paper import live as pl
from valtrixo.paper.live import ensure_live_rows
from valtrixo.risk import engine as re_
from valtrixo.risk import status
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import STRATEGIES

pytestmark = pytest.mark.integration
BAR = Timeframe.M15.milliseconds
PLAN = {
    "stop_pct": 0.03,
    "take_profits": [{"pct": 0.02, "fraction": 0.5}, {"pct": 0.08, "fraction": 0.5}],
    "trail_pct": None,
    "breakeven_after_tp1": True,
    "max_hold_hours": 48,
    "stop_mode": "pct",
}


async def go_live(
    world: World, *, on: bool = True, up: str = "futures", alerts: bool = True, **risk: Any
) -> None:
    """Both strategies switched on by the owner, on every coin: LONG on ``up``, SHORT on futures."""
    async with world.sessions() as s, s.begin():
        rows = await ensure_live_rows(s)
        for key, market in (("test_up", up), ("test_down", "futures")):
            rows[key].enabled, rows[key].market = True, market
            rows[key].exit_plan, rows[key].alerts = PLAN, alerts
        values = {"trading_capital": D(1000), "risk_per_trade_pct": D(1)} | risk
        await s.execute(update(RiskSettings).where(RiskSettings.is_active).values(**values))
    world.engine = world.build(RISK_ENGINE_ENABLED=on)


async def fire(world: World, *ways: str) -> dict[str, Any]:
    """The step of the newest candle, on which the strategies in ``ways`` find a setup on both coins."""
    world.up.targets = {world.last} if "long" in ways else set()
    world.down.targets = {world.last} if "short" in ways else set()
    return await world.engine.process(world.last)


async def an_hour(world: World, n: int = 1) -> None:
    for _ in range(4 * n):
        await world.step()


async def said(world: World) -> list[tuple[str, str, list[str]]]:
    """(side, state, why it was held back) of every signal."""
    out = []
    for s in await world.rows(Signal):
        v = re_.verdict_of(s)
        assert v is not None and v["held"] == bool(v["reasons"])
        out.append((s.side, s.state, [r["code"] for r in v["reasons"]]))
    return out


async def why(world: World) -> list[list[str]]:
    return [codes for _, _, codes in await said(world)]


async def ways(world: World) -> dict[str, list[list[str]]]:
    """Why the signals of each direction were held back, ETH first."""
    out: dict[str, list[list[str]]] = {}
    for side, _, codes in await said(world):
        out.setdefault(side, []).append(codes)
    return out


async def coin(
    world: World, purpose: str | None, invalidation: float | None, quantity: str, name: str = "ETH"
) -> None:
    async with world.sessions() as s, s.begin():
        price = world.price(f"{name}USDT")
        at = D(round(invalidation, 4)) if invalidation else None
        s.add(PortfolioAsset(asset=name, purpose=purpose, invalidation_price=at))
        s.add(buy(world, quantity, price, 3, asset=name))


# ------------------------------------------------------------------------------------ 3% per direction
async def test_each_direction_may_lose_three_percent(world: World) -> None:
    await go_live(world, risk_per_trade_pct=D("1.6"))
    out = await fire(world, "long", "short")
    # LONG has taken nothing of what SHORT may lose, and the other way round
    assert await ways(world) == {"long": [[], ["direction_limit"]], "short": [[], ["direction_limit"]]}
    assert out["risk_engine"] == {"checked": 4, "held": 2} and out["new_signals"] == 4
    texts = world.telegram.texts()
    assert len(texts) == 2 and not any("BTC</b>" in t for t in texts)
    for side in ("LONG", "SHORT"):
        (text,) = (t for t in texts if f"{side} ETH" in t)
        assert re.search(rf"<b>Risk Engine</b>\nTotal risiko {side} jadi 1\.\d+% modal, batasnya 3%\.", text)
    for s in await world.rows(Signal):
        v = re_.verdict_of(s)
        assert v is not None and v["told"] is not v["held"]
        if v["held"]:
            assert f"Total risiko {s.side.upper()} jadi 3." in v["reasons"][0]["text"]


async def test_the_limit_can_be_set(world: World) -> None:
    await go_live(world, risk_per_trade_pct=D("1.6"))
    world.engine = world.build(RISK_ENGINE_ENABLED=True, RISK_DIRECTION_LIMIT_PCT=4)
    await fire(world, "long")
    assert await why(world) == [[], []]


async def test_journal_positions_use_up_their_own_direction(world: World) -> None:
    p = world.price()
    await go_live(world)
    # 0.8 x 3% of the price is about 2.4% of the 1,000 USDT, at a price near 100
    size = D(round(24 / (p * 0.0319), 4))
    await journal(world, side="long", quantity=size, stop_loss=D(round(p * 0.97, 4)))
    await fire(world, "long", "short")
    assert await ways(world) == {"long": [["direction_limit"]] * 2, "short": [[], []]}


async def test_a_paper_journal_entry_is_nobodys_money(world: World) -> None:
    await go_live(world)
    await journal(world, is_paper=True, quantity=D(1000), stop_loss=None)
    now = ms_to_datetime(world.now)
    await journal(world, is_paper=True, exit_time=now, exit_price=D(1), realized_pnl=D(-500))
    await fire(world, "long")
    assert await why(world) == [[], []]


async def test_sent_signals_count_until_their_entry_window_is_over(world: World) -> None:
    await go_live(world, risk_per_trade_pct=D(2))
    async with world.sessions() as s, s.begin():  # one coin at a time
        await s.execute(
            update(LiveStrategy).where(LiveStrategy.strategy_key == "test_down").values(enabled=False)
        )
    await fire(world, "long")
    assert await why(world) == [[], ["direction_limit"]], "ETH was sent, BTC would make it 4%"
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
        assert [(p.source, p.symbol) for p in book.positions] == [("signal", "ETHUSDT")]
        later = ms_to_datetime(world.now + 4 * HOUR_MS)
        assert (await re_.load_book(session, world.engine.settings, later)).positions == []
    # recorded in the journal: counted there, with the size that was really taken, and not twice
    p = world.price()
    await journal(
        world, quantity=D("0.1"), entry_time=ms_to_datetime(world.now), stop_loss=D(round(p * 0.97, 4))
    )
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
        assert [(x.source, x.symbol) for x in book.positions] == [("journal", "ETHUSDT")]


async def test_signals_nobody_is_told_of_use_up_nothing(world: World) -> None:
    await go_live(world, alerts=False, risk_per_trade_pct=D(2))
    await fire(world, "long")
    assert await why(world) == [[], []] and world.telegram.texts() == []


# ------------------------------------------------------------------------------------------ Portfolio
async def test_a_short_term_coin_counts_with_its_invalidation_price(world: World) -> None:
    await go_live(world, up="spot", max_portfolio_exposure_pct=D(100))
    p = world.price()
    await coin(world, "short", p * 0.9, str(round(250 / p, 6)))  # 250 USDT, 10% to the invalidation price
    await fire(world, "long")
    v = re_.verdict_of((await world.rows(Signal))[0])
    # 25 USDT of price and 0.15% of what the sale brings in; the buying fee is in the average price already
    assert v is not None and v["before_pct"] == "2.53" and v["reasons"][0]["code"] == "direction_limit"
    assert v["warnings"] == [] and world.telegram.texts() == []


async def test_a_short_term_coin_without_an_invalidation_price_only_warns(world: World) -> None:
    await go_live(world, max_portfolio_exposure_pct=D(100))
    await coin(world, "short", None, str(round(250 / world.price(), 6)))
    await fire(world, "short", "long")
    assert await why(world) == [[], [], [], []]
    text = next(t for t in world.telegram.texts() if "LONG ETH" in t)
    assert "Total risiko LONG jadi 1% modal" in text
    assert "ETH di Portfolio belum punya harga invalidasi, jadi risikonya belum ikut dihitung." in text


async def test_a_coin_without_a_purpose_counts_as_short_term_and_says_so(world: World) -> None:
    await go_live(world, max_portfolio_exposure_pct=D(100))
    p = world.price()
    await coin(world, None, p * 0.9, str(round(250 / p, 6)))
    await fire(world, "long")
    v = re_.verdict_of((await world.rows(Signal))[0])
    assert v is not None and v["before_pct"] == "2.53"
    assert v["warnings"] == ["ETH belum dipilih tujuannya di Portfolio, jadi dihitung jangka pendek."]


@pytest.mark.parametrize("purpose", ["long", "keep"])
async def test_a_long_term_coin_is_exposure_on_paper_only(world: World, purpose: str) -> None:
    await go_live(world)
    p = world.price()
    # far more than the capital, far under its invalidation price: neither may matter
    await coin(world, purpose, p * 2, str(round(5000 / p, 6)))
    await fire(world, "long")
    assert await why(world) == [[], []]
    v = re_.verdict_of((await world.rows(Signal))[0])
    assert v is not None and v["before_pct"] == "0" and v["warnings"] == []
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
    assert float(book.long_term()) == pytest.approx(5000, rel=0.01)
    assert all(x.source == "signal" for x in book.positions if not x.long_term)


async def test_what_was_bought_for_a_short_term_signal_counts_in_a_long_term_coin_too(world: World) -> None:
    await go_live(world)
    p, at = world.price(), ms_to_datetime(world.now) - timedelta(hours=6)
    followed = ModeTrade(
        mode="spot_hours",
        version=mo.MODES_VERSION,
        market="spot",
        symbol="ETHUSDT",
        side="long",
        state="open",
        taken=True,
        signal_at=at,
        first_at=at,
        price=p,
        atr=p * 0.05,
        value=0.1,
        share=0.1,
        stop_distance=0.1,
    )
    async with world.sessions() as s, s.begin():
        s.add(followed)
        await s.flush()
        s.add(PortfolioAsset(asset="ETH", purpose="long", invalidation_price=D(round(p * 0.9, 4))))
        s.add(buy(world, str(round(1000 / p, 6)), p / 2, 30))
        s.add(buy(world, str(round(100 / p, 6)), p, 0.2, mode_trade_id=followed.id))
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
    rest, short = book.positions
    assert rest.long_term and rest.risk is None and float(rest.value) == pytest.approx(1000, rel=0.01)
    # 100 USDT from its own price, not from the coin's average: 10% and the costs of both fills
    assert not short.long_term and float(short.risk or 0) == pytest.approx(10.29, abs=0.01)


async def test_a_position_past_its_stop_counts_at_the_price_and_says_so(world: World) -> None:
    await go_live(world)
    p = world.price()
    await journal(
        world,
        entry_price=D(round(p * 1.1, 4)),
        quantity=D(round(100 / p, 4)),
        stop_loss=D(round(p * 1.05, 4)),
    )
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
    (found,) = book.positions
    assert float(found.risk or 0) == pytest.approx(10.2, abs=0.05), "10% down now, not the 5% of the stop"
    assert book.warnings == ["Harga ETH sudah lewat stop loss-nya di Jurnal."]


async def test_spot_in_both_journal_and_portfolio_is_one_position(world: World) -> None:
    await go_live(world)
    p = world.price()
    await coin(world, "short", p * 0.95, str(round(100 / p, 6)))
    await journal(world, market="spot", leverage=None, quantity=D(round(100 / p, 4)))
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
    assert [x.source for x in book.positions] == ["portfolio"]
    assert book.warnings == ["ETH Spot tercatat di Jurnal dan Portfolio. Dihitung sekali, dari Portfolio."]
    # next to a long-term holding the journal's trade is a position of its own
    async with world.sessions() as s, s.begin():
        await s.execute(update(PortfolioAsset).values(purpose="keep"))
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, ms_to_datetime(world.now))
    assert [(x.source, x.long_term) for x in book.positions] == [("portfolio", True), ("journal", False)]
    assert book.warnings == [] and book.risk("long") > 0


# ------------------------------------------------------------------------------------------ daily loss
def midnight(at: datetime) -> datetime:
    return at.replace(hour=0, minute=0, second=0, microsecond=0)


async def test_what_was_closed_today_stops_signals_until_seven_wib(world: World) -> None:
    await go_live(world)
    today = midnight(ms_to_datetime(world.last + BAR))
    closed = {"exit_price": D(1), "entry_time": today - timedelta(days=2)}
    await journal(world, exit_time=today - timedelta(seconds=1), realized_pnl=D(-500), **closed)
    async with world.sessions() as session:
        at = ms_to_datetime(world.last + BAR)
        book = await re_.load_book(session, world.engine.settings, at)
        assert book.lost_today() == 0, "yesterday's loss is yesterday's"
    await journal(world, exit_time=today, realized_pnl=D("-30.5"), **closed)
    await fire(world, "long", "short")
    assert await why(world) == [["daily_loss"]] * 4 and world.telegram.texts() == []
    async with world.sessions() as session:
        book = await re_.load_book(session, world.engine.settings, today + timedelta(days=1))
        assert book.lost_today() == 0, "at 00:00 UTC it starts again"


async def test_an_open_loss_warns_and_does_not_hold_back(world: World) -> None:
    await go_live(world, max_portfolio_exposure_pct=D(100))
    p = world.price()
    # a LONG from 25% higher, with a stop just under the price now: 60 USDT down, SHORT is free
    await journal(
        world,
        entry_price=D(round(p * 1.25, 4)),
        quantity=D(round(240 / p, 4)),
        stop_loss=D(round(p * 0.99, 4)),
    )
    await fire(world, "short")
    assert await why(world) == [[], []]
    text = world.telegram.texts()[0]
    assert "sedang rugi 60" in text and "melewati batas harian 30 USDT" in text


# ------------------------------------------------------------------------------ no stop, no capital, error
async def test_a_position_without_a_stop_holds_back_its_direction(world: World) -> None:
    await go_live(world)
    await journal(world, side="short", stop_loss=None, quantity=D("0.1"))
    await fire(world, "long", "short")
    assert await ways(world) == {"long": [[], []], "short": [["stop_missing"]] * 2}
    async with world.sessions() as s, s.begin():  # the stop is filled in
        await s.execute(update(TradingJournal).values(stop_loss=D(round(world.price() * 1.01, 4))))
    await an_hour(world)
    async with world.sessions() as s, s.begin():
        await s.execute(update(Signal).values(state="EXPIRED", closed_at=ms_to_datetime(world.now)))
    await fire(world, "short")
    assert (await why(world))[4:] == [[], []]


async def test_too_much_tied_up_holds_back(world: World) -> None:
    await go_live(world, up="spot")
    p = world.price()
    await coin(world, "short", p * 0.999, str(round(510 / p, 6)))
    await fire(world, "long")
    assert await why(world) == [["exposure"], ["exposure"]]


async def test_a_size_that_no_longer_fits_is_told(world: World) -> None:
    await go_live(world, up="spot")
    p = world.price()
    await coin(world, "short", p * 0.999, str(round(300 / p, 6)))
    await fire(world, "long")  # a Spot signal of 1% with a stop at 3% takes about 310 USDT
    assert await why(world) == [[], []]
    assert re.search(r"Sisa eksposurmu (199\.\d+|200(\.\d+)?) USDT", world.telegram.texts()[0])


async def test_without_capital_every_live_signal_is_held_back(world: World) -> None:
    await go_live(world, trading_capital=D(0))
    await fire(world, "long")
    assert await why(world) == [["capital_missing"]] * 2 and world.telegram.texts() == []


async def test_an_error_holds_the_signal_back_and_leaves_the_step_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await go_live(world)

    async def broken(session: AsyncSession, *_: Any, **__: Any) -> None:
        await session.execute(select(Signal.id).where(Signal.id == "bukan angka"))

    monkeypatch.setattr(re_, "load_book", broken)
    out = await fire(world, "long")
    assert out["new_signals"] == 2 and out["risk_engine"]["held"] == 2 and out["risk_engine"]["error"]
    assert await why(world) == [["error"], ["error"]] and world.telegram.texts() == []
    monkeypatch.undo()


# ----------------------------------------------------------------- a held signal is still a whole signal
def told_of(s: Signal) -> tuple[Any, ...]:
    sizing = {k: v for k, v in (s.sizing or {}).items() if k != re_.KEY}
    return (
        s.setup_key,
        s.side,
        s.state,
        s.stop_loss,
        s.tp1,
        s.tp2,
        s.result_r,
        s.result_pct,
        s.closed_at,
        s.position,
        s.exit_plan,
        s.explanation,
        sizing,
    )


async def test_a_held_signal_is_followed_to_the_same_end_without_a_message(world: World) -> None:
    """The same candles twice, without and with the Risk Engine: every signal, step and PAPER trade is the
    same. Only the messages of the held ones are missing."""
    kept = []
    for on in (False, True):
        await go_live(world, on=on)
        await journal(world, side="long", stop_loss=None, quantity=D("0.1"))
        start, bars = (world.last, world.now), dict(world.bars)
        world.futures.marks = {k: world.price(k) for k in world.bars}
        await fire(world, "long", "short")
        await world.step({"ETHUSDT": (1, 1.001, 0.999, 1)})
        await world.step({"ETHUSDT": (1, 1.026, 0.999, 1.02)})
        await world.step({"ETHUSDT": (1, 1.07, 1, 1.06), "BTCUSDT": (1, 1, 0.95, 0.96)})
        signals = await world.rows(Signal)
        first = signals[0].id
        async with world.sessions() as s:
            events = [
                (e.signal_id - first, e.from_state, e.to_state, e.occurred_at, e.price, e.reason)
                for e in (await s.execute(select(SignalEvent).order_by(SignalEvent.id))).scalars()
            ]
            paper = [
                (
                    j.signal_id - first,
                    j.side,
                    j.entry_price,
                    j.quantity,
                    j.exit_price,
                    j.realized_pnl,
                    j.exit_time,
                )
                for j in (
                    await s.execute(
                        select(TradingJournal).where(TradingJournal.is_paper).order_by(TradingJournal.id)
                    )
                ).scalars()
            ]
        kept.append(([told_of(x) for x in signals], events, paper, world.telegram.texts(), codes_of(signals)))
        world.telegram.sent.clear()
        world.last, world.now = start
        world.bars = bars
        async with world.sessions() as s:
            await wipe(s, world.last + BAR)
    (signals, events, paper, texts, codes), (signals2, events2, paper2, texts2, codes2) = kept
    assert len(signals) == 4 and len(paper) == 4 and any(x[2] == "COMPLETED" for x in signals)
    assert signals == signals2 and events == events2 and paper == paper2
    held = {(x[1], tuple(c or ())) for x, c in zip(signals2, codes2, strict=True)}
    assert codes == [None] * 4 and held == {("long", ("stop_missing",)), ("short", ())}
    assert any("LONG ETH" in t for t in texts) and not any("LONG" in t.split("\n")[0] for t in texts2)
    followed = [t for t in texts if "SHORT" in t.split("\n")[0] or "Futures short" in t.split("\n")[1]]
    assert followed[2:] == texts2[2:]


def codes_of(signals: list[Signal]) -> list[list[str] | None]:
    return [[r["code"] for r in v["reasons"]] if (v := re_.verdict_of(s)) else None for s in signals]


async def wipe(session: AsyncSession, since: int) -> None:
    """Back to where the first run began: no signals, no trades and no candles after ``since``."""
    async with session.begin():
        await session.execute(text("ALTER TABLE signal_events DISABLE TRIGGER USER"))
        for model in (SignalEvent, TradingJournal, Signal, NotificationLog):
            await session.execute(delete(model))
        await session.execute(text("ALTER TABLE signal_events ENABLE TRIGGER USER"))
        for candles in (MarketCandle, FuturesCandle):
            await session.execute(delete(candles).where(candles.close_time > ms_to_datetime(since)))


async def test_no_second_opinion_is_asked_for_a_held_signal(world: World) -> None:
    await go_live(world)
    async with world.sessions() as s, s.begin():
        await s.execute(update(LiveStrategy).values(ai_second_opinion=True))
    await journal(world, side="long", stop_loss=None, quantity=D("0.1"))
    asked: list[int] = []

    async def ask(signal_id: int, symbol: str) -> None:
        asked.append(signal_id)

    world.engine._second_opinion = ask  # type: ignore[method-assign,assignment]
    await fire(world, "long", "short")
    shorts = [s.id for s in await world.rows(Signal) if s.side == "short"]
    assert asked == shorts


# --------------------------------------------------------------------------------------- decision engine
async def test_a_held_signal_of_the_decision_engine_waits_with_the_reason(world: World) -> None:
    async with world.sessions() as s, s.begin():
        await s.execute(update(RiskSettings).values(trading_capital=D(1000)))
    await world.records()
    await journal(world, side="long", stop_loss=None, quantity=D("0.1"))
    world.engine = world.build(RISK_ENGINE_ENABLED=True)
    world.up.targets = {world.last}
    out = await world.engine.process(world.last)
    signals = await world.rows(Signal)
    assert signals and all(s.source == "engine" and re_.is_held(s) for s in signals)
    assert out["risk_engine"]["held"] == len(signals) and world.telegram.texts() == []
    d = await world.decision("spot", signals[0].setup_key.split(":")[2])
    assert d is not None and d.decision == "WAIT" and d.signal_id == signals[0].id
    assert d.reasons[0].startswith("Ditahan Risk Engine. Posisi LONG ETH di Jurnal belum punya stop loss")
    await world.step()
    (sig, *_) = await world.rows(Signal)
    assert sig.state == "TRIGGERED" and world.telegram.texts() == [], "it is followed, silently"


# --------------------------------------------------------------------------------- what the owner can see
def api(world: World, **settings: Any) -> httpx.AsyncClient:
    options = {"API_READ_TOKEN": READ, "API_WS_TICKET_SECRET": "s" * 32}
    app = create_app(Settings(**(options | settings)), world.sessions)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": f"Bearer {READ}"},
    )


async def test_the_overview_and_the_signals_say_what_was_held_back(world: World) -> None:
    await go_live(world)
    p = world.price()
    await journal(world, side="long", stop_loss=None, quantity=D("0.1"))
    await coin(world, "long", None, str(round(5000 / p, 6)), "BTC")
    await fire(world, "long", "short")
    async with api(world, RISK_ENGINE_ENABLED=True) as client:
        o = (await client.get("/api/risk/engine")).json()
        signals = (await client.get("/api/signals")).json()["signals"]
    assert o["enabled"] is True and o["capital"] == "1000"
    long, short = o["directions"]
    assert [h["code"] for h in long["holds"]] == ["stop_missing"] and short["holds"] == []
    assert long["positions"][0] == {
        "source": "journal",
        "symbol": "ETHUSDT",
        "market": "futures",
        "value": long["positions"][0]["value"],
        "risk": None,
        "risk_pct": None,
        "ref": long["positions"][0]["ref"],
    }
    assert {x["source"] for x in short["positions"]} == {"signal"} and short["used_pct"] == "2"
    assert o["exposure"]["long_term_coins"] == ["BTC"] and float(o["exposure"]["long_term"]) > 4000
    assert [x["held"] for x in o["signals"]].count(True) == 2 == o["results"]["held"]["signals"]
    assert o["results"]["reasons"] == {"stop_missing": 2} and o["results"]["held"]["enough"] is False
    for x in signals:
        assert x["risk_engine"]["held"] is (x["side"] == "long")
        assert x["sizing"]["quantity"]
    text = "\n".join(status.lines(o))
    assert "Risk Engine : NYALA" in text and "! LONG ditahan: Posisi LONG ETH" in text
    assert "4 diperiksa, 2 ditahan" in text and "jangka panjang, tidak dihitung" in text


async def test_the_overview_works_before_it_is_switched_on(world: World) -> None:
    async with api(world) as client:
        o = (await client.get("/api/risk/engine")).json()
    assert o["enabled"] is False and o["signals"] == [] and o["results"]["passed"]["average_r"] is None
    assert [h["code"] for d in o["directions"] for h in d["holds"]] == ["capital_missing"] * 2
    assert "Risk Engine : MATI" in status.lines(o)[0]


# ------------------------------------------------------------------------------------------ off, and PAPER
async def test_off_is_the_default_and_leaves_no_trace(world: World) -> None:
    await go_live(world)
    world.engine = world.build()
    assert world.engine.settings.risk_engine_enabled is False and world.engine.risk is None
    await journal(world, side="long", stop_loss=None)
    out = await fire(world, "long", "short")
    assert "risk_engine" not in out and len(world.telegram.texts()) == 4
    assert all(re_.verdict_of(s) is None for s in await world.rows(Signal))
    assert not any("Risk Engine" in t for t in world.telegram.texts())


def test_the_states_of_a_running_signal_are_the_workers() -> None:
    assert re_.RUNNING == pl.OPEN_STATES


COLUMNS = ("id", "created_at", "updated_at", "sent_at", "signal_id", "journal_id", "asset_id", "strategy_id")


def plain(row: Any) -> dict[str, Any]:
    return {c.key: getattr(row, c.key) for c in row.__table__.columns if c.key not in COLUMNS}


async def test_paper_does_not_notice_the_risk_engine(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The modes' PAPER accounts over four days, with everything there is to hold back in the journal and the
    Portfolio, and a live signal that is held back in the same step."""
    monkeypatch.setattr(tr, "JOIN_DAYS", 10_000)  # these markets have moved one way for a year
    runs = []
    for on in (False, True):
        await clean(sessions.kw["bind"])
        w = await furnished(sessions)
        await healthy(w)
        for mode in mo.MODES:
            await w.report(mode.key, side={1: "long", -1: "short", 0: "both"}[mode.side])
        for i, symbol in enumerate(w.last):  # a live signal needs candles of 15 minutes to four hours
            b = trending_15m(7000, start=w.day - 7000 * BAR, seed=11 + i, drift=0.0001, wave=0.005)
            scale = w.last[symbol] / b.close[-1]
            b = Bars(
                b.timeframe, b.open_time, *(x * scale for x in (b.open, b.high, b.low, b.close)), b.volume
            )
            for tf in (Timeframe.M15, Timeframe.H1, Timeframe.H4):
                await w.put(symbol, b if tf is Timeframe.M15 else aggregate(b, tf))
        strategy = FiresOn()
        monkeypatch.setitem(STRATEGIES, "test_live", strategy)
        async with sessions() as s, s.begin():
            rows = await ensure_live_rows(s)
            rows["test_live"].enabled, rows["test_live"].exit_plan = True, PLAN
            await s.execute(
                update(RiskSettings).where(RiskSettings.is_active).values(trading_capital=D(1000))
            )
            s.add(PortfolioAsset(asset="ETH", purpose="short"))
            s.add(buy(w, "10", w.last["ETHUSDT"], 3))  # type: ignore[arg-type]
        monkeypatch.setattr(type(w), "price", lambda self: self.last["ETHUSDT"], raising=False)
        for side in ("long", "short"):
            await journal(w, side=side, stop_loss=None)  # type: ignore[arg-type]
        lost = {"exit_time": ms_to_datetime(w.now), "exit_price": D(1), "realized_pnl": D(-900)}
        await journal(w, **lost)  # type: ignore[arg-type]
        w.engine = w.build(RISK_ENGINE_ENABLED=on)
        strategy.target = w.now - BAR
        first = await w.close()
        await w.step({"BTCUSDT": 1.02})
        await w.step({"ETHUSDT": 0.97}, bars=20)
        strategy.target = w.now
        await w.next_midnight({"SOLUSDT": 1.05})
        await w.next_midnight({"ETHUSDT": 0.80})
        await w.next_midnight({"BTCUSDT": 0.85})
        texts = w.telegram.texts()
        base = min(t.id for t in await w.rows(ModeTrade))  # the numbers go on in the second run
        log = [plain(t) for t in sorted(await w.rows(NotificationLog), key=lambda t: t.id)]
        for row in log:
            kind, *rest = row["fingerprint"].split(":")
            row["fingerprint"] = [
                kind,
                *(str(int(x) - base) if x.isdigit() and len(x) < 10 else x for x in rest),
            ]
        runs.append(
            {
                "trades": [plain(t) for t in sorted(await w.rows(ModeTrade), key=lambda t: t.id)],
                "states": sorted((plain(t) for t in await w.rows(ModeState)), key=str),
                "log": log,
                "journal": sorted((plain(t) for t in await w.rows(TradingJournal) if t.is_paper), key=str),
                "paper texts": [t for t in texts if "strategi pantauanmu" not in t and "Test live" not in t],
                "live texts": len([t for t in texts if "strategi pantauanmu" in t]),
                "checked": first.get("risk_engine"),
                "decisions": len(await w.rows(AssetDecision)),
            }
        )
        w.telegram.sent.clear()
    off, with_it = runs
    assert off["live texts"] > 0 and with_it["live texts"] == 0
    assert off["checked"] is None and with_it["checked"]["held"] == with_it["checked"]["checked"] > 0
    assert {t["mode"] for t in off["trades"]} == {"spot_weeks", "spot_orders", "futures_trend"}
    assert {t["state"] for t in off["trades"]} == {"waiting", "open", "closed", "missed"}
    assert len(off["log"]) > 10 and len(off["paper texts"]) > 10 and off["journal"]
    for part in ("trades", "states", "log", "journal", "paper texts", "decisions"):
        assert off[part] == with_it[part], part
