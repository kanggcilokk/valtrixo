"""The decision engine, live. Runs inside the signal engine's transaction for every closed 15m candle:

1. every hour, look for setups on each pair of the Spot and futures universes, score and check them, and open
   the best ones as paper signals waiting for their entry zone. Everything else is WAIT, with the reason;
2. on every candle, advise on held Spot coins and on futures positions recorded in the journal.

It never places an order and never changes the portfolio or the journal's live trades. Spot decisions read
Spot candles, futures decisions futures candles. A pair whose data is late keeps its last decision and gets no
signal.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.backtest.positions import entry_price
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime
from valtrixo.db import backtest_repo as brepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db import forecast_repo as fcrepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    Asset,
    AssetDecision,
    MarketSnapshot,
    ModeTrade,
    PortfolioAsset,
    SetupRecord,
    Signal,
    TradingJournal,
)
from valtrixo.decision import holdings as dh
from valtrixo.decision import linked as lk
from valtrixo.decision import longterm as lt
from valtrixo.decision import modes as mo
from valtrixo.decision import outlook
from valtrixo.decision import paper as pp
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.messages import coin as coin_name
from valtrixo.decision.messages import decision_text, forecast_text, late_text, long_term_text, signal_text
from valtrixo.portfolio.ledger import QUOTE, Kind, replay
from valtrixo.portfolio.lots import DUST, Coin, split
from valtrixo.risk.engine import held_words, is_held
from valtrixo.risk.futures import liquidation_price
from valtrixo.risk.sizing import PortfolioState
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import STRATEGIES

if TYPE_CHECKING:
    from valtrixo.paper.live import SignalEngine, _Run

log = logging.getLogger("valtrixo.decision")
BAR_MS = Timeframe.M15.milliseconds
RECORD_MAX_AGE = timedelta(days=30)
REGIME_SYMBOL = "BTCUSDT"
SETUP_KEY = "engine"  # first part of an engine signal's setup key
LEFTOVER = Decimal("0.005")  # a free part this small next to followed ones is rounding, not a holding
TURN_NEWS = timedelta(days=2)  # an older change of the long-term rule is no news
NO_PURPOSE = "Tujuan koin ini belum kamu pilih, jadi dinilai sebagai jangka pendek. Pilih di Portfolio."
FORECAST_HORIZONS = ("24H", "3D", "7D")  # those that matter for a trade of days
HEALTH_EVERY_MS = 6 * HOUR_MS  # a warning about late data is repeated this often at most
Frames = dict[Timeframe, Bars]


def setup_key(strategy: str, market: str, symbol: str, bar: int) -> str:
    """What makes a signal of this engine one of a kind. A coin may have the same setup on Spot and on futures
    at one close, and those are two signals: without the market the database refuses the second one."""
    where = f"{symbol}:futures" if market == "futures" else symbol
    return f"{SETUP_KEY}:{strategy}:{where}:{bar}"


def setup_parts(setup_key: str) -> tuple[str, int]:
    """(strategy key, open time of the signal's candle) from a signal's setup key."""
    parts = setup_key.split(":")
    return (parts[1] if parts[0] == SETUP_KEY else parts[0]), int(parts[-1])


@dataclass(slots=True)
class _Pair:
    """One pair of a market with what the score needs besides candles."""

    asset: Asset
    quote_volume: float
    spread_bps: float | None


@dataclass(slots=True)
class _Candidate:
    pair: _Pair
    setup: dr.Setup
    facts: dr.SetupFacts
    card: dr.ScoreCard
    checks: dr.Checks
    price: float
    stop: float
    targets: list[float]
    sizing: dict[str, Any] | None
    record: SetupRecord | None

    @property
    def rank(self) -> tuple[bool, float]:
        return (not self.checks.blocked, self.card.total)


@dataclass(slots=True)
class _Market:
    """What a scan of one market shares across its pairs."""

    name: str
    keys: list[str]
    records: dict[str, SetupRecord]
    forecasts: dict[str, list[dict[str, Any]]]
    open: dict[int, Signal]
    state: PortfolioState
    stale: list[str] = field(default_factory=list)


def entry_over_words(signal: Signal) -> str:
    if signal.state == "INVALIDATED":
        return "Sinyal terakhir batal: harga menyentuh stop sebelum entry."
    if signal.state == "EXPIRED" and signal.paper_journal_id is None:
        return "Sinyal terakhir kedaluwarsa tanpa entry."
    if signal.closed_at is not None:
        return "Sinyal terakhir sudah selesai."
    return "Sinyal terakhir sudah terisi dan masih jalan. Zona entry lewat, jangan dikejar."


def record_words(r: SetupRecord | None) -> str:
    if r is None or r.mean_r is None:
        return "Rekam jejak: belum ada."
    verdict = {
        "proven": "lolos uji histori",
        "trial": "belum terbukti",
        "losing": "rugi",
        "unmeasured": "data kurang",
    }.get(r.tier, r.tier)
    return f"Rekam jejak 2 tahun: {r.trades} trade, rata-rata {r.mean_r:+.2f}R setelah biaya ({verdict})."


def _dec(x: float | None) -> Decimal | None:
    return Decimal(str(round(x, 10))) if x is not None and math.isfinite(x) else None


class DecisionService:
    def __init__(self, settings: Settings, engine: SignalEngine) -> None:
        self.settings = settings
        self.engine = engine

    async def run(self, session: AsyncSession, run: _Run) -> None:
        began = time.monotonic()
        summary: dict[str, Any] = {"version": dr.ENGINE_VERSION}
        run.summary["decisions"] = summary
        markets = ["spot"]
        if self.settings.futures_enabled:
            if run.premium:
                markets.append("futures")
            else:
                summary["futures"] = {"error": run.summary.get("futures_error") or "harga futures belum ada"}
        for market in ("spot", "futures"):
            await self._entries_over(session, run, market)
        if (run.bar + BAR_MS) % HOUR_MS == 0:  # every source strategy decides on an hourly close or slower
            for market in markets:
                summary[market] = await self._scan(session, run, market)
        await self._holdings(session, run, summary)
        if "futures" in markets:
            await self._positions(session, run, summary)
        summary["seconds"] = round(time.monotonic() - began, 1)
        log.info("decisions.done", extra=ctx(bar=run.bar, seconds=summary["seconds"]))

    async def _entries_over(self, session: AsyncSession, run: _Run, market: str) -> None:
        """BUY, LONG or SHORT ends when the signal's entry is over: chasing the price is another trade."""
        now = ms_to_datetime(run.bar + BAR_MS)
        for row, signal in await drepo.acted_on(session, market):
            await drepo.decide(
                session,
                row,
                {
                    "market": market,
                    "symbol": row.symbol,
                    "kind": "pair",
                    "decision": "WAIT",
                    "reasons": [entry_over_words(signal)],
                    "risks": [],
                    "signal_id": signal.id,
                    "engine_version": dr.ENGINE_VERSION,
                    "data_as_of": now,
                },
                now,
            )

    # ----------------------------------------------------------------------------------- new signals
    async def _pairs(self, session: AsyncSession, market: str) -> list[_Pair]:
        if market == "futures":
            contracts = [c for c in await frepo.universe(session) if c.universe_rank is not None]
            assets = await frepo.ensure_assets(session, contracts)
            return [
                _Pair(assets[c.symbol], float(c.quote_volume_24h or 0), _float(c.spread_bps))
                for c in contracts
                if c.symbol in assets
            ]
        q = select(Asset).where(Asset.universe_rank.is_not(None)).order_by(Asset.universe_rank)
        ranked = list((await session.execute(q)).scalars())
        newest = (
            select(MarketSnapshot.asset_id, MarketSnapshot.quote_volume_24h, MarketSnapshot.spread_bps)
            .where(MarketSnapshot.asset_id.in_([a.id for a in ranked]))
            .ext(distinct_on(MarketSnapshot.asset_id))
            .order_by(MarketSnapshot.asset_id, MarketSnapshot.captured_at.desc())
        )
        seen = {i: (v, s) for i, v, s in (await session.execute(newest)).all()}
        return [
            _Pair(a, float((seen.get(a.id) or (0, None))[0] or 0), _float((seen.get(a.id) or (0, None))[1]))
            for a in ranked
        ]

    async def _frames(self, session: AsyncSession, market: str, symbol: str) -> Frames:
        if market == "futures":
            return await self.engine._futures_frames(session, symbol)
        return await self.engine._frames(session, symbol)

    async def _forecasts(self, session: AsyncSession, market: str) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        now = ms_to_datetime(self.engine.clock())
        for r in await fcrepo.latest(session, market):
            if r["valid_until"] > now:
                out.setdefault(r["symbol"], []).append(dict(r))
        return out

    async def _scan(self, session: AsyncSession, run: _Run, market: str) -> dict[str, Any]:
        now = ms_to_datetime(run.bar + BAR_MS)
        records = {
            k: r
            for k, r in (await drepo.newest_records(session, market, dr.ENGINE_VERSION)).items()
            if now - r.created_at <= RECORD_MAX_AGE
        }
        q = select(Signal).where(
            Signal.source == "engine",
            Signal.market == market,
            Signal.state.in_(("PENDING_ENTRY", "TRIGGERED", "TP1", "TP2", "TP3")),
        )
        m = _Market(
            market,
            dr.sources(market),
            records,
            await self._forecasts(session, market),
            {s.asset_id: s for s in (await session.execute(q)).scalars()},
            (await trepo.portfolio_state(session, now))[0],
        )
        pairs = await self._pairs(session, market)
        btc = await self._frames(session, market, REGIME_SYMBOL)
        btc_fresh = self.engine._fresh(btc, run)  # every setup and score looks at BTC too
        best: dict[int, _Candidate] = {}
        checked: list[_Pair] = []
        for p in pairs:
            frames = (
                btc
                if p.asset.symbol == REGIME_SYMBOL
                else await self._frames(session, market, p.asset.symbol)
            )
            if not btc_fresh or not self.engine._fresh(frames, run):
                m.stale.append(p.asset.symbol)
                continue
            checked.append(p)
            # off the event loop: the worker keeps receiving candles meanwhile
            setups = await asyncio.to_thread(dr.find_setups, frames, btc, m.keys)
            found = [c for s in setups if (c := self._judge(run, m, p, s)) is not None]
            if found:
                best[p.asset.id] = max(found, key=lambda c: c.rank)
        room = run.risk.max_open_positions - len(m.open)
        ready = [c for i, c in best.items() if not c.checks.blocked and i not in m.open]
        for n, c in enumerate(sorted(ready, key=lambda c: -c.card.total)):
            if n < room:
                m.open[c.pair.asset.id] = await self._open(session, run, m, c)
                run.summary["new_signals"] += 1
            else:
                c.checks.blocked.append(f"Posisi paper {market} sudah penuh ({run.risk.max_open_positions}).")
        await self._forecast_changes(session, m, pairs, now)
        before = await drepo.current(session, market, "pair")
        for p in checked:
            await self._pair_decision(session, m, p, best.get(p.asset.id), before, now)
        names = {p.asset.symbol for p in pairs}
        for (symbol, _ref), row in before.items():
            if symbol not in names:
                await drepo.retire(session, row, now, "Pair keluar dari universe.")
        # one late hour is normal after a restart; two in a row for most pairs is a problem
        old = sum(now - row.data_as_of >= timedelta(hours=2) for row in before.values())
        said = f"health:stale:{market}:"
        if (
            len(m.stale) > len(pairs) / 2
            and old > len(pairs) / 2
            and run.bar - await drepo.last_time(session, said) >= HEALTH_EVERY_MS
        ):
            await drepo.queue_message(
                session,
                f"{said}{run.bar}",
                "health",
                late_text(market, len(m.stale), len(pairs)),
                market=market,
            )
        return {
            "pairs": len(pairs),
            "stale": m.stale,
            "open": len(m.open),
            "records": len(records),
        }

    def _forecast_view(self, m: _Market, symbol: str, side: int) -> tuple[dr.Agreement, dict[str, Any]]:
        """Whether a forecast with a proven direction agrees, and the ranges to show with the signal."""
        shown = []
        agreement: dr.Agreement = "none"
        for r in m.forecasts.get(symbol, []):
            shown.append(
                {
                    "horizon": r["horizon"],
                    "lower_pct": round((math.exp(r["q10"]) - 1) * 100, 2),
                    "upper_pct": round((math.exp(r["q90"]) - 1) * 100, 2),
                    "edge": bool(r["edge"]),
                    "direction": r["direction"] if r["edge"] else None,
                }
            )
            if r["edge"] and r["horizon"] in FORECAST_HORIZONS and r["direction"] != "NEUTRAL":
                with_us = (r["direction"] == "BULLISH") == (side > 0)
                agreement = "against" if not with_us or agreement == "against" else "with"
        order = {h: i for i, h in enumerate(("1H", "4H", "24H", "3D", "7D"))}
        shown.sort(key=lambda x: order.get(str(x["horizon"]), 9))
        return agreement, {"agreement": agreement, "ranges": shown}

    async def _forecast_changes(
        self, session: AsyncSession, m: _Market, pairs: list[_Pair], now: datetime
    ) -> None:
        """Tell when a forecast with a proven direction turns for an open signal, at most every four hours."""
        names = {p.asset.id: p.asset.symbol for p in pairs}
        for asset_id, signal in m.open.items():
            symbol = names.get(asset_id)
            if symbol is None or symbol not in m.forecasts:
                continue
            agreement, view = self._forecast_view(m, symbol, 1 if signal.side == "long" else -1)
            if agreement == (signal.forecast or {}).get("agreement", "none"):
                continue
            signal.forecast = view
            if is_held(signal):
                continue  # the owner was never told of it
            side = "BUY" if m.name == "spot" else signal.side.upper()
            await drepo.queue_message(
                session,
                f"forecast:{signal.id}:{now:%Y-%m-%d}:{now.hour // 4}",
                "decision",
                forecast_text(symbol, side, agreement),
                market=m.name,
                symbol=symbol,
            )

    def _judge(self, run: _Run, m: _Market, p: _Pair, s: dr.Setup) -> _Candidate | None:
        symbol = p.asset.symbol
        premium = run.premium.get(symbol) if m.name == "futures" else None
        if m.name == "futures" and premium is None:
            return None
        price = premium.mark_price if premium else s.features["close"]
        rules = run.rules(m.name)
        plan = dr.plan_for(s.key)
        entry = entry_price(price, rules, s.side)
        levels = plan.levels(
            entry, atr=s.features.get("atr"), structure_stop=s.features.get("structure_stop"), side=s.side
        )
        if levels is None or not s.features.get("atr", math.nan) > 0:
            return None
        stop, targets = levels
        record = m.records.get(s.key)
        tier: dr.Tier = record.tier if record is not None else "unmeasured"  # type: ignore[assignment]
        agreement, _shown = self._forecast_view(m, symbol, s.side)
        facts = dr.facts_from(
            s.features,
            side=s.side,
            tier=tier,
            mean_r=record.mean_r if record else None,
            confluence=s.confluence,
            reward_risk=dr.reward_risk(plan, entry, stop, rules.fee + rules.market_cost),
            quote_volume_24h=p.quote_volume,
            spread_bps=p.spread_bps,
            forecast=agreement,
        )
        card = dr.score(facts)
        # reward/risk is judged here over all targets, so the sizing check on the first target is left out
        sizing = self.engine._sizing(
            run,
            p.asset,
            m.name,
            s.side,
            entry,
            stop,
            targets,
            m.state,
            live_limits=True,
            min_reward_risk=ZERO,
        )
        leverage = int(sizing["leverage"]) if sizing and sizing.get("leverage") else None
        distance = (
            float(sizing["liquidation_distance_pct"]) / 100
            if sizing and sizing.get("liquidation_distance_pct") and leverage
            else None
        )
        checks = dr.check_signal(
            facts,
            total=card.total,
            min_score=self.settings.decision_min_score,
            min_reward_risk=float(run.risk.min_risk_reward),
            sizing_reasons=sizing["reasons"] if sizing else ["Ukuran posisi tidak bisa dihitung."],
            leverage=leverage,
            liquidation_distance=distance,
            stop_distance=abs(entry - stop) / entry,
            funding_rate=premium.funding_rate if premium else None,
        )
        if sizing and premium:
            sizing |= {
                "mark_price": premium.mark_price,
                "funding_rate": premium.funding_rate,
                "next_funding_ms": premium.next_funding_ms,
            }
        return _Candidate(p, s, facts, card, checks, price, stop, targets, sizing, record)

    async def _open(self, session: AsyncSession, run: _Run, m: _Market, c: _Candidate) -> Signal:
        s, asset, bar = c.setup, c.pair.asset, run.bar
        strategy = STRATEGIES[s.key]
        plan = dr.plan_for(s.key)
        up = s.side > 0
        zone = dr.entry_zone(c.price, s.features["atr"], s.side)
        until = ms_to_datetime(bar + BAR_MS * (1 + dr.ENTRY_BARS))
        tps = [*c.targets, None, None, None]
        now = ms_to_datetime(self.engine.clock())
        row = Signal(
            asset_id=asset.id,
            created_at=now,
            strategy_id=await brepo.ensure_strategy(session, strategy.spec),
            setup_key=setup_key(s.key, m.name, asset.symbol, bar),
            direction="BUY" if up else "SELL",
            market=m.name,
            side="long" if up else "short",
            state="PENDING_ENTRY",
            source="engine",
            engine_version=dr.ENGINE_VERSION,
            entry_until=until,
            forecast=self._forecast_view(m, asset.symbol, s.side)[1],
            risks=c.checks.risks,
            score=Decimal(str(c.card.total)),
            score_breakdown=c.card.to_dict(),
            current_price=_dec(c.price),
            entry_low=_dec(zone.low),
            entry_high=_dec(zone.high),
            stop_loss=_dec(c.stop),
            tp1=_dec(tps[0]),
            tp2=_dec(tps[1]),
            tp3=_dec(tps[2]),
            risk_reward=_dec(c.facts.reward_risk),
            timeframe_confirmation={
                "entry_timeframe": strategy.spec.entry_timeframe.value,
                "side": "long" if up else "short",
                "1d_trend_with_trade": c.facts.trend_1d,
                "4h_trend_with_trade": c.facts.trend_4h,
                "btc_with_trade": c.facts.btc_4h,
            },
            indicator_snapshot={k: round(v, 8) if math.isfinite(v) else None for k, v in s.features.items()},
            explanation="; ".join(s.reasons) or "Semua aturan terpenuhi.",
            invalidation={"stop": c.stop, "max_hold_hours": plan.max_hold_hours},
            data_as_of=ms_to_datetime(bar + BAR_MS),
            # never before now (the table requires expires_at > created_at)
            expires_at=max(until + timedelta(hours=plan.max_hold_hours), now + timedelta(minutes=1)),
            exit_plan=plan.to_dict() | {"strategy_version": strategy.spec.version},
            sizing=c.sizing,
        )
        session.add(row)
        await session.flush()
        self.engine._event(
            session,
            row,
            None,
            "PENDING_ENTRY",
            bar + BAR_MS,
            c.price,
            f"{strategy.spec.name}, skor {c.card.total:.0f}: menunggu harga di zona entry",
        )
        told = self.settings.old_engine_messages_enabled
        if self.engine.risk is not None and await self.engine.risk.holds(
            session, run, row, asset.symbol, told=told
        ):
            return row  # written down and followed like any other, but the owner is not told to enter
        await drepo.queue_message(
            session,
            f"signal:{row.id}:new",
            "signal",
            signal_text(asset.symbol, strategy.spec.name, record_words(c.record), row),
            market=m.name,
            symbol=asset.symbol,
        )
        return row

    async def _pair_decision(
        self,
        session: AsyncSession,
        m: _Market,
        p: _Pair,
        c: _Candidate | None,
        before: dict[tuple[str, int], AssetDecision],
        now: datetime,
    ) -> None:
        signal = m.open.get(p.asset.id)
        details: dict[str, Any] = {}
        if c is not None:
            details["best"] = {
                "strategy": c.setup.key,
                "strategy_name": STRATEGIES[c.setup.key].spec.name,
                "side": "long" if c.setup.side > 0 else "short",
                "score": c.card.to_dict(),
                "record": record_words(c.record),
            }
        if signal is not None and signal.state == "PENDING_ENTRY" and not is_held(signal):
            decision = "BUY" if m.name == "spot" else "LONG" if signal.side == "long" else "SHORT"
            reasons, risks = [signal.explanation], list(signal.risks)
            points: Decimal | None = signal.score
        else:
            decision, risks = "WAIT", []
            points = Decimal(str(c.card.total)) if c else None
            if signal is not None and signal.state == "PENDING_ENTRY":
                reasons = [held_words(signal)]
            elif signal is not None:
                reasons = [entry_over_words(signal)]
            elif c is not None:
                reasons = c.checks.blocked
            elif not m.records:
                reasons = [
                    "Rekam jejak strategi belum dihitung (atau sudah lebih dari 30 hari), "
                    "jadi belum ada sinyal yang boleh keluar."
                ]
            else:
                reasons = ["Tidak ada setup di candle jam ini."]
        await drepo.decide(
            session,
            before.get((p.asset.symbol, 0)),
            {
                "market": m.name,
                "symbol": p.asset.symbol,
                "kind": "pair",
                "ref_id": 0,
                "decision": decision,
                "price": _dec(c.price) if c else None,
                "score": points,
                "signal_id": signal.id if signal else None,
                "reasons": reasons,
                "risks": risks,
                "details": details,
                "engine_version": dr.ENGINE_VERSION,
                "data_as_of": now,
            },
            now,
        )

    # ------------------------------------------------------------------------------------- holdings
    def _turned(self, forecasts: Sequence[dict[str, Any]], side: int) -> bool:
        """A forecast with a proven direction points against ``side``."""
        against = "BEARISH" if side > 0 else "BULLISH"
        return any(
            r["edge"] and r["horizon"] in FORECAST_HORIZONS and r["direction"] == against for r in forecasts
        )

    async def _advise(
        self,
        session: AsyncSession,
        before: dict[tuple[str, int], AssetDecision],
        market: str,
        symbol: str,
        kind: str,
        ref_id: int,
        advice: dh.Advice,
        price: float,
        now: datetime,
        extra: dict[str, Any],
    ) -> None:
        row, previous, changed = await drepo.decide(
            session,
            before.get((symbol, ref_id)),
            {
                "market": market,
                "symbol": symbol,
                "kind": kind,
                "ref_id": ref_id,
                "decision": advice.decision,
                "price": _dec(price),
                "reasons": advice.reasons,
                "risks": advice.risks,
                "details": advice.details | extra | {"sell_pct": advice.sell_pct},
                "engine_version": dr.ENGINE_VERSION,
                "data_as_of": now,
            },
            now,
        )
        first_hold = previous is None and advice.decision.startswith("HOLD")
        if not changed or first_hold:
            return
        note = ""
        if advice.sell_pct is not None and extra.get("quantity"):
            part = Decimal(str(extra["quantity"])) * Decimal(str(advice.sell_pct))
            note = f"{float(part):.6g} {symbol.removesuffix(QUOTE)} ({advice.sell_pct * 100:.0f}%)"
        # the same advice for the same subject at most once a day, however often the price crosses a line
        await drepo.queue_message(
            session,
            f"decision:{market}:{symbol}:{kind}:{ref_id}:{advice.decision}:{now:%Y-%m-%d}",
            "decision",
            decision_text(symbol, market, previous, advice, price, note),
            market=market,
            symbol=symbol,
        )
        log.info("decisions.changed", extra=ctx(symbol=symbol, before=previous, now=row.decision))

    async def _holdings(self, session: AsyncSession, run: _Run, summary: dict[str, Any]) -> None:
        now = ms_to_datetime(run.bar + BAR_MS)
        before = await drepo.current(session, "spot", "holding")
        rows = await prepo.active_transactions(session)
        txs = [prepo.to_tx(r) for r in rows]
        state = replay(txs, strict=False)
        parts = split(((prepo.to_tx(r), r.mode_trade_id) for r in rows), strict=False)
        signals = await mrepo.by_id(session, {x.trade_id for c in parts.values() for x in c.open_lots})
        tracked = await prepo.assets(session)
        late: list[str] = []
        kept: set[tuple[str, int]] = set()
        forecasts = await self._forecasts(session, "spot") if state.holdings else {}
        market = supported = None
        if any(a.tracked and a.purpose in ("long", "keep") for a in tracked.values()):
            market = await outlook.market(session, run.bar + BAR_MS)
            supported = outlook.supported(await outlook.test_report(session))
            held = {c for c, h in state.holdings.items() if h.quantity > 0}
            await self._long_term_turn(session, market, bool(supported), tracked, held, now)
        for coin, h in sorted(state.holdings.items()):
            info = tracked.get(coin)
            if h.quantity <= 0 or h.avg_cost is None or (info is not None and not info.tracked):
                continue
            symbol = f"{coin}{QUOTE}"
            part = parts.get(coin, Coin())
            own = float(info.invalidation_price) if info and info.invalidation_price else None
            for lot in part.open_lots:
                kept.add((symbol, lot.trade_id))
                position = lk.Linked(
                    term=mo.term_of(signals[lot.trade_id].mode),
                    side=1,
                    futures=False,
                    entry=float(lot.entry),
                    entry_ms=int(lot.first_at.timestamp() * 1000),
                    bought=float(lot.bought),
                    left=float(lot.left),
                    own_stop=own,
                )
                if not await self._linked(session, run, before, "spot", signals[lot.trade_id], position):
                    late.append(symbol)
            quantity = h.quantity
            if part.open_lots:  # the general advice is only for what follows no signal
                quantity = part.free
                if quantity <= max(DUST, h.quantity * LEFTOVER):
                    continue
            kept.add((symbol, 0))
            buys = [t for t in txs if t.kind is Kind.BUY and t.asset == coin and t.price is not None]
            sells = [t for t in txs if t.kind is Kind.SELL and t.asset == coin]
            if not buys:
                continue
            last = max(buys, key=lambda t: t.executed_at)
            if part.open_lots and part.last_free_buy is not None:
                last = part.last_free_buy
            frames = await self._frames(session, "spot", symbol)
            if not self.engine._fresh(frames, run):
                late.append(symbol)
                continue
            price = float(frames[Timeframe.M15].close[-1])
            held_coin = dh.HeldCoin(
                average_cost=float(h.avg_cost),
                last_buy_ms=int(last.executed_at.timestamp() * 1000),
                last_buy_price=float(last.price or 0),
                last_sell_ms=max((int(t.executed_at.timestamp() * 1000) for t in sells), default=None),
                invalidation=own,
            )
            row = before.get((symbol, 0))
            purpose = info.purpose if info else None
            if purpose == "keep":
                advice = lt.decide_keep(held_coin, market, price)
            elif purpose == "long":
                was_long = row is not None and row.details.get("purpose") == "long"
                if was_long and (market is None or market.kind == "unknown"):
                    late.append(f"{symbol} (data BTC telat)")  # the advice there is stays
                    continue
                advice = lt.decide_long(held_coin, market, price, bool(supported))
            else:
                try:
                    advice = dh.decide_spot(
                        held_coin,
                        frames[Timeframe.D1],
                        frames[Timeframe.H4],
                        price,
                        run.bar + BAR_MS,
                        forecast_down=self._turned(forecasts.get(symbol, []), 1),
                        previous=row.details if row else None,
                        previous_decision=row.decision if row else None,
                    )
                except dh.NotEnoughDataError as exc:
                    late.append(f"{symbol} ({exc})")
                    continue
                advice.details["purpose"] = purpose
                if purpose is None:
                    advice.risks.append(NO_PURPOSE)
            await self._advise(
                session,
                before,
                "spot",
                symbol,
                "holding",
                0,
                advice,
                price,
                now,
                {"quantity": format(quantity.normalize(), "f")},
            )
        for key, row in before.items():
            if key not in kept:
                why = "Koin sudah habis terjual atau tracking dimatikan."
                if key[1]:
                    why = "Posisi dari sinyal ini sudah habis terjual atau tracking dimatikan."
                await drepo.retire(session, row, now, why)
        summary["holdings"] = {"count": len(kept), "stale": late}

    async def _long_term_turn(
        self,
        session: AsyncSession,
        market: lt.MarketNow | None,
        supported: bool,
        assets: dict[str, PortfolioAsset],
        held: set[str],
        now: datetime,
    ) -> None:
        """Tell once that the long-term rule changed sides, where the advice on the coins themselves does not:
        coins that were sold have none, and a rule without a passed test gives none to sell."""
        if market is None or market.kind == "unknown" or now - ms_to_datetime(market.since) > TURN_NEWS:
            return
        coins = sorted(c for c, a in assets.items() if a.purpose == "long" and a.tracked)
        about = [c for c in coins if c not in held] if market.hold else [] if supported else coins
        if about:
            side = "hold" if market.hold else "out"
            await drepo.queue_message(
                session,
                f"longterm:{side}:{ms_to_datetime(market.since):%Y-%m-%d}",
                "decision",
                long_term_text(market, about, supported),
            )

    async def _linked(
        self,
        session: AsyncSession,
        run: _Run,
        before: dict[tuple[str, int], AssetDecision],
        market: str,
        signal: ModeTrade,
        p: lk.Linked,
        journal: TradingJournal | None = None,
    ) -> bool:
        """Advice on something the owner bought because of ``signal``, by that signal's own exits. False when
        its candles are late."""
        symbol, bar = signal.symbol, run.bar
        load = repo.get_closed_candles if market == "spot" else frepo.closed_candles

        async def bars(name: str, tf: Timeframe, limit: int) -> Bars:
            return Bars.from_candles(tf, await load(session, name, tf, limit=limit, end_ms=bar))

        m15 = await bars(symbol, Timeframe.M15, 1000)
        if not len(m15) or int(m15.open_time[-1]) != bar:
            return False
        costs = run.spot if market == "spot" else run.fut
        t: pp.Trade | None
        if p.term == "days":
            key = mo.strategy_of(signal.mode)
            t = pp.follow_own(m15, key, p.entry_ms, p.entry, signal.atr, costs, p.side)
        elif p.term == "trend":
            days = max((bar - p.entry_ms) // DAY_MS, 0) + tr.WARMUP_DAYS + 5
            d1 = await bars(symbol, Timeframe.D1, days)
            rule = mo.rule_of(signal.mode)
            t = pp.follow_own_trend(d1, m15, p.entry_ms, p.entry, signal.atr, p.side, rule, costs)
        else:
            days = max((bar - p.entry_ms) // DAY_MS, 0) + mo.HORIZONS[-1] + 5
            d1 = await bars(symbol, Timeframe.D1, days)
            btc = await bars(REGIME_SYMBOL, Timeframe.D1, days + mo.MARKET_DAYS)
            if not len(btc):
                return False
            d1 = d1.until(int(btc.close_time[-1]))
            healthy = mo.Market.of(btc)
            t = pp.follow_own_weeks(d1, m15, p.entry_ms, p.entry, signal.atr, healthy, costs)
        if t is None:  # no stop fits this price: leave it to what the owner set
            t = pp.Trade("open", p.entry_ms, p.entry)
        price = float(m15.close[-1])
        ref = journal.id if journal is not None else signal.id
        kind = "position" if journal is not None else "holding"
        row = before.get((symbol, ref))
        was = row.details if row is not None else {}
        got = lk.judge(p, t, price, was)
        now = ms_to_datetime(bar + BAR_MS)
        details = got.facts | {
            "stage": got.stage,
            "mode": signal.mode,
            "term": p.term,
            "signal_at": signal.signal_at.isoformat(),
            "quantity": format(Decimal(repr(p.left)).normalize(), "f"),
            "sell_pct": got.sell / p.left if got.sell > 0 and p.left > 0 else None,
            "side": signal.side,
            "leverage": journal.leverage if journal is not None else None,
        }
        await drepo.decide(
            session,
            row,
            {
                "market": market,
                "symbol": symbol,
                "kind": kind,
                "ref_id": ref,
                "decision": got.advice.decision,
                "price": _dec(price),
                "reasons": got.advice.reasons,
                "risks": got.advice.risks,
                "details": details,
                "engine_version": dr.ENGINE_VERSION,
                "data_as_of": now,
            },
            now,
        )
        if was.get("stage") != got.stage:
            await drepo.queue_message(
                session,
                f"own:{market}:{symbol}:{ref}:{got.stage}:{now:%Y-%m-%d}",
                "decision",
                lk.message(p, t, got, coin_name(symbol), price, first=row is None),
                market=market,
                symbol=symbol,
            )
        return True

    async def _positions(self, session: AsyncSession, run: _Run, summary: dict[str, Any]) -> None:
        now = ms_to_datetime(run.bar + BAR_MS)
        before = await drepo.current(session, "futures", "position")
        q = (
            select(TradingJournal, Asset.symbol)
            .join(Asset, Asset.id == TradingJournal.asset_id)
            .where(
                TradingJournal.market == "futures",
                TradingJournal.is_paper.is_(False),
                TradingJournal.exit_time.is_(None),
            )
            .order_by(TradingJournal.id)
        )
        rows = (await session.execute(q)).all()
        forecasts = await self._forecasts(session, "futures") if rows else {}
        signals = await mrepo.by_id(session, {t.mode_trade_id for t, _s in rows if t.mode_trade_id})
        margin = run.risk.maintenance_margin_pct / 100
        late: list[str] = []
        kept: set[tuple[str, int]] = set()
        for trade, symbol in rows:
            kept.add((symbol, trade.id))
            side = 1 if trade.side == "long" else -1
            position = dh.OpenPosition(
                side=side,
                entry=float(trade.entry_price),
                entry_ms=int(trade.entry_time.timestamp() * 1000),
                stop=_float(trade.stop_loss),
                target=_float(trade.take_profit),
                liquidation=float(liquidation_price(trade.entry_price, trade.leverage, margin, side))
                if trade.leverage and trade.leverage > 1
                else None,
            )
            if trade.mode_trade_id in signals:
                followed = lk.Linked(
                    term=mo.term_of(signals[trade.mode_trade_id].mode),
                    side=side,
                    futures=True,
                    entry=position.entry,
                    entry_ms=position.entry_ms,
                    bought=float(trade.quantity),
                    left=float(trade.quantity),
                    own_stop=position.stop,
                    own_target=position.target,
                    liquidation=position.liquidation,
                )
                if not await self._linked(
                    session, run, before, "futures", signals[trade.mode_trade_id], followed, trade
                ):
                    late.append(symbol)
                continue
            frames = await self._frames(session, "futures", symbol)
            if not self.engine._fresh(frames, run):
                late.append(symbol)
                continue
            price = float(frames[Timeframe.M15].close[-1])
            premium = run.premium.get(symbol)
            row = before.get((symbol, trade.id))
            try:
                advice = dh.decide_position(
                    position,
                    frames[Timeframe.D1],
                    frames[Timeframe.H4],
                    price,
                    funding_rate=premium.funding_rate if premium else None,
                    forecast_against=self._turned(forecasts.get(symbol, []), side),
                    previous=row.details if row else None,
                    previous_decision=row.decision if row else None,
                )
            except dh.NotEnoughDataError as exc:
                late.append(f"{symbol} ({exc})")
                continue
            await self._advise(
                session,
                before,
                "futures",
                symbol,
                "position",
                trade.id,
                advice,
                price,
                now,
                {"side": trade.side, "entry": float(trade.entry_price), "leverage": trade.leverage},
            )
        for key, row in before.items():
            if key not in kept:
                await drepo.retire(session, row, now, "Posisi sudah ditutup di Jurnal.")
        summary["positions"] = {"count": len(kept), "stale": late}


ZERO = Decimal(0)


def _float(x: Decimal | None) -> float | None:
    return float(x) if x is not None else None
