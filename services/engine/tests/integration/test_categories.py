"""The category step on PostgreSQL: what it writes, what it tells, and that it tells everything once."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fake_telegram import TOKEN, FakeTelegram
from tests.integration.conftest import ENGINE_ROOT
from tests.integration.test_ai_api import READ, SECRET, WRITE, to_candles
from tests.integration.test_decisions import contract, info
from tests.integration.test_opportunities import SCHEMA
from tests.synthetic import trending_15m
from valtrixo.ai.crypto import KeyBox
from valtrixo.alerts import layout
from valtrixo.api.main import create_app
from valtrixo.categories import recap, status
from valtrixo.categories import service as cs
from valtrixo.categories.service import CategoryStep
from valtrixo.categories.watch import Near
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import category_repo as crepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    CategoryState,
    ModeTrade,
    NotificationLog,
    Opportunity,
    OpportunityCategory,
    RiskSettings,
    StrategyPermit,
    TradingJournal,
    WatchlistItem,
)
from valtrixo.db.session import create_engine
from valtrixo.decision import modes as mo
from valtrixo.decision.messages import Messenger
from valtrixo.opportunity import worker
from valtrixo.opportunity.service import OpportunityTracker
from valtrixo.signals.bars import aggregate

pytestmark = pytest.mark.integration
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "LINKUSDT", "AVAXUSDT", "XRPUSDT")
R = {"Authorization": f"Bearer {READ}"}
W = {"Authorization": f"Bearer {WRITE}"}
SHORT, LONG = "trend_1d_short", "trend_1d"


class Desk:
    """The tracker's tables filled by hand, the step, and Telegram."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], url: str) -> None:
        self.sessions = sessions
        self.hour = now_ms() // DAY_MS * DAY_MS - DAY_MS + 3 * HOUR_MS  # the newest cycle; not a list hour
        self.settings = Settings(
            DATABASE_URL=url,
            AI_KEY_ENCRYPTION_SECRET=SECRET,
            OPPORTUNITIES_ENABLED=True,
            CATEGORIES_ENABLED=True,
        )
        self.db = create_engine(self.settings)
        self.tracker = OpportunityTracker(self.settings, self.db, clock=lambda: self.now)
        self.step = CategoryStep(self.settings, self.tracker)
        self.telegram = FakeTelegram()
        self.messenger = Messenger(self.settings, sessions, self.telegram.client(), lambda: self.now)

    @property
    def now(self) -> int:
        return self.hour + 6 * MINUTE_MS

    async def cycle(self, hours: int = 1, *, send: bool = True) -> dict[str, Any] | None:
        """``hours`` later the tracker has finished a cycle, and the step follows."""
        self.hour += hours * HOUR_MS
        async with self.sessions() as s, s.begin():
            await orepo.save_state(s, "worker", ms_to_datetime(self.hour), {})
        got = await self.step.tick()
        if send:
            async with self.sessions() as s, s.begin():
                await s.execute(update(NotificationLog).values(created_at=ms_to_datetime(self.now)))
            await self.messenger.flush()
        return got

    async def permit(self, key: str, regime: str, verdict: str, mean: float = 0.2, **kw: Any) -> None:
        market = kw.pop("market", "futures")
        kind = "trend" if regime in ("bullish", "bearish", "sideways") else "volatility"
        met = {
            "enough": verdict != "few",
            "older_years": verdict == "passed",
            "not_luck": verdict == "passed",
        }
        at = ms_to_datetime(self.hour)
        base = {
            "version": "1",
            "period": "recent",
            "market": market,
            "strategy_key": key,
            "side": "short" if "short" in key or "fade" in key else "long",
            "kind": kind,
            "regime": regime,
            "verdict": verdict,
            "trades": 120,
            "weeks": 40,
            "mean_r": mean,
            "low_r": mean - 0.1,
            "win_rate": 0.45,
            "profit_factor": 1.3,
            "random_r": 0.0,
            "checks": met,
            "details": {},
            "data_from": at - timedelta(days=1000),
            "data_to": at,
            "created_at": at,
        }
        async with self.sessions() as s, s.begin():
            s.add(StrategyPermit(**(base | kw)))

    async def regime(self, trend: str, volatility: str, *, market: str = "futures", days: int = 0) -> None:
        closes = ms_to_datetime(self.hour // DAY_MS * DAY_MS + days * DAY_MS)
        row = {
            "market": market,
            "closes_at": closes,
            "version": "1",
            "close": 1.0,
            "ema20": 1.0,
            "ema50": 1.0,
        }
        row |= {"volatility_14d": 0.01, "volatility_ratio": 1.0, "trend": trend, "volatility": volatility}
        async with self.sessions() as s, s.begin():
            await orepo.add_regimes(s, [row | {"unstable": False}])

    async def found(self, symbol: str = "SOLUSDT", strategy: str = SHORT, **kw: Any) -> int:
        """A setup that the tracker finds in its next cycle."""
        at = ms_to_datetime(self.hour + HOUR_MS)
        side = kw.pop("side", "short" if "short" in strategy else "long")
        base: dict[str, Any] = {
            "market": "futures",
            "symbol": symbol,
            "side": side,
            "strategy": strategy,
            "timeframe": "1d",
            "kind": "plan",
            "detector": "1",
            "signal_at": at,
            "detected_at": at,
            "late": False,
            "complete": True,
            "price": 100.0,
            "atr": 4.0,
            "structure_stop": None,
            "facts": {"spread_bps": 1.0, "funding_rate": 0.0001},
            "verdict": "rejected",
            "reasons": [],
            "refs": [],
            "regime_trend": "bearish",
            "regime_volatility": "normal",
            "costs": {},
            "market_exit": True,
            "state": "waiting",
            "targets": [],
            "hits": [],
            "last_seen_at": at,
        }
        async with self.sessions() as s, s.begin():
            o = Opportunity(**(base | kw))
            s.add(o)
            await s.flush()
            await orepo.add_events(s, [event(o.id, "found", at)])
            return o.id

    async def goes(self, oid: int, *stages: str, **kw: Any) -> None:
        """What the tracker writes when an opportunity gets further."""
        at = ms_to_datetime(self.hour + 30 * MINUTE_MS)
        async with self.sessions() as s, s.begin():
            await s.execute(update(Opportunity).where(Opportunity.id == oid).values(**kw))
            await orepo.add_events(s, [event(oid, x, at, 92.0) for x in stages])

    async def rows(self, model: Any, *order: Any) -> list[Any]:
        async with self.sessions() as s:
            return list((await s.execute(select(model).order_by(*order))).scalars())

    async def judged(self, oid: int) -> OpportunityCategory:
        async with self.sessions() as s:
            row = await s.get(OpportunityCategory, oid)
        assert row is not None
        return row

    def texts(self) -> list[str]:
        """What arrived since it was last asked, without the markup."""
        got = [layout.plain(t) for t in self.telegram.texts()]
        new, self.seen = got[getattr(self, "seen", 0) :], len(got)
        return new


def event(oid: int, stage: str, at: datetime, price: float | None = None) -> dict[str, Any]:
    return {"opportunity_id": oid, "stage": stage, "occurred_at": at, "price": price, "details": {}}


def paper(code: str, mode: str) -> dict[str, Any]:
    return {"by": "paper", "code": code, "text": "", "mode": mode}


@pytest.fixture
async def desk(sessions: async_sessionmaker[AsyncSession], migrated_db: str) -> AsyncIterator[Desk]:
    d = Desk(sessions, migrated_db)
    async with sessions() as s, s.begin():
        await repo.upsert_assets(s, [info(x) for x in COINS])
        for rank, symbol in enumerate(COINS, 1):
            await s.execute(
                update(Asset).where(Asset.symbol == symbol).values(in_universe=True, universe_rank=rank)
            )
            s.add(contract(symbol, rank))
        cfg = await s.get(AlertSettings, 1)
        assert cfg is not None
        cfg.telegram_token_encrypted = KeyBox(SECRET).encrypt("telegram", TOKEN)
        cfg.telegram_chat_id, cfg.enabled = "42", True
        await s.execute(update(RiskSettings).values(trading_capital=1000, max_open_positions=5))
    await d.regime("bearish", "normal")
    await d.permit(SHORT, "bearish", "failed", 0.03)
    await d.permit(SHORT, "normal", "candidate")
    yield d
    await d.db.dispose()


# ------------------------------------------------------------------------------------------ a new setup
async def test_an_opportunity_is_told_once_and_labelled(desk: Desk) -> None:
    oid = await desk.found()
    got = await desk.cycle()
    assert got is not None and (got["opportunity"], got["told"]) == (1, 1)
    (text_,) = desk.texts()
    assert (
        "OPPORTUNITY: SHORT SOL" in text_ and "belum terbukti" in text_ and "Jangan pakai uang asli" in text_
    )
    assert "Total risiko SHORT jadi 1% modal, batasnya 3%." in text_
    row = await desk.judged(oid)
    assert (row.category, row.current, row.key, row.following) == ("opportunity", "opportunity", SHORT, True)
    assert row.sizing is not None and D(row.sizing["risk_amount"]) <= 10 and row.risk is not None
    assert row.evidence["missing"] == ["older_years", "not_luck"]
    # the same cycle again, a new process, and the next hour: nothing more
    assert await desk.step.tick() is None
    assert await CategoryStep(desk.settings, desk.tracker).tick() is None
    await desk.cycle()
    assert desk.texts() == [] and len(await desk.rows(NotificationLog)) == 1


async def test_two_processes_at_once_tell_it_once(desk: Desk) -> None:
    await desk.found()
    desk.hour += HOUR_MS
    async with desk.sessions() as s, s.begin():
        await orepo.save_state(s, "worker", ms_to_datetime(desk.hour), {})
    both = await asyncio.gather(desk.step.tick(), CategoryStep(desk.settings, desk.tracker).tick())
    assert sum(x is not None for x in both) == 1 and len(await desk.rows(NotificationLog)) == 1


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"complete": False}, "btc_against"),
        ({"late": True}, "late"),
        ({"regime_trend": None}, "regime_unknown"),
        ({"regime_volatility": "low"}, "not_tested"),
        ({"regime_volatility": "high"}, "volatile"),
        ({"facts": {"spread_bps": 35.0}}, "spread"),
        ({"facts": {}}, "spread_unknown"),
        ({"facts": {"spread_bps": 1.0, "funding_rate": -0.002}}, "funding"),
        ({"atr": 40.0}, "stop_distance"),  # a stop further away than is sane
        (
            {"strategy": "fade_1d_short", "reasons": [paper("market_filter", "futures_days_fade")]},
            "other_rule",
        ),
        ({"strategy": "breakout", "side": "long"}, "not_measured"),  # decided on 15m candles
        ({"state": "missed", "ended_at": datetime.now().astimezone()}, "over"),
    ],
)
async def test_what_is_rejected_is_written_down_and_not_told(
    desk: Desk, over: dict[str, Any], code: str
) -> None:
    await desk.permit(SHORT, "high", "failed", 0.1)
    oid = await desk.found(**over)
    await desk.cycle()
    row = await desk.judged(oid)
    assert (row.category, [r["code"] for r in row.reasons]) == ("rejected", [code])
    assert row.reasons[0]["text"] and row.told_as is None and desk.texts() == []
    assert await desk.rows(NotificationLog) == []


async def test_a_test_that_is_too_old_gives_no_category(desk: Desk) -> None:
    async with desk.sessions() as s, s.begin():
        await s.execute(update(StrategyPermit).values(created_at=ms_to_datetime(desk.hour - 16 * DAY_MS)))
    oid = await desk.found()
    await desk.cycle()
    assert [r["code"] for r in (await desk.judged(oid)).reasons] == ["test_old"] and desk.texts() == []
    # a new test of the other market does not make this one any younger
    await desk.permit(LONG, "bearish", "candidate", market="spot")
    again = await desk.found("ETHUSDT")
    await desk.cycle()
    assert [r["code"] for r in (await desk.judged(again)).reasons] == ["test_old"] and desk.texts() == []
    async with desk.sessions() as s:
        words = status.words(await status.overview(s, desk.settings, ms_to_datetime(desk.now)))
    assert "terlalu lama: tidak ada kategori dulu" in words


async def test_nothing_from_before_it_was_switched_on_is_judged(desk: Desk) -> None:
    old = await desk.found()
    desk.hour += 5 * HOUR_MS
    new = await desk.found("ETHUSDT")
    await desk.cycle()
    assert [r.opportunity_id for r in await desk.rows(OpportunityCategory)] == [new] and old < new
    (state,) = await desk.rows(CategoryState)
    assert state.at == ms_to_datetime(desk.hour)


async def test_after_a_pause_old_setups_are_not_told(desk: Desk) -> None:
    await desk.cycle()
    old = await desk.found()  # found while the step did not run
    desk.hour += 5 * HOUR_MS
    await desk.cycle()
    assert [r["code"] for r in (await desk.judged(old)).reasons] == ["late"] and desk.texts() == []


async def test_a_failed_step_leaves_nothing_and_is_tried_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await desk.found()

    async def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("telegram table gone")

    with monkeypatch.context() as m:
        m.setattr(drepo, "queue_message", broken)
        with pytest.raises(RuntimeError):
            await desk.cycle()
    assert await desk.rows(OpportunityCategory) == [] and await desk.rows(CategoryState) == []
    assert await desk.step.tick() is not None
    assert len(await desk.rows(NotificationLog)) == 1


# ---------------------------------------------------------------------------------- no second message
async def test_a_paper_signal_gets_no_second_message(desk: Desk) -> None:
    await desk.permit("mode:futures_hours_fade", "bearish", "candidate")
    await desk.permit("mode:futures_hours_fade", "normal", "candidate")
    ref = {"kind": "mode_trade", "id": 1, "mode": "futures_hours_fade"}
    taken = await desk.found(strategy="fade_hourly_short", refs=[ref], verdict="issued")
    # the mode did not take this one, because it has not passed its own test. Its evidence still counts
    other = await desk.found(
        "ETHUSDT", "fade_hourly_short", reasons=[paper("test_failed", "futures_hours_fade")]
    )
    await desk.cycle()
    a, b = await desk.judged(taken), await desk.judged(other)
    assert (a.category, a.quiet, a.told_as) == ("opportunity", "paper", None)
    assert (b.category, b.quiet, b.key) == ("opportunity", None, "mode:futures_hours_fade")
    (text_,) = desk.texts()
    assert "SHORT ETH" in text_


async def test_one_message_per_coin_and_direction_while_it_runs(desk: Desk) -> None:
    for regime in ("bearish", "normal"):
        await desk.permit("trend_4h_short", regime, "candidate", 0.15)
        await desk.permit(LONG, regime, "candidate")
    first = await desk.found()
    same = await desk.found(strategy="trend_4h_short", timeframe="4h")  # in the same hour
    await desk.cycle()
    later = await desk.found(strategy="trend_4h_short", timeframe="4h")
    long = await desk.found(strategy=LONG)  # the other direction is another matter
    await desk.cycle()
    quiet = {i: (await desk.judged(i)).quiet for i in (first, same, later, long)}
    assert sorted(str(quiet[i]) for i in (first, same)) == ["None", "coin"]
    assert quiet[later] == "coin" and quiet[long] is None
    heads = [t.splitlines()[0] for t in desk.texts()]
    assert len(heads) == 2 and "SHORT SOL" in heads[0] and "LONG SOL" in heads[1]
    async with desk.sessions() as s:
        assert await crepo.told_twice(s, ms_to_datetime(desk.hour - DAY_MS)) == 0


async def test_a_running_paper_trade_of_the_coin_keeps_it_quiet(desk: Desk) -> None:
    at = ms_to_datetime(desk.hour - HOUR_MS)
    async with desk.sessions() as s, s.begin():
        for symbol, mode in (("SOLUSDT", "futures_trend"), ("ETHUSDT", mo.TRIALS[1])):
            s.add(
                ModeTrade(
                    mode=mode,
                    version=mo.MODES_VERSION,
                    market="futures",
                    symbol=symbol,
                    side="short",
                    state="open",
                    taken=True,
                    signal_at=at,
                    first_at=at,
                    price=100,
                    atr=4,
                    value=0.1,
                    share=0.1,
                    stop_distance=0.1,
                )
            )
    sol, eth = await desk.found(), await desk.found("ETHUSDT")
    await desk.cycle()
    assert (await desk.judged(sol)).quiet == "coin"
    assert (await desk.judged(eth)).quiet is None  # a trial is not a signal to follow
    assert len(desk.texts()) == 1


# --------------------------------------------------------------------------------------- the owner's limits
async def test_the_direction_limit_stops_the_fourth(desk: Desk) -> None:
    for x in ("SOLUSDT", "ETHUSDT", "LINKUSDT", "AVAXUSDT"):
        await desk.found(x)
    await desk.cycle()
    rows = await desk.rows(OpportunityCategory, OpportunityCategory.opportunity_id)
    held = [r for r in rows if r.category == "rejected"]
    assert len(held) == 1 and [r["code"] for r in held[0].reasons] == ["direction_limit"]
    assert len(desk.texts()) == 3
    # what was told counts as taken for as long as it runs
    await desk.found("XRPUSDT")
    await desk.cycle()
    assert desk.texts() == []
    desk.hour += 6 * HOUR_MS
    await desk.found("XRPUSDT")
    await desk.cycle()
    assert desk.texts() == []
    # one of them reached its first target and cannot lose any more: there is room again
    first = next(r.opportunity_id for r in rows if r.told_as)
    await desk.goes(first, "entry", "tp1", state="open", hits=["tp1"], entry_price=100.0, stop=99.0)
    await desk.cycle()
    desk.texts()
    fresh = await desk.found("XRPUSDT", "trend_4h_short", timeframe="4h")
    for regime in ("bearish", "normal"):
        await desk.permit("trend_4h_short", regime, "candidate")
    await desk.cycle()
    assert (await desk.judged(fresh)).category == "opportunity" and len(desk.texts()) == 1


async def test_more_than_three_at_once_are_one_message(desk: Desk) -> None:
    async with desk.sessions() as s, s.begin():
        await s.execute(update(RiskSettings).values(risk_per_trade_pct=D("0.5"), trading_capital=10_000))
    ids = [await desk.found(x) for x in ("SOLUSDT", "ETHUSDT", "LINKUSDT", "AVAXUSDT")]
    await desk.cycle()
    (text_,) = desk.texts()
    assert "OPPORTUNITY: 4 SHORT sekaligus" in text_ and "risikonya menumpuk" in text_
    names = {(await desk.judged(i)).told_as for i in ids}
    assert len(names) == 1 and str(names.pop()).startswith("category:group:short:")
    # each goes its own way from there
    await desk.goes(
        ids[0],
        "entry",
        "closed",
        state="closed",
        ended_at=ms_to_datetime(desk.hour),
        result=-0.08,
        result_r=-1.0,
        exit_reason="stop",
        exit_price=108.0,
    )
    await desk.cycle()
    (ended,) = desk.texts()
    assert "TUTUP SOL, hasil -8.0%" in ended


async def test_the_risk_engine_rules_hold_whatever_its_switch_says(desk: Desk) -> None:
    assert desk.settings.risk_engine_enabled is False
    async with desk.sessions() as s, s.begin():
        ids = await repo.asset_ids(s)
        s.add(
            TradingJournal(
                asset_id=ids["ETHUSDT"],
                is_paper=False,
                market="futures",
                side="short",
                leverage=2,
                entry_time=ms_to_datetime(desk.hour),
                entry_price=D(100),
                quantity=D(1),
                fees=D(0),
                funding=D(0),
                tags=[],
            )
        )
    oid = await desk.found()
    await desk.cycle()
    row = await desk.judged(oid)
    assert row.category == "rejected" and "stop_missing" in [r["code"] for r in row.reasons]
    assert desk.texts() == []


async def test_without_a_capital_nothing_is_told(desk: Desk) -> None:
    async with desk.sessions() as s, s.begin():
        await s.execute(update(RiskSettings).values(trading_capital=0))
    oid = await desk.found()
    await desk.cycle()
    assert [r["code"] for r in (await desk.judged(oid)).reasons] == ["capital_missing"] and desk.texts() == []


async def test_a_limit_that_cannot_be_checked_holds_it_back(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("journal gone")

    monkeypatch.setattr(cs, "load_book", broken)
    oid = await desk.found()
    assert await desk.cycle() is not None
    assert [r["code"] for r in (await desk.judged(oid)).reasons] == ["error"] and desk.texts() == []


# ------------------------------------------------------------------------------------- high conviction
async def test_high_conviction_needs_the_paper_results_too(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "mode:futures_hours_fade"
    for regime in ("bearish", "normal"):
        await desk.permit(key, regime, "passed")
    ref = {"kind": "mode_trade", "id": 1, "mode": "futures_hours_fade"}
    early = await desk.found(strategy="fade_hourly_short", refs=[ref], verdict="issued")
    await desk.cycle()
    row = await desk.judged(early)
    assert (row.category, row.quiet, row.evidence["missing"]) == ("opportunity", "paper", ["paper"])
    assert desk.texts() == []

    async def ready(self: CategoryStep, _s: AsyncSession, _k: Any) -> set[str]:
        return {key}

    monkeypatch.setattr(CategoryStep, "_ready", ready)
    proven = await desk.found("ETHUSDT", "fade_hourly_short", refs=[ref], verdict="issued")
    await desk.cycle()
    row = await desk.judged(proven)
    assert (row.category, row.following) == ("high", True)
    (text_,) = desk.texts()
    assert "HIGH CONVICTION: SHORT ETH" in text_ and "Ini sinyal PAPER yang tadi" in text_
    assert "bukan jaminan untung" in text_ and "Jangan pakai uang asli" not in text_
    # its targets are told by the PAPER trade, but a fall of its category is told here
    await desk.goes(proven, "entry", "tp1", state="open", hits=["tp1"])
    await desk.cycle()
    assert desk.texts() == []
    desk.hour += HOUR_MS
    await desk.permit(key, "normal", "candidate")
    await desk.cycle()
    (fall,) = desk.texts()
    assert "turun jadi OPPORTUNITY" in fall and (await desk.judged(proven)).current == "opportunity"
    assert (await desk.judged(proven)).category == "high"  # what it was then stays on record


# -------------------------------------------------------------------------------------- what happens next
async def test_every_stage_is_told_once(desk: Desk) -> None:
    oid = await desk.found()
    await desk.cycle()
    assert len(desk.texts()) == 1
    await desk.goes(oid, "entry", state="open", entry_ref=99.9, stop=108.0)
    await desk.cycle()
    assert ["entry kena" in t for t in desk.texts()] == [True]
    await desk.cycle()
    assert desk.texts() == []
    await desk.goes(oid, "tp1", hits=["tp1"])
    await desk.cycle()
    assert ["TP1 tercapai" in t for t in desk.texts()] == [True]
    end = {
        "state": "closed",
        "ended_at": ms_to_datetime(desk.hour),
        "exit_reason": "trail",
        "exit_price": 88.0,
    }
    await desk.goes(oid, "tp2", "closed", hits=["tp1", "tp2"], result=0.11, result_r=1.4, **end)
    await desk.cycle()
    (last,) = desk.texts()  # the end alone; it names the target that was reached in the same hour
    assert "TUTUP SOL, hasil +11.0%" in last and "TP1, TP2 tercapai" in last
    assert (await desk.judged(oid)).following is False
    await desk.cycle()
    assert desk.texts() == []


async def test_an_entry_before_the_message_is_no_news(desk: Desk) -> None:
    """The price is in the zone when a setup is found, so in the tracker's books most are entered at once."""
    oid = await desk.found()
    at = ms_to_datetime(desk.hour + HOUR_MS)
    await desk.cycle()
    assert len(desk.texts()) == 1
    async with desk.sessions() as s, s.begin():
        await s.execute(update(Opportunity).where(Opportunity.id == oid).values(state="open"))
        await orepo.add_events(s, [event(oid, "entry", at, 100.0)])
    await desk.cycle()
    assert desk.texts() == []


async def test_what_was_not_heard_has_no_sequel(desk: Desk) -> None:
    async with desk.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(notify_chance=False))
    oid = await desk.found()
    await desk.cycle()
    (m,) = await desk.rows(NotificationLog)
    assert (m.kind, m.status) == ("chance", "muted")
    async with desk.sessions() as s, s.begin():
        await s.execute(update(AlertSettings).values(notify_chance=True))
    await desk.goes(oid, "missed", state="missed", ended_at=ms_to_datetime(desk.hour), exit_reason="zone")
    await desk.cycle()
    assert desk.texts() == [] and (await desk.judged(oid)).following is False


async def test_a_message_that_is_an_hour_late_is_not_sent(desk: Desk) -> None:
    await desk.found()
    await desk.cycle(send=False)
    async with desk.sessions() as s, s.begin():
        await s.execute(update(NotificationLog).values(created_at=ms_to_datetime(desk.now - 61 * MINUTE_MS)))
    await desk.messenger.flush()
    assert [m.status for m in await desk.rows(NotificationLog)] == ["muted"]


@pytest.mark.parametrize("entered", [False, True])
async def test_a_market_that_changes_is_told_once(desk: Desk, entered: bool) -> None:
    await desk.permit(SHORT, "bullish", "failed", -0.3)
    oid = await desk.found()
    await desk.cycle()
    desk.texts()
    if entered:
        await desk.goes(oid, "entry", state="open", entry_ref=100.0)
        await desk.cycle()
        desk.texts()
    desk.hour = (desk.hour // DAY_MS + 1) * DAY_MS + HOUR_MS
    await desk.regime("bullish", "normal")
    await desk.cycle()
    (text_,) = desk.texts()
    assert (
        "tetap berlaku" if entered else "Jangan masuk lagi"
    ) in text_ and "naik (rata-rata -0.30R)" in text_
    row = await desk.judged(oid)
    assert (row.category, row.current, row.following) == ("opportunity", "rejected", True)
    await desk.cycle()
    assert desk.texts() == []
    # its end is still told, because the owner may have taken it
    await desk.goes(
        oid, "closed", state="closed", ended_at=ms_to_datetime(desk.hour), result=0.0, exit_reason="time"
    )
    await desk.cycle()
    assert len(desk.texts()) == 1


# ------------------------------------------------------------------------------------------- the watchlist
async def test_the_watchlist_comes_twice_a_day_and_only_with_something_new(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    near_ = {"SOLUSDT": 98.0}

    async def seen(self: CategoryStep, until: datetime) -> dict[Any, Any]:
        proof = cs.cr.Proof(SHORT, "opportunity", "")
        return {
            ("futures", s, "short", SHORT): (Near("breakdown", x, 100.0, 4.0), proof)
            for s, x in near_.items()
        }

    monkeypatch.setattr(CategoryStep, "_near", seen)
    await desk.cycle()
    assert desk.texts() == [] and await desk.rows(WatchlistItem) == []  # not at this hour
    midnight = (desk.hour // DAY_MS + 1) * DAY_MS
    for hours, told in ((0, True), (12, False), (24, True), (36, False)):
        if hours == 24:
            near_["ETHUSDT"] = 97.0
        if hours == 36:
            del near_["SOLUSDT"]
        desk.hour = midnight + (hours - 1) * HOUR_MS
        await desk.cycle()
        got = desk.texts()
        assert len(got) == (1 if told else 0), hours
        assert not told or ("WATCHLIST" in got[0] and "SHORT SOL" in got[0] and "Belum ada entry" in got[0])
    rows = await desk.rows(WatchlistItem, WatchlistItem.id)
    assert [(r.symbol, r.told) for r in rows] == [
        ("SOLUSDT", True), ("SOLUSDT", False), ("SOLUSDT", True), ("ETHUSDT", True), ("ETHUSDT", False)
    ]  # fmt: skip


async def test_the_watchlist_is_found_on_real_candles_and_only_where_the_evidence_is(desk: Desk) -> None:
    """The whole way, with candles in the database: what it lists is one price away, and nothing is listed for
    a strategy that would get no category."""
    until = (now_ms() // DAY_MS - 1) * DAY_MS
    async with desk.sessions() as s, s.begin():
        rows = []
        for i, symbol in enumerate(COINS):
            b = trending_15m(
                275 * 96,
                start=until - 275 * DAY_MS,
                seed=40 + i,
                drift=-0.00005,
                wave=0.06,
                noise=0.006,
                period=1500 + 300 * i,
            )
            for tf, n in (
                (Timeframe.M15, 620),
                (Timeframe.H1, 420),
                (Timeframe.H4, 320),
                (Timeframe.D1, 270),
            ):
                a = b if tf is Timeframe.M15 else aggregate(b, tf)
                rows += to_candles(
                    symbol,
                    type(a)(tf, *(x[-n:] for x in (a.open_time, a.open, a.high, a.low, a.close, a.volume))),
                )
        await repo.upsert_closed_candles(s, rows, await repo.asset_ids(s))
        await frepo.upsert_candles(s, rows)
    for key in ("trend_4h_short", LONG, "trend_4h"):
        for regime in ("bearish", "normal"):
            await desk.permit(
                key,
                regime,
                "candidate" if key == "trend_4h_short" else "failed",
                -0.1 if key != "trend_4h_short" else 0.2,
            )
    desk.hour = until - HOUR_MS
    await desk.regime("bearish", "normal", days=0)
    desk.hour = until
    found: dict[Any, Any] = {}
    for back in range(0, 12):  # twelve closes of four hours: some of them have a coin near its low
        desk.hour = until - back * 4 * HOUR_MS
        await desk.regime("bearish", "normal")
        found |= await desk.step._near(ms_to_datetime(desk.hour))
    assert found and {k[3] for k in found} <= {SHORT, "trend_4h_short"}
    for n, p in found.values():
        assert n.condition == "breakdown" and n.level < n.price and p.category == "opportunity"


# ---------------------------------------------------------------------------- the switch, the recap, the API
async def test_the_switch_and_its_errors_stay_beside_the_tracker(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop, ticks, steps = asyncio.Event(), [], []

    async def tick(self: OpportunityTracker) -> None:
        ticks.append(1)
        if len(ticks) == 3:
            stop.set()

    async def step(self: CategoryStep) -> None:
        steps.append(1)
        raise RuntimeError("broken")

    monkeypatch.setattr(OpportunityTracker, "tick", tick)
    monkeypatch.setattr(CategoryStep, "tick", step)
    monkeypatch.setattr(worker, "POLL_S", 0.0)
    monkeypatch.setattr(worker, "MAX_BACKOFF_S", 0.0)
    assert await worker.run(desk.settings, stop, OpportunityTracker(desk.settings, desk.db)) == 0
    assert len(ticks) == 3 and len(steps) == 3  # the tracker went on
    ticks.clear(), steps.clear(), stop.clear()
    off = desk.settings.model_copy(update={"categories_enabled": False})
    assert await worker.run(off, stop, OpportunityTracker(off, desk.db)) == 0
    assert len(ticks) == 3 and steps == []


async def test_without_the_migration_it_waits(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crepo, "TABLES", ("opportunity_categories", "not_there"))
    await desk.found()
    assert await desk.cycle() is None and await desk.rows(OpportunityCategory) == []


async def test_the_recap_counts_the_week_and_never_fails(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    start, end = ms_to_datetime(desk.hour - DAY_MS), ms_to_datetime(desk.hour + DAY_MS)
    async with desk.sessions() as s:
        assert await recap.lines(s, start, end) == []  # nothing to say while it is off
    await desk.found()
    await desk.found("ETHUSDT", complete=False)
    await desk.cycle()
    async with desk.sessions() as s:
        said = " ".join(await recap.lines(s, start, end))
        assert "HIGH CONVICTION: 0." in said and "OPPORTUNITY: 1, 1 dikirim" in said and "Ditolak: 1" in said

    async def broken(*_a: Any) -> None:
        raise RuntimeError("gone")

    monkeypatch.setattr(crepo, "counts", broken)
    async with desk.sessions() as s:
        assert await recap.lines(s, start, end) == []
        assert (await s.execute(text("SELECT 1"))).scalar_one() == 1  # the recap's transaction is unharmed


async def test_the_api_and_the_terminal_say_the_same(desk: Desk) -> None:
    oid = await desk.found()
    bad = await desk.found("ETHUSDT", facts={})
    await desk.cycle()
    app = create_app(
        Settings(
            API_READ_TOKEN=READ,
            API_WRITE_TOKEN=WRITE,
            API_WS_TICKET_SECRET="s" * 32,
            AI_KEY_ENCRYPTION_SECRET=SECRET,
            OPPORTUNITIES_ENABLED=True,
            CATEGORIES_ENABLED=True,
        ),
        desk.sessions,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        assert (await api.get("/api/opportunities/categories")).status_code == 401
        got = (await api.get("/api/opportunities/categories", headers=R)).json()
        listed = (await api.get("/api/opportunities?days=30", headers=R)).json()["items"]
        one = (await api.get(f"/api/opportunities/{oid}", headers=R)).json()
        alerts = (await api.get("/api/alerts/settings", headers=R)).json()
        off = await api.put("/api/alerts/telegram", headers=W, json={"enabled": True, "notify_watch": False})
    assert got["enabled"] is True and got["told_twice"] == 0
    assert {r["category"]: r["found"] for r in got["week"]} == {"opportunity": 1, "rejected": 1}
    futures = next(m for m in got["markets"] if m["market"] == "futures")
    assert [(a["key"], a["category"]) for a in futures["allowed"]] == [(SHORT, "opportunity")]
    assert {x["id"]: x["category"] for x in listed} == {oid: "opportunity", bad: "rejected"}
    assert one["category_now"] == "opportunity" and one["evidence"]["key"] == SHORT and one["stages"]
    assert alerts["categories_enabled"] is True and alerts["notify_high"] is True
    assert off.json()["notify_watch"] is False and off.json()["notify_chance"] is True
    async with desk.sessions() as s:
        now = ms_to_datetime(desk.now)
        words = status.words(await status.overview(s, desk.settings, now))
        told = status.preview_words(await status.preview(s, 7, now), 7)
    assert (
        "NYALA" in words
        and "Trend breakdown short (1D): OPPORTUNITY" in words
        and "Pesan dobel  : 0" in words
    )
    assert "2 setup yang buktinya cukup" in told and "SHORT SOL" in told


async def test_a_detector_is_told_only_with_the_older_years_behind_it(desk: Desk) -> None:
    """The same good recent years: enough for a strategy, not for a detector that was chosen from many."""
    key = "narrow_range"
    only_recorded = [{"by": "strategy", "code": "recorded_only", "text": "Detektor baru."}]
    await desk.permit(key, "bearish", "failed", 0.03)
    await desk.permit(key, "normal", "candidate")
    first = await desk.found("ETHUSDT", key, timeframe="1h", reasons=only_recorded)
    await desk.cycle()
    row = await desk.judged(first)
    assert (row.category, [r["code"] for r in row.reasons]) == ("rejected", ["not_proven"])
    assert desk.texts() == []
    await desk.permit(
        key, "normal", "candidate", checks={"enough": True, "older_years": True, "not_luck": False}
    )
    second = await desk.found("LINKUSDT", key, timeframe="1h", reasons=only_recorded)
    await desk.cycle()
    assert (await desk.judged(second)).category == "opportunity"
    (text_,) = desk.texts()
    assert "Keluar dari range sempit" in text_ and "LINK" in text_ and "Belum terbukti untung" in text_


async def test_the_evaluation_and_the_list_agree_on_what_was_sent(desk: Desk) -> None:
    """Four ways to have something in ``refs``, and only what the owner was told counts."""
    trade = {"kind": "mode_trade", "id": 1, "mode": "futures_hours_long"}
    signal = {"kind": "signal", "id": 2, "source": "strategy"}
    unproven = {"regime_volatility": "high"}  # so its category does not let it out
    kinds: dict[str, dict[str, Any]] = {
        "ETHUSDT": {"refs": [trade], "verdict": "issued"},
        "LINKUSDT": {"refs": [trade | {"mode": mo.TRIALS[1]}], "verdict": "issued"},
        "AVAXUSDT": {"refs": [signal], "verdict": "issued", **unproven},
        "XRPUSDT": {"refs": [signal | {"held": ["direction_limit"]}], "verdict": "issued", **unproven},
        "BTCUSDT": {"reasons": [paper("market_filter", "futures_hours_long")], **unproven},
    }
    told = await desk.found()  # by its category
    ids = {symbol: await desk.found(symbol, **kw) for symbol, kw in kinds.items()} | {"SOLUSDT": told}
    await desk.cycle()
    settings = Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, CATEGORIES_ENABLED=True)
    app = create_app(settings, desk.sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:

        async def listed(q: str) -> dict[str, list[str]]:
            items = (await api.get(f"/api/opportunities?days=30{q}", headers=R)).json()["items"]
            return {x["symbol"]: x["through"] for x in items}

        everything = await listed("")
        assert everything == {
            "SOLUSDT": ["category"],
            "ETHUSDT": ["paper"],
            "LINKUSDT": [],  # a trial without the market filter is a record
            "AVAXUSDT": ["user"],
            "XRPUSDT": [],  # held back by the Risk Engine, so never sent
            "BTCUSDT": [],
        }
        assert await listed("&signal=true") == {k: v for k, v in everything.items() if v}
        assert await listed("&signal=false") == {k: v for k, v in everything.items() if not v}
        got = (await api.get("/api/performance/opportunities", headers=R)).json()
    assert (got["funnel"]["issued"]["found"], got["funnel"]["refused"]["found"]) == (3, 3)
    assert got["funnel"]["by_way"] == {"paper": 1, "user": 1, "category": 1}
    refused = {(f["by"], f["code"]): (f["refused"], f["alone"]["found"]) for f in got["filters"]}
    assert refused[("risk", "direction_limit")] == (1, 1)
    assert refused[("paper", "market_filter")] == (1, 1)
    assert got["categories"]["enabled"] is False  # the tracker's own switch is off in these settings
    assert got["verdict"] == "early" and len(ids) == 6


# ---------------------------------------------------------------------------------------- the migration
def test_the_migration_only_adds_and_can_be_undone(migrated_db: str) -> None:
    config = Config(str(ENGINE_ROOT / "alembic.ini"))
    config.attributes["database_url"] = migrated_db

    async def ask(q: str) -> list[Any]:
        db = create_engine(Settings(DATABASE_URL=migrated_db))
        async with db.begin() as c:
            got = await c.execute(text(q))
            rows = [tuple(str(x) for x in r) for r in got.all()] if got.returns_rows else []
        await db.dispose()
        return rows

    whole = set(asyncio.run(ask(SCHEMA)))
    new = re.compile(
        "opportunity_categories|watchlist_items|category_state|notify_high|notify_chance|notify_watch"
    )
    ours = {x for x in whole if new.search(x[1]) or new.search(x[2])}
    assert len(ours) > 40
    command.stamp(config, "0020")  # as if it had stopped halfway
    command.upgrade(config, "head")
    assert set(asyncio.run(ask(SCHEMA))) == whole
    insert = "INSERT INTO notification_log (fingerprint, kind, text) VALUES ('category:9:new', 'chance', 'x')"
    asyncio.run(ask("DELETE FROM notification_log"))
    asyncio.run(ask(insert))
    command.downgrade(config, "0020")
    before = set(asyncio.run(ask(SCHEMA)))
    changed = {x for x in whole - ours if "ck_notification_log_kind" in x[2]}
    assert before - whole != set() and whole - ours - before == changed  # only the list of kinds
    assert asyncio.run(ask("SELECT kind FROM notification_log")) == [("decision",)]  # the message is kept
    command.upgrade(config, "head")
    assert set(asyncio.run(ask(SCHEMA))) == whole
    asyncio.run(ask("DELETE FROM notification_log"))
