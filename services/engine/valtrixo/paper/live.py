"""Live signals and paper trading (phase 4), on Spot or on USDT-M futures (long and short).

Every 15 minutes, once the new 15m candle is stored (30 s after it closes), the worker:

1. moves every open signal forward with the candles that closed since its last update, using the same
   fill and exit rules as the backtester (``backtest.positions``): entry at the open after the signal,
   stop, take-profit ladder, break-even, trailing stop, time limit; futures positions are filled on futures
   candles and pay or receive funding at each settlement;
2. evaluates each enabled live strategy on fresh, closed Spot candles of every universe pair, and opens a
   signal when all of its rules pass on the newest bar. A futures signal is priced from the contract's mark
   price and sized with a leverage recommendation (``risk.futures``);
3. records every state change in ``signal_events`` (append-only), mirrors each signal as a paper trade in the
   journal when paper trading is on, and sends Telegram alerts when they are set up.

4. with the decision engine on (``decision.service``), lets it scan both markets and advise on holdings in the
   same step. Its signals wait for their entry zone (PENDING_ENTRY) and are then followed like any other;
5. follows the PAPER trades of the trading modes that passed their history test (``decision.paper_service``),
   in their own tables.

Signals and paper trades never place orders. Paper trades are sized at your risk per trade; portfolio limits
(open positions, daily loss) are shown on the signal but not applied to paper trades. Spot decisions use Spot
candles, futures decisions the contract's own candles.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.ai.context import check_fresh
from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts import layout
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc
from valtrixo.backtest.positions import (
    ExecutionRules,
    Position,
    apply_funding,
    entry_price,
    open_position,
    step,
    to_trade,
)
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.text import price_text
from valtrixo.core.timeframes import HOUR_MS, MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import backtest_repo as brepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db import futures_repo as frepo
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    FuturesSymbol,
    LiveStrategy,
    MarketCandle,
    RiskSettings,
    Signal,
    SignalEngineState,
    SignalEvent,
)
from valtrixo.decision import rules as dr
from valtrixo.decision.messages import LABEL, Messenger, coin, pct, shares
from valtrixo.decision.paper_service import ModesPaper
from valtrixo.decision.service import DecisionService, setup_parts
from valtrixo.decision.weekly import WeeklyRecap
from valtrixo.market.binance_futures import Funding, FuturesClient, FuturesError, Premium
from valtrixo.risk import engine as risk_engine
from valtrixo.risk.futures import plan_futures_position
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules, plan_long_position
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import PRESETS, ExitPlan
from valtrixo.signals.strategies import REQUIRED_TFS, STRATEGIES, Strategy

log = logging.getLogger("valtrixo.signals.live")
BAR_MS = Timeframe.M15.milliseconds
READY_DELAY_MS = 30_000
MAX_WAIT_MS = 3 * 60_000  # after this, process the bar even if some pairs have not stored it yet
CONTRACTS_REFRESH_MS = 12 * HOUR_MS
OPEN_STATES = ("PENDING_ENTRY", "ACTIVE", "TRIGGERED", "TP1", "TP2", "TP3")
CANDLES = {Timeframe.M15: 600, Timeframe.H1: 400, Timeframe.H4: 300, Timeframe.D1: 300}
NOMINAL_CAPITAL = Decimal(1000)  # used to size paper trades when no trading capital is set
REGIME_SYMBOL = "BTCUSDT"
HUNDRED = Decimal(100)

Bar = tuple[int, float, float, float, float]  # open time, open, high, low, close


def _f(x: float | Decimal | None, nd: int = 8) -> Decimal | None:
    if x is None:
        return None
    v = float(x)
    return Decimal(str(round(v, nd))) if math.isfinite(v) else None


# how a signal can end before it was a trade: the sign, what happened, and why
MISSED = (layout.OFF, "sinyal kedaluwarsa", "Harga tidak masuk zona entry.")
STOPPED = (layout.OFF, "sinyal batal", "Harga menyentuh stop sebelum entry.")
UNSAFE = (layout.OFF, "sinyal batal", "Tidak bisa entry dengan aman.")


def default_live_plan(strategy: Strategy) -> dict[str, Any]:
    return PRESETS[strategy.spec.default_preset].to_dict()


async def ensure_live_rows(session: AsyncSession) -> dict[str, LiveStrategy]:
    rows = {r.strategy_key: r for r in (await session.execute(select(LiveStrategy))).scalars().all()}
    for key, strategy in STRATEGIES.items():
        if key not in rows:
            row = LiveStrategy(
                strategy_key=key,
                enabled=False,
                exit_plan=default_live_plan(strategy),
                market="futures" if strategy.spec.side == "short" else "spot",
            )
            session.add(row)
            rows[key] = row
    await session.flush()
    return rows


@dataclass
class _Run:
    """What one processed bar needs: settings, execution rules per market, futures data."""

    bar: int
    risk: RiskSettings
    spot: ExecutionRules
    fut: ExecutionRules
    contracts: dict[str, FuturesSymbol]
    premium: dict[str, Premium]
    summary: dict[str, Any]
    alerts: list[tuple[str, str]] = field(default_factory=list)
    ai_queue: list[tuple[int, str]] = field(default_factory=list)
    book: Any = None  # the owner's money, read once per step and only when the Risk Engine needs it

    def rules(self, market: str) -> ExecutionRules:
        return self.fut if market == "futures" else self.spot


@dataclass
class _Scan:
    """What the search for new signals shares across pairs within one bar."""

    run: _Run
    live: dict[str, LiveStrategy]
    strategy_ids: dict[str, int]
    open_pairs: set[tuple[int, int]]
    state: PortfolioState


class SignalEngine:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        *,
        telegram: TelegramClient | None = None,
        futures: FuturesClient | None = None,
        ai_client_factory: Callable[[], Any] | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.telegram = telegram or TelegramClient()
        self.futures = futures or FuturesClient(settings.binance_futures_base_url)
        self.ai_client_factory = ai_client_factory
        self.clock = clock
        self.decisions = DecisionService(settings, self) if settings.decision_engine_enabled else None
        paper = settings.decision_engine_enabled and settings.modes_paper_enabled
        self.modes = ModesPaper(settings, self) if paper else None
        self.recap = WeeklyRecap(settings) if settings.decision_engine_enabled else None
        self.risk = risk_engine.RiskEngine(settings) if settings.risk_engine_enabled else None
        self.messenger = Messenger(settings, sessions, self.telegram, clock)
        self._last_check = 0
        self._contracts_at = -CONTRACTS_REFRESH_MS

    # --------------------------------------------------------------------------------------- scheduling
    def target_bar(self) -> int:
        """Open time of the newest 15m bar that closed at least READY_DELAY_MS ago."""
        return Timeframe.M15.last_closed_open_time(self.clock() - READY_DELAY_MS)

    async def tick(self) -> None:
        now = self.clock()
        if now - self._last_check < 15_000:
            return
        self._last_check = now
        await self.refresh_contracts()
        bar = self.target_bar()
        async with self.sessions() as session:
            state = await session.get(SignalEngineState, 1)
            last = int(state.last_bar_open.timestamp() * 1000) if state and state.last_bar_open else None
        if last is not None and bar <= last:
            await self.messenger.flush()  # messages Telegram did not take earlier
            return
        if now - (bar + BAR_MS) < MAX_WAIT_MS and not await self.bar_ready(bar):
            return  # candles are still being stored; look again in a few seconds
        await self.process(bar)

    async def refresh_contracts(self, *, force: bool = False) -> str | None:
        """Store the USDT-M perpetual contracts and their order rules (every 12 hours). Returns an error text
        when Binance Futures cannot be reached."""
        now = self.clock()
        if not force and now - self._contracts_at < CONTRACTS_REFRESH_MS:
            return None
        self._contracts_at = now
        try:
            contracts = await self.futures.contracts()
        except FuturesError as exc:
            log.warning("futures.contracts_failed", extra=ctx(error=str(exc)))
            return str(exc)
        if not contracts:
            return "Binance Futures returned no contracts"
        rows = [
            {
                "symbol": c.symbol,
                "step_size": c.step_size,
                "min_qty": c.min_qty,
                "min_notional": c.min_notional,
                "tick_size": c.tick_size,
                "updated_at": datetime.now(UTC),
            }
            for c in contracts.values()
        ]
        columns = ("step_size", "min_qty", "min_notional", "tick_size", "updated_at")
        async with self.sessions() as session, session.begin():
            stmt = pg_insert(FuturesSymbol).values(rows)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["symbol"], set_={k: stmt.excluded[k] for k in columns}
                )
            )
            await session.execute(delete(FuturesSymbol).where(FuturesSymbol.symbol.not_in(list(contracts))))
        return None

    async def bar_ready(self, bar: int) -> bool:
        """True when every universe pair has stored the closed 15m candle ``bar`` and every higher-timeframe
        candle that closes at the same moment; with a futures strategy live, the futures universe too."""
        close = bar + BAR_MS
        async with self.sessions() as session:
            if self.settings.futures_enabled and (
                self.decisions is not None or await self._futures_live(session)
            ):
                symbols = [c.symbol for c in await frepo.universe(session)]
                for tf in REQUIRED_TFS:
                    if close % tf.milliseconds == 0 and await frepo.count_stored(
                        session, symbols, tf, close - tf.milliseconds
                    ) < len(symbols):
                        return False
            universe = (
                await session.execute(
                    select(func.count()).select_from(Asset).where(Asset.universe_rank.is_not(None))
                )
            ).scalar_one()
            for tf in REQUIRED_TFS:
                if close % tf.milliseconds:
                    continue
                stored = (
                    await session.execute(
                        select(func.count(func.distinct(MarketCandle.asset_id)))
                        .join(Asset, Asset.id == MarketCandle.asset_id)
                        .where(
                            Asset.universe_rank.is_not(None),
                            MarketCandle.timeframe == tf.value,
                            MarketCandle.open_time == ms_to_datetime(close - tf.milliseconds),
                        )
                    )
                ).scalar_one()
                if stored < universe:
                    return False
        return True

    # ---------------------------------------------------------------------------------------- one bar
    async def process(self, bar: int) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "bar": bar,
            "updated": 0,
            "closed": 0,
            "new_signals": 0,
            "stale": [],
            "futures_stale": [],
            "futures_skipped": [],
            "futures_error": None,
        }
        error: str | None = None
        decisions_error: str | None = None
        run: _Run | None = None
        try:
            async with self.sessions() as session, session.begin():
                live = await ensure_live_rows(session)
                risk = await trepo.active_risk_settings(session)
                contracts = {c.symbol: c for c in (await session.execute(select(FuturesSymbol))).scalars()}
                run = _Run(
                    bar=bar,
                    risk=risk,
                    spot=ExecutionRules.from_settings(
                        float(risk.fee_rate_pct), float(risk.slippage_bps), 2.0
                    ),
                    fut=ExecutionRules.from_settings(
                        float(risk.futures_fee_rate_pct),
                        float(risk.slippage_bps),
                        2.0,
                        maker_fee_pct=float(risk.futures_maker_fee_pct),
                    ),
                    contracts=contracts,
                    premium={},
                    summary=summary,
                )
                open_futures = (
                    await session.execute(
                        select(func.count())
                        .select_from(Signal)
                        .where(Signal.state.in_(OPEN_STATES), Signal.market == "futures")
                    )
                ).scalar_one()
                deciding = self.decisions is not None and self.settings.futures_enabled
                if (
                    deciding
                    or open_futures
                    or any(r.enabled and r.market == "futures" for r in live.values())
                ):
                    await self._load_futures(session, run)
                await self._advance_open_signals(session, run, live)
                enabled = [k for k, r in live.items() if r.enabled]
                if enabled:
                    await self._find_new_signals(session, run, enabled, live)
                if self.decisions is not None:
                    decisions_error = await self._decide(session, run, self.decisions)
                if self.modes is not None:
                    await self.modes.run(session, run)
                if self.recap is not None:
                    await self.recap.run(session, bar + BAR_MS)
        except Exception as exc:  # recorded for the dashboard; the next bar is tried again
            error = f"{type(exc).__name__}: {exc}"
            log.exception("signals.process_failed")
        async with self.sessions() as session, session.begin():
            state = await session.get(SignalEngineState, 1)
            if state is not None:
                if error is None:
                    state.last_bar_open = ms_to_datetime(bar)
                state.last_run_at = ms_to_datetime(self.clock())
                state.last_error = error or decisions_error
                state.details = summary
        if run is not None and error is None:
            for kind, text in run.alerts:
                await self.alert(text, kind)
            for signal_id, symbol in run.ai_queue:
                await self._second_opinion(signal_id, symbol)
        await self.messenger.flush()
        if summary["new_signals"] or summary["closed"]:
            log.info("signals.processed", extra=ctx(**{k: v for k, v in summary.items() if k != "stale"}))
        return summary

    @staticmethod
    async def _decide(session: AsyncSession, run: _Run, decisions: DecisionService) -> str | None:
        """The decision engine's step, undone as a whole when it fails. The PAPER modes, the running signals
        and the recap do not wait for it, and the same error is not tried again every few seconds until the
        next candle. Returns what went wrong; the dashboard shows it."""
        before = run.summary["new_signals"]
        try:
            async with session.begin_nested():
                await decisions.run(session, run)
        except Exception as exc:
            log.exception("signals.decisions_failed")
            run.summary["new_signals"] = before
            run.summary["decisions"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            return f"{type(exc).__name__}: {exc}"
        return None

    @staticmethod
    async def _futures_live(session: AsyncSession) -> bool:
        q = (
            select(func.count())
            .select_from(LiveStrategy)
            .where(LiveStrategy.enabled.is_(True), LiveStrategy.market == "futures")
        )
        return bool((await session.execute(q)).scalar_one())

    async def _load_futures(self, session: AsyncSession, run: _Run) -> None:
        if not run.contracts:
            problem = await self.refresh_contracts(force=True)
            if problem:
                run.summary["futures_error"] = problem
                return
            run.contracts = {c.symbol: c for c in (await session.execute(select(FuturesSymbol))).scalars()}
        try:
            run.premium = await self.futures.premium_index()
        except FuturesError as exc:
            run.summary["futures_error"] = str(exc)

    async def _frames(self, session: AsyncSession, symbol: str) -> dict[Timeframe, Bars]:
        return {
            tf: Bars.from_candles(tf, await repo.get_closed_candles(session, symbol, tf, limit=CANDLES[tf]))
            for tf in REQUIRED_TFS
        }

    async def _futures_frames(self, session: AsyncSession, symbol: str) -> dict[Timeframe, Bars]:
        """The contract's own candles, stored by the futures data service. Never Spot candles."""
        return {
            tf: Bars.from_candles(tf, await frepo.closed_candles(session, symbol, tf, limit=CANDLES[tf]))
            for tf in REQUIRED_TFS
        }

    # ----------------------------------------------------------------------------------- new signals
    async def _find_new_signals(
        self, session: AsyncSession, run: _Run, enabled: list[str], live: dict[str, LiveStrategy]
    ) -> None:
        """Spot strategies scan the Spot universe on Spot candles; futures strategies scan the futures
        universe on futures candles only. A pair whose data is late waits for the next bar."""
        summary = run.summary
        spot_keys, fut_keys = [], []
        for k in enabled:
            if live[k].market == "futures":
                if run.premium:  # no futures prices this bar: the reason is in futures_error
                    fut_keys.append(k)
            elif STRATEGIES[k].spec.side != "short":  # shorts exist only on futures
                spot_keys.append(k)
        if not spot_keys and not fut_keys:
            return
        open_rows = (
            await session.execute(
                select(Signal.asset_id, Signal.strategy_id).where(
                    Signal.state.in_(OPEN_STATES), Signal.source == "strategy"
                )
            )
        ).all()
        open_pairs = {(a, s) for a, s in open_rows}
        strategy_ids = {
            k: await brepo.ensure_strategy(session, STRATEGIES[k].spec) for k in spot_keys + fut_keys
        }
        state, _ = await trepo.portfolio_state(session, datetime.now(UTC))
        scan = _Scan(run, live, strategy_ids, open_pairs, state)
        if spot_keys:
            # ranked pairs only: a coin that is just held is watched but gets no new BUY signal
            ranked = select(Asset).where(Asset.universe_rank.is_not(None))
            if self.risk is not None:  # the most traded pair is first in line for what may still be lost
                ranked = ranked.order_by(Asset.universe_rank)
            assets = (await session.execute(ranked)).scalars().all()
            btc = await self._frames(session, REGIME_SYMBOL)
            for asset in assets:
                if all((asset.id, strategy_ids[k]) in open_pairs for k in spot_keys):
                    continue
                frames = btc if asset.symbol == REGIME_SYMBOL else await self._frames(session, asset.symbol)
                if not self._fresh(frames, run):
                    summary["stale"].append(asset.symbol)
                    continue
                await self._scan_pair(session, scan, asset, frames, btc, spot_keys)
        if fut_keys:
            await self._find_futures_signals(session, scan, fut_keys)

    async def _find_futures_signals(self, session: AsyncSession, scan: _Scan, keys: list[str]) -> None:
        run, summary = scan.run, scan.run.summary
        if not self.settings.futures_enabled:
            summary["futures_error"] = (
                "Data futures dimatikan (FUTURES_ENABLED=false); sinyal futures menunggu."
            )
            return
        contracts = await frepo.universe(session)
        if not contracts:
            summary["futures_error"] = "Universe futures belum ada: data futures belum terkumpul."
            return
        contracts = [c for c in contracts if c.universe_rank is not None]
        symbols = [c.symbol for c in contracts]
        # signals refer to an asset row; contracts without a Spot pair of the same name get one
        assets = await frepo.ensure_assets(session, contracts)
        btc = await self._futures_frames(session, REGIME_SYMBOL)
        for sym in symbols:
            asset = assets.get(sym)
            if asset is None:
                summary["futures_skipped"].append(sym)
                continue
            if sym not in run.contracts or sym not in run.premium:
                continue
            if all((asset.id, scan.strategy_ids[k]) in scan.open_pairs for k in keys):
                continue
            frames = btc if sym == REGIME_SYMBOL else await self._futures_frames(session, sym)
            if not self._fresh(frames, run):
                summary["futures_stale"].append(sym)
                continue
            await self._scan_pair(session, scan, asset, frames, btc, keys)

    def _fresh(self, frames: dict[Timeframe, Bars], run: _Run) -> bool:
        m15 = frames[Timeframe.M15]
        return len(m15) > 0 and int(m15.open_time[-1]) == run.bar and not check_fresh(frames, self.clock())

    async def _scan_pair(
        self,
        session: AsyncSession,
        scan: _Scan,
        asset: Asset,
        frames: dict[Timeframe, Bars],
        btc: dict[Timeframe, Bars],
        keys: list[str],
    ) -> None:
        run = scan.run
        for key in keys:
            if (asset.id, scan.strategy_ids[key]) in scan.open_pairs:
                continue
            strategy = STRATEGIES[key]
            sig = strategy.evaluate(frames, btc if len(btc[Timeframe.M15]) else None)
            if not bool(sig.entry[-1]):
                continue
            signal = await self._create_signal(
                session, run, asset, strategy, scan.strategy_ids[key], scan.live[key], sig, frames, scan.state
            )
            scan.open_pairs.add((asset.id, scan.strategy_ids[key]))
            run.summary["new_signals"] += 1
            told = scan.live[key].alerts
            if self.risk is not None and await self.risk.holds(session, run, signal, asset.symbol, told=told):
                continue  # written down and followed like any other, but the owner is not told to enter
            if told:
                run.alerts.append(
                    ("signal", self._signal_text(asset.symbol, strategy, signal, scan.live[key]))
                )
            if scan.live[key].ai_second_opinion:
                run.ai_queue.append((signal.id, asset.symbol))

    async def _create_signal(
        self,
        session: AsyncSession,
        run: _Run,
        asset: Asset,
        strategy: Strategy,
        strategy_id: int,
        live: LiveStrategy,
        sig: Any,
        frames: dict[Timeframe, Bars],
        state: PortfolioState,
    ) -> Signal:
        bar = run.bar
        i = len(sig.entry) - 1
        feats = {k: float(v[i]) for k, v in sig.features.items()}
        market, side = live.market, strategy.spec.sign
        premium = run.premium.get(asset.symbol) if market == "futures" else None
        price = premium.mark_price if premium else float(frames[Timeframe.M15].close[-1])
        plan = ExitPlan.from_dict(live.exit_plan)
        est_entry = entry_price(price, run.rules(market), side)
        levels = plan.levels(
            est_entry, atr=feats.get("atr"), structure_stop=feats.get("structure_stop"), side=side
        )
        stop, targets = levels if levels else (None, [])
        sizing = None
        if stop is not None:
            sizing = self._sizing(run, asset, market, side, est_entry, stop, targets, state, live_limits=True)
            if sizing is not None and premium is not None:
                sizing |= {
                    "mark_price": premium.mark_price,
                    "funding_rate": premium.funding_rate,
                    "next_funding_ms": premium.next_funding_ms,
                }
        snapshot = {k: (round(v, 8) if math.isfinite(v) else None) for k, v in feats.items()}
        up = side > 0
        row = Signal(
            asset_id=asset.id,
            strategy_id=strategy_id,
            setup_key=f"{strategy.spec.key}:{asset.symbol}:{bar}",
            direction="BUY" if up else "SELL",
            market=market,
            side="long" if up else "short",
            state="ACTIVE",
            score=Decimal(100),
            score_breakdown={
                "note": "rule-based signal: every rule passed",
                "rules": {k: True for k in sig.conditions},
            },
            current_price=_f(price),
            entry_low=_f(price if up else price * 0.997),
            entry_high=_f(price * 1.003 if up else price),
            stop_loss=_f(stop),
            tp1=_f(targets[0]) if len(targets) > 0 else None,
            tp2=_f(targets[1]) if len(targets) > 1 else None,
            tp3=_f(targets[2]) if len(targets) > 2 else None,
            risk_reward=Decimal(sizing["targets"][0]["risk_reward"])
            if sizing and sizing["targets"]
            else None,
            timeframe_confirmation={
                "entry_timeframe": strategy.spec.entry_timeframe.value,
                "side": "long" if up else "short",
                "1d_trend_with_trade": (feats.get("d1_close", 0) - feats.get("d1_ema50", 0)) * side > 0,
                "4h_trend_with_trade": (feats.get("h4_ema20", 0) - feats.get("h4_ema50", 0)) * side > 0,
                "btc_with_trade": (feats.get("btc_h4_close", 0) - feats.get("btc_h4_ema50", 0)) * side > 0,
            },
            indicator_snapshot=snapshot,
            explanation="; ".join(sig.reasons(i)) or "Semua aturan terpenuhi.",
            invalidation={"stop": stop, "max_hold_hours": plan.max_hold_hours},
            data_as_of=ms_to_datetime(bar + BAR_MS),
            # the time limit; never before now (the table requires expires_at > created_at)
            expires_at=max(
                ms_to_datetime(bar + 2 * BAR_MS) + timedelta(hours=plan.max_hold_hours),
                datetime.now(UTC) + timedelta(minutes=1),
            ),
            exit_plan=plan.to_dict() | {"strategy_version": strategy.spec.version},
            sizing=sizing,
        )
        session.add(row)
        await session.flush()
        self._event(
            session,
            row,
            None,
            "ACTIVE",
            bar + BAR_MS,
            price,
            f"Semua aturan {strategy.spec.name} terpenuhi di candle "
            f"{strategy.spec.entry_timeframe.value} yang sudah tutup",
        )
        return row

    def _sizing(
        self,
        run: _Run,
        asset: Asset,
        market: str,
        side: int,
        entry: float,
        stop: float,
        targets: list[float],
        state: PortfolioState,
        *,
        live_limits: bool,
        min_reward_risk: Decimal | None = None,
    ) -> dict[str, Any] | None:
        risk = run.risk
        capital = risk.trading_capital if risk.trading_capital > 0 else NOMINAL_CAPITAL
        limits = trepo.limits_from(risk)
        if min_reward_risk is not None:
            limits = replace(limits, min_risk_reward=min_reward_risk)
        if not live_limits:
            # paper trades: no daily-loss, risk/reward or exposure limits; the position limit stays because
            # futures margin per trade is the capital divided by it (the paper portfolio itself is empty)
            limits = RiskLimits(
                limits.risk_per_trade_pct,
                limits.max_open_positions,
                Decimal(100),
                Decimal(0),
                Decimal(100),
                10**6,
            )
        portfolio = state if live_limits else PortfolioState()
        common = {"nominal_capital": risk.trading_capital <= 0}
        try:
            if market == "futures":
                c = run.contracts.get(asset.symbol)
                rules = (
                    SymbolRules(c.step_size, c.min_qty, c.min_notional, c.tick_size)
                    if c
                    else SymbolRules(asset.step_size, asset.min_qty, asset.min_notional, asset.tick_size)
                )
                premium = run.premium.get(asset.symbol)
                fp = plan_futures_position(
                    capital=capital,
                    entry=Decimal(str(entry)),
                    stop=Decimal(str(stop)),
                    targets=[Decimal(str(t)) for t in targets],
                    side="long" if side > 0 else "short",
                    limits=limits,
                    costs=CostModel.from_settings(risk.futures_fee_rate_pct, risk.slippage_bps, None),
                    maker_fee_rate=risk.futures_maker_fee_pct / HUNDRED,
                    rules=rules,
                    portfolio=portfolio,
                    max_leverage=risk.max_leverage,
                    maintenance_margin=risk.maintenance_margin_pct / HUNDRED,
                    funding_rate=Decimal(str(premium.funding_rate)) if premium else None,
                )
                return common | {
                    "status": fp.status,
                    "quantity": format(fp.quantity, "f"),
                    "notional": format(fp.notional, "f"),
                    "risk_amount": format(fp.risk_amount, "f"),
                    "reasons": fp.reasons,
                    "warnings": fp.warnings,
                    "targets": [
                        {"price": format(t.price, "f"), "risk_reward": format(t.risk_reward, "f")}
                        for t in fp.targets
                    ],
                    "leverage": fp.leverage,
                    "max_safe_leverage": fp.max_safe_leverage,
                    "max_leverage": risk.max_leverage,
                    "margin": format(fp.margin, "f"),
                    "liquidation_price": format(fp.liquidation_price, "f"),
                    "liquidation_distance_pct": format(fp.liquidation_distance_pct, "f"),
                    "funding_per_8h": format(fp.funding_per_8h, "f")
                    if fp.funding_per_8h is not None
                    else None,
                }
            plan = plan_long_position(
                capital=capital,
                entry=Decimal(str(entry)),
                stop=Decimal(str(stop)),
                targets=[Decimal(str(t)) for t in targets],
                limits=limits,
                costs=CostModel.from_settings(risk.fee_rate_pct, risk.slippage_bps, None),
                rules=SymbolRules(asset.step_size, asset.min_qty, asset.min_notional, asset.tick_size),
                portfolio=portfolio,
            )
        except ValueError:
            return None
        return common | {
            "status": plan.status,
            "quantity": format(plan.quantity, "f"),
            "notional": format(plan.notional, "f"),
            "risk_amount": format(plan.risk_amount, "f"),
            "reasons": plan.reasons,
            "warnings": plan.warnings,
            "targets": [
                {"price": format(t.price, "f"), "risk_reward": format(t.risk_reward, "f")}
                for t in plan.targets
            ],
        }

    # ------------------------------------------------------------------------------- open signal updates
    async def _bars(
        self, session: AsyncSession, run: _Run, signal: Signal, symbol: str, start: int
    ) -> list[Bar] | None:
        """Closed 15m candles with open time in [start, run.bar]: Spot candles from the database; futures
        candles from the database when all are stored, otherwise from Binance Futures. None when futures data
        is unavailable (the signal catches up later)."""
        if start > run.bar:
            return []
        if signal.market == "futures":
            stored = await frepo.closed_candles(
                session, symbol, Timeframe.M15, start_ms=start, end_ms=run.bar, limit=1000
            )
            if len(stored) == (run.bar - start) // BAR_MS + 1:
                return [
                    (c.open_time, float(c.open), float(c.high), float(c.low), float(c.close)) for c in stored
                ]
            try:
                got = await self.futures.klines(symbol, start, run.bar)
            except FuturesError as exc:
                run.summary["futures_error"] = str(exc)
                return None
            return [(b.open_time, b.open, b.high, b.low, b.close) for b in got]
        rows = await repo.get_closed_candles(
            session, symbol, Timeframe.M15, start_ms=start, end_ms=run.bar, limit=1000
        )
        return [(c.open_time, float(c.open), float(c.high), float(c.low), float(c.close)) for c in rows]

    async def _funding(self, run: _Run, symbol: str, start: int, end: int) -> list[Funding] | None:
        """Funding settlements in (start, end]; fetched only when the window crosses a whole hour."""
        if end <= start or (end // HOUR_MS) == (start // HOUR_MS):
            return []
        try:
            got = await self.futures.funding_history(symbol, start + 1, end)
        except FuturesError as exc:
            run.summary["futures_error"] = str(exc)
            return None
        return [f for f in got if start < f.time <= end]

    async def _advance_open_signals(
        self, session: AsyncSession, run: _Run, live: dict[str, LiveStrategy]
    ) -> None:
        summary = run.summary
        q = (
            select(Signal, Asset)
            .join(Asset, Asset.id == Signal.asset_id)
            .where(Signal.state.in_(OPEN_STATES))
            .order_by(Signal.id)
        )
        rows = (await session.execute(q)).all()
        names = {s.spec.key: s for s in STRATEGIES.values()}
        for signal, asset in rows:
            key, signal_bar = setup_parts(signal.setup_key)
            strategy = names.get(key)
            by_engine = signal.source == "engine"
            notify = by_engine or (live[key].alerts if key in live else True)
            plan = ExitPlan.from_dict(signal.exit_plan)
            rules = run.rules(signal.market)
            side = 1 if signal.side == "long" else -1
            saved = dict(signal.position or {})
            last_seen = int(saved.pop("last_bar", signal_bar))
            funded_until = int(saved.pop("funded_until", 0))
            pos = Position.from_state(saved) if saved else None
            candles = await self._bars(session, run, signal, asset.symbol, last_seen + BAR_MS)
            if candles is None:
                continue  # futures data unavailable this bar
            if not candles:
                if pos is None and run.bar - signal_bar > (dr.ENTRY_BARS if by_engine else 8) * BAR_MS:
                    self._expire(
                        session,
                        signal,
                        run.bar + BAR_MS,
                        None,
                        "Tidak ada candle untuk entry; sinyal kedaluwarsa",
                    )
                    summary["closed"] += 1
                    if by_engine:
                        await self._tell(session, run, signal, asset.symbol, "ended", *MISSED)
                continue
            funding: list[Funding] = []
            if signal.market == "futures":
                start = max(funded_until, pos.entry_time if pos else candles[0][0])
                got = await self._funding(run, asset.symbol, start, candles[-1][0] + BAR_MS - 1)
                if got is None:
                    continue
                funding = got
            summary["updated"] += 1
            for t, o, h, lo, cl in candles:
                if pos is None and by_engine:
                    waiting = self._await_entry(session, signal, side, t, o, h, lo, signal_bar)
                    if waiting is not None:
                        if not waiting:
                            continue
                        summary["closed"] += 1
                        await self._tell(session, run, signal, asset.symbol, "ended", *waiting)
                        break
                if pos is None:
                    if not by_engine and t != signal_bar + BAR_MS:
                        self._expire(
                            session,
                            signal,
                            t,
                            o,
                            "Candle setelah sinyal tidak ada (data bolong); tidak entry",
                        )
                        summary["closed"] += 1
                        break
                    pos = await self._fill(
                        session,
                        run,
                        signal,
                        asset,
                        strategy,
                        plan,
                        rules,
                        side,
                        t,
                        o,
                        None if by_engine else live.get(key),
                    )
                    if pos is None:
                        summary["closed"] += 1
                        if by_engine:
                            await self._tell(session, run, signal, asset.symbol, "ended", *UNSAFE)
                        break
                    funded_until = max(funded_until, t)
                    if notify:
                        await self._tell(
                            session,
                            run,
                            signal,
                            asset.symbol,
                            "entry",
                            layout.NOTED,
                            f"masuk di {price_text(pos.entry_price)}",
                            f"Stop loss di {price_text(pos.stop)}.",
                        )
                funded_until = self._settle(pos, funding, funded_until, t, o)
                fills, reason = step(pos, t, o, h, lo, cl, plan, rules)
                for fill in fills:
                    if fill.reason.startswith("tp"):
                        new = fill.reason.upper()
                        self._event(
                            session,
                            signal,
                            signal.state,
                            new,
                            t,
                            fill.price,
                            f"{new} terisi di {price_text(fill.price)}",
                        )
                        signal.state = new
                        if notify and reason is None:
                            await self._tell(
                                session,
                                run,
                                signal,
                                asset.symbol,
                                new,
                                layout.GOOD,
                                f"{new} tercapai",
                                f"Harga {price_text(fill.price)}, "
                                f"{side * (fill.price / pos.entry_price - 1) * 100:+.1f}% dari entry."
                                + (
                                    " Stop dipindah ke harga entry."
                                    if new == "TP1" and plan.breakeven_after_tp1
                                    else ""
                                ),
                            )
                if reason is not None:
                    await self._close(session, signal, pos, reason, t)
                    summary["closed"] += 1
                    if notify:
                        tr = to_trade(pos, reason)
                        await self._tell(
                            session,
                            run,
                            signal,
                            asset.symbol,
                            "ended",
                            layout.GOOD if tr.pnl_pct > 0 else layout.BAD,
                            f"ditutup, hasil {tr.pnl_pct:+.1f}%",
                            f"Harga {price_text(tr.exit_price)}. Alasannya: {esc(_reason_words(reason))}. "
                            f"Hasil {tr.r_multiple:+.2f}R.",
                        )
                    pos = None
                    break
            if signal.state == "PENDING_ENTRY":
                signal.position = {"last_bar": candles[-1][0], "funded_until": 0}
            if pos is not None:
                last_t = candles[-1][0]
                funded_until = self._settle(pos, funding, funded_until, last_t + BAR_MS - 1, candles[-1][4])
                signal.position = pos.to_state() | {"last_bar": last_t, "funded_until": funded_until}

    def _await_entry(
        self,
        session: AsyncSession,
        signal: Signal,
        side: int,
        t: int,
        o: float,
        high: float,
        low: float,
        signal_bar: int,
    ) -> tuple[str, str, str] | tuple[()] | None:
        """One candle of an engine signal that waits for its entry zone: None to enter at this open, nothing
        to wait on, or what to tell when the signal ended without an entry."""
        zone = dr.Zone(float(signal.entry_low or 0), float(signal.entry_high or 0))
        stop = float(signal.stop_loss or 0)
        if t > signal_bar + BAR_MS * dr.ENTRY_BARS:
            why = "Harga tidak kembali ke zona entry sampai batas waktunya; tidak entry"
            self._expire(session, signal, t, o, why)
            return MISSED
        what = dr.entry_step(zone, stop, side, o, high, low)
        if what == "invalid":
            why = "Harga menyentuh stop sebelum entry; setup batal"
            self._event(session, signal, signal.state, "INVALIDATED", t, o, why)
            signal.state, signal.closed_at = "INVALIDATED", datetime.now(UTC)
            return STOPPED
        return None if what == "fill" else ()

    async def _tell(
        self,
        session: AsyncSession,
        run: _Run,
        signal: Signal,
        symbol: str,
        step_: str,
        sign: str,
        what: str,
        body: str,
    ) -> None:
        """An update about an open signal. The decision engine's go through the message log, once each."""
        if risk_engine.is_held(signal):
            return  # the owner was never told of it
        engine = signal.source == "engine"
        where = "Spot" if signal.market == "spot" else f"Futures {signal.side}"
        text = layout.message(
            layout.title(sign, f"{coin(symbol)}: {what}", LABEL if engine else "strategi pantauanmu", where),
            body,
        )
        if not engine:
            run.alerts.append(("exit", text))
            return
        await drepo.queue_message(
            session, f"signal:{signal.id}:{step_}", "exit", text, market=signal.market, symbol=symbol
        )

    @staticmethod
    def _settle(
        pos: Position | None, funding: list[Funding], funded_until: int, upto: int, price: float
    ) -> int:
        """Apply the funding settlements in (funded_until, upto] that came after the entry."""
        if pos is None:
            return funded_until
        for f in funding:
            if funded_until < f.time <= upto and f.time > pos.entry_time:
                apply_funding(pos, f.rate, f.mark_price or price)
                funded_until = f.time
        return funded_until

    def _expire(
        self, session: AsyncSession, signal: Signal, t: int, price: float | None, reason: str
    ) -> None:
        self._event(session, signal, signal.state, "EXPIRED", t, price, reason)
        signal.state, signal.closed_at = "EXPIRED", datetime.now(UTC)

    async def _fill(
        self,
        session: AsyncSession,
        run: _Run,
        signal: Signal,
        asset: Asset,
        strategy: Strategy | None,
        plan: ExitPlan,
        rules: ExecutionRules,
        side: int,
        t: int,
        o: float,
        live: LiveStrategy | None,
    ) -> Position | None:
        snap = signal.indicator_snapshot or {}
        entry = entry_price(o, rules, side)
        levels = plan.levels(entry, atr=snap.get("atr"), structure_stop=snap.get("structure_stop"), side=side)
        if levels is None:
            self._expire(
                session, signal, t, o, "Di harga entry, stop tidak bisa dipasang dengan wajar; tidak entry"
            )
            return None
        stop, targets = levels
        sized = self._sizing(
            run, asset, signal.market, side, entry, stop, targets, PortfolioState(), live_limits=False
        )
        if not sized or Decimal(sized["quantity"]) <= 0:
            self._expire(session, signal, t, o, "Ukuran posisi jadi nol; tidak entry")
            return None
        qty = float(sized["quantity"])
        pos = open_position(
            symbol=asset.symbol,
            signal_time=setup_parts(signal.setup_key)[1],
            time=t,
            ref_open=o,
            entry=entry,
            stop=stop,
            targets=targets,
            quantity=qty,
            risk_amount=float(sized["risk_amount"]),
            plan=plan,
            rules=rules,
            reasons=[signal.explanation],
            side=side,
            atr=snap.get("atr"),
        )
        signal.stop_loss = _f(stop)
        signal.tp1 = _f(targets[0]) if targets else None
        signal.tp2 = _f(targets[1]) if len(targets) > 1 else None
        signal.tp3 = _f(targets[2]) if len(targets) > 2 else None
        if signal.market == "futures":
            signal.sizing = (signal.sizing or {}) | {
                "paper": {k: sized.get(k) for k in ("quantity", "leverage", "margin", "liquidation_price")}
            }
        self._event(
            session,
            signal,
            signal.state,
            "TRIGGERED",
            t,
            entry,
            f"Paper {'beli' if side > 0 else 'short'} di open {price_text(o)}, "
            f"termasuk biaya = {price_text(entry)}",
        )
        signal.state = "TRIGGERED"
        if live is None or live.paper_trading:
            entry_row = await trepo.create_entry(
                session,
                {
                    "asset_id": asset.id,
                    "signal_id": signal.id,
                    "strategy_id": signal.strategy_id,
                    "is_paper": True,
                    "market": signal.market,
                    "side": signal.side,
                    "leverage": sized.get("leverage") if signal.market == "futures" else None,
                    "entry_time": ms_to_datetime(t),
                    "entry_price": _f(entry),
                    "quantity": Decimal(sized["quantity"]),
                    "stop_loss": _f(stop),
                    "take_profit": _f(targets[0]) if targets else None,
                    "fees": _f(pos.entry_fee, 8) or Decimal(0),
                    "setup": (strategy.spec.name if strategy else signal.setup_key.split(":")[0])[:80],
                    "notes": "Dibuka otomatis oleh mesin sinyal (paper trade).",
                    "tags": ["auto-paper", "engine"] if signal.source == "engine" else ["auto-paper"],
                },
            )
            signal.paper_journal_id = entry_row.id
        return pos

    async def _close(self, session: AsyncSession, signal: Signal, pos: Position, reason: str, t: int) -> None:
        tr = to_trade(pos, reason)
        final = "COMPLETED" if tr.targets_hit else ("EXPIRED" if reason == "time" else "STOPPED")
        self._event(
            session,
            signal,
            signal.state,
            final,
            t,
            tr.exit_price,
            f"Ditutup: {_reason_words(reason)} di {price_text(tr.exit_price)} ({tr.r_multiple:+.2f}R)",
        )
        signal.state = final
        signal.position = pos.to_state() | {"last_bar": t}
        signal.result_r = _f(tr.r_multiple, 4)
        signal.result_pct = _f(tr.pnl_pct, 4)
        signal.closed_at = ms_to_datetime(t + BAR_MS)
        if signal.paper_journal_id:
            await trepo.update_entry(
                session,
                signal.paper_journal_id,
                {
                    "exit_time": ms_to_datetime(tr.exit_time + BAR_MS - MINUTE_MS),
                    "exit_price": _f(tr.exit_price),
                    "fees": _f(tr.fees, 8),
                    "funding": _f(tr.funding, 8) or Decimal(0),
                    "realized_pnl": _f(tr.pnl, 8),
                },
            )

    def _event(
        self,
        session: AsyncSession,
        signal: Signal,
        from_state: str | None,
        to_state: str,
        t: int,
        price: float | None,
        reason: str,
    ) -> None:
        session.add(
            SignalEvent(
                signal_id=signal.id,
                from_state=from_state,
                to_state=to_state,
                occurred_at=ms_to_datetime(t),
                price=_f(price) if price is not None else None,
                reason=reason,
                snapshot={
                    "state": to_state,
                    "stop": float(signal.stop_loss) if signal.stop_loss else None,
                    "tp1": float(signal.tp1) if signal.tp1 else None,
                    "setup_key": signal.setup_key,
                },
            )
        )

    # ------------------------------------------------------------------------------------------- alerts
    def _signal_text(self, symbol: str, strategy: Strategy, signal: Signal, live: LiveStrategy) -> str:
        plan = ExitPlan.from_dict(live.exit_plan)
        futures = signal.market == "futures"
        side = 1 if signal.side == "long" else -1
        price = float(signal.current_price) if signal.current_price else 0.0
        word = "BUY" if not futures else "LONG" if side > 0 else "SHORT"
        rows = [("Entry", price_text(price), "")]
        if signal.stop_loss and price:
            stop = float(signal.stop_loss)
            rows.append(("Stop", price_text(stop), pct(stop, price)))
        for n, tp in enumerate((signal.tp1, signal.tp2, signal.tp3), 1):
            if tp is not None and n <= len(plan.take_profits) and price:
                rows.append((f"TP{n}", price_text(float(tp)), pct(float(tp), price)))
        s = signal.sizing or {}
        if futures and s.get("leverage"):
            rows.append(("Likuidasi", price_text(float(s["liquidation_price"])), ""))
        how = [
            f"Masuk di harga pasar{' (mark price)' if futures else ''}, di open candle berikutnya.",
            shares(plan, "Jual" if side > 0 else "Tutup"),
            f"Ditahan maksimal {plan.max_hold_hours:g} jam.",
        ]
        amount = []
        if futures and s.get("leverage"):
            amount.append(f"Leverage {s['leverage']}x isolated, margin {s['margin']} USDT")
        if s.get("quantity"):
            note = ", dari modal contoh 1.000 USDT" if s.get("nominal_capital") else ""
            amount.append(
                f"{s['quantity']} {coin(symbol)} (sekitar {s['notional']} USDT), "
                f"risiko {s['risk_amount']} USDT{note}"
            )
            if s.get("status") == "blocked":
                amount.append(
                    "Batas risikomu akan menolak trade ini: " + esc("; ".join(s.get("reasons", [])))
                )
        if futures and s.get("funding_rate") is not None:
            rate = float(s["funding_rate"])
            who = "long bayar" if rate > 0 else "short bayar" if rate < 0 else "tidak ada yang bayar"
            amount.append(f"Funding {rate * 100:.4f}% per settlement ({who})")
        name = f"{esc(strategy.spec.name)} v{esc(strategy.spec.version)}"
        return layout.message(
            layout.title(
                layout.BUY if side > 0 else layout.SHORT,
                f"{word} {coin(symbol)}",
                "strategi pantauanmu",
                f"{'Futures' if futures else 'Spot'}, {name}",
            ),
            "\n".join(x for x in (layout.levels(rows), *how) if x),
            layout.section("Ukuran", *amount),
            layout.section("Risk Engine", *map(esc, risk_engine.note(signal))),
            layout.fold("Alasan: " + esc(signal.explanation)[:600]),
            layout.small("Paper trade dibuka di candle berikutnya.") if live.paper_trading else "",
        )

    async def alert(self, text: str, kind: str = "signal") -> bool:
        async with self.sessions() as session:
            cfg = await session.get(AlertSettings, 1)
        if not cfg or not cfg.enabled or not cfg.telegram_token_encrypted or not cfg.telegram_chat_id:
            return False
        if (kind == "signal" and not cfg.notify_signals) or (kind == "exit" and not cfg.notify_exits):
            return False
        try:
            box = KeyBox(self.settings.ai_key_encryption_secret)
            token = box.decrypt("telegram", cfg.telegram_token_encrypted)
            await self.telegram.send(token, cfg.telegram_chat_id, text)
            return True
        except (KeyBoxError, TelegramError) as exc:
            log.warning("alerts.telegram_failed", extra=ctx(error=str(exc)))
            return False

    async def _second_opinion(self, signal_id: int, symbol: str) -> None:
        if self.ai_client_factory is None:
            return
        from valtrixo.ai import service as ai

        client = self.ai_client_factory()
        try:
            async with self.sessions() as session, session.begin():
                pred = await ai.analyze(
                    session, self.settings, client, symbol, now=ms_to_datetime(self.clock())
                )
                sig = await session.get(Signal, signal_id)
                if sig is not None:
                    sig.ai_prediction_id = pred.id
                text = layout.message(
                    layout.title(
                        layout.NOTED,
                        f"Pendapat AI soal {coin(symbol)}: {esc(pred.action)}",
                        under=f"Keyakinan {pred.confidence}/100, {esc(pred.model)}",
                    ),
                    esc((pred.summary or "")[:800]),
                )
            await self.alert(text)
        except Exception as exc:
            log.warning("signals.ai_failed", extra=ctx(symbol=symbol, error=str(exc)))
            head = layout.title(layout.WARNING, f"Pendapat AI soal {coin(symbol)} gagal")
            await self.alert(layout.message(head, esc(str(exc)[:200])))
        finally:
            await client.aclose()


def _reason_words(reason: str) -> str:
    return {
        "stop": "stop loss",
        "breakeven": "stop di entry setelah TP1",
        "trail": "trailing stop",
        "time": "batas waktu",
        "tp1": "TP1",
        "tp2": "TP2",
        "tp3": "TP3",
    }.get(reason, reason)
