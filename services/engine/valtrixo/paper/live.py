"""Live signals and paper trading (phase 4).

Every 15 minutes, once the new 15m candle is stored (30 s after it closes), the worker:

1. moves every open signal forward with the candles that closed since its last update, using the same
   fill and exit rules as the backtester (``backtest.positions``): entry at the open after the signal,
   stop, take-profit ladder, break-even, trailing stop, time limit;
2. evaluates each enabled live strategy on fresh, closed candles of every universe pair, and opens a signal
   when all of its rules pass on the newest bar;
3. records every state change in ``signal_events`` (append-only), mirrors each signal as a paper trade in the
   journal when paper trading is on, and sends Telegram alerts when they are set up.

Signals and paper trades never place orders. Paper trades are sized at your risk per trade; portfolio limits
(open positions, daily loss) are shown on the signal but not applied to paper trades.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.ai.context import check_fresh
from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc
from valtrixo.backtest.positions import ExecutionRules, Position, open_position, step, to_trade
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.timeframes import MINUTE_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import backtest_repo as brepo
from valtrixo.db import repositories as repo
from valtrixo.db import trading_repo as trepo
from valtrixo.db.models import (
    AlertSettings,
    Asset,
    LiveStrategy,
    MarketCandle,
    Signal,
    SignalEngineState,
    SignalEvent,
)
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules, plan_long_position
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import PRESETS, ExitPlan
from valtrixo.signals.strategies import REQUIRED_TFS, STRATEGIES, Strategy

log = logging.getLogger("valtrixo.signals.live")
BAR_MS = Timeframe.M15.milliseconds
READY_DELAY_MS = 30_000
MAX_WAIT_MS = 3 * 60_000  # after this, process the bar even if some pairs have not stored it yet
OPEN_STATES = ("ACTIVE", "TRIGGERED", "TP1", "TP2", "TP3")
CANDLES = {Timeframe.M15: 600, Timeframe.H1: 400, Timeframe.H4: 300, Timeframe.D1: 300}
NOMINAL_CAPITAL = Decimal(1000)  # used to size paper trades when no trading capital is set
REGIME_SYMBOL = "BTCUSDT"


def _f(x: float | Decimal | None, nd: int = 8) -> Decimal | None:
    if x is None:
        return None
    v = float(x)
    return Decimal(str(round(v, nd))) if math.isfinite(v) else None


def _px(x: float) -> str:
    return f"{x:,.8g}" if x < 1 else f"{x:,.6g}"


def default_live_plan(strategy: Strategy) -> dict[str, Any]:
    return PRESETS[strategy.spec.default_preset].to_dict()


async def ensure_live_rows(session: AsyncSession) -> dict[str, LiveStrategy]:
    rows = {r.strategy_key: r for r in (await session.execute(select(LiveStrategy))).scalars().all()}
    for key, strategy in STRATEGIES.items():
        if key not in rows:
            row = LiveStrategy(strategy_key=key, enabled=False, exit_plan=default_live_plan(strategy))
            session.add(row)
            rows[key] = row
    await session.flush()
    return rows


class SignalEngine:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        *,
        telegram: TelegramClient | None = None,
        ai_client_factory: Callable[[], Any] | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.telegram = telegram or TelegramClient()
        self.ai_client_factory = ai_client_factory
        self.clock = clock
        self._last_check = 0

    # --------------------------------------------------------------------------------------- scheduling
    def target_bar(self) -> int:
        """Open time of the newest 15m bar that closed at least READY_DELAY_MS ago."""
        return Timeframe.M15.last_closed_open_time(self.clock() - READY_DELAY_MS)

    async def tick(self) -> None:
        now = self.clock()
        if now - self._last_check < 15_000:
            return
        self._last_check = now
        bar = self.target_bar()
        async with self.sessions() as session:
            state = await session.get(SignalEngineState, 1)
            last = int(state.last_bar_open.timestamp() * 1000) if state and state.last_bar_open else None
        if last is not None and bar <= last:
            return
        if now - (bar + BAR_MS) < MAX_WAIT_MS and not await self.bar_ready(bar):
            return  # candles are still being stored; look again in a few seconds
        await self.process(bar)

    async def bar_ready(self, bar: int) -> bool:
        """True when every universe pair has stored the closed 15m candle ``bar`` and every higher-timeframe
        candle that closes at the same moment."""
        close = bar + BAR_MS
        async with self.sessions() as session:
            universe = (
                await session.execute(
                    select(func.count()).select_from(Asset).where(Asset.in_universe.is_(True))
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
                            Asset.in_universe.is_(True),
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
        summary: dict[str, Any] = {"bar": bar, "updated": 0, "closed": 0, "new_signals": 0, "stale": []}
        error: str | None = None
        alerts: list[tuple[str, str]] = []
        ai_queue: list[tuple[int, str]] = []
        try:
            async with self.sessions() as session, session.begin():
                live = await ensure_live_rows(session)
                risk = await trepo.active_risk_settings(session)
                rules = ExecutionRules.from_settings(float(risk.fee_rate_pct), float(risk.slippage_bps), 2.0)
                await self._advance_open_signals(session, bar, rules, risk, live, summary, alerts)
                enabled = [k for k, r in live.items() if r.enabled]
                if enabled:
                    await self._find_new_signals(
                        session, bar, enabled, live, rules, risk, summary, alerts, ai_queue
                    )
        except Exception as exc:  # recorded for the dashboard; the next bar is tried again
            error = f"{type(exc).__name__}: {exc}"
            log.exception("signals.process_failed")
        async with self.sessions() as session, session.begin():
            state = await session.get(SignalEngineState, 1)
            if state is not None:
                if error is None:
                    state.last_bar_open = ms_to_datetime(bar)
                state.last_run_at = ms_to_datetime(self.clock())
                state.last_error = error
                state.details = summary
        for kind, text in alerts:
            await self.alert(text, kind)
        for signal_id, symbol in ai_queue:
            await self._second_opinion(signal_id, symbol)
        if summary["new_signals"] or summary["closed"]:
            log.info("signals.processed", extra=ctx(**{k: v for k, v in summary.items() if k != "stale"}))
        return summary

    async def _frames(self, session: AsyncSession, symbol: str) -> dict[Timeframe, Bars]:
        return {
            tf: Bars.from_candles(tf, await repo.get_closed_candles(session, symbol, tf, limit=CANDLES[tf]))
            for tf in REQUIRED_TFS
        }

    async def _find_new_signals(
        self,
        session: AsyncSession,
        bar: int,
        enabled: list[str],
        live: dict[str, LiveStrategy],
        rules: ExecutionRules,
        risk: Any,
        summary: dict[str, Any],
        alerts: list[tuple[str, str]],
        ai_queue: list[tuple[int, str]],
    ) -> None:
        assets = (await session.execute(select(Asset).where(Asset.in_universe.is_(True)))).scalars().all()
        open_rows = (
            await session.execute(
                select(Signal.asset_id, Signal.strategy_id).where(Signal.state.in_(OPEN_STATES))
            )
        ).all()
        open_pairs = {(a, s) for a, s in open_rows}
        strategy_ids = {k: await brepo.ensure_strategy(session, STRATEGIES[k].spec) for k in enabled}
        btc = await self._frames(session, REGIME_SYMBOL)
        now = self.clock()
        state, _ = await trepo.portfolio_state(session, datetime.now(UTC))
        for asset in assets:
            if all((asset.id, strategy_ids[k]) in open_pairs for k in enabled):
                continue
            frames = btc if asset.symbol == REGIME_SYMBOL else await self._frames(session, asset.symbol)
            m15 = frames[Timeframe.M15]
            if len(m15) == 0 or int(m15.open_time[-1]) != bar or check_fresh(frames, now):
                summary["stale"].append(asset.symbol)
                continue
            for key in enabled:
                if (asset.id, strategy_ids[key]) in open_pairs:
                    continue
                strategy = STRATEGIES[key]
                sig = strategy.evaluate(frames, btc if len(btc[Timeframe.M15]) else None)
                if not bool(sig.entry[-1]):
                    continue
                signal = await self._create_signal(
                    session,
                    asset,
                    strategy,
                    strategy_ids[key],
                    live[key],
                    sig,
                    frames,
                    rules,
                    risk,
                    state,
                    bar,
                )
                open_pairs.add((asset.id, strategy_ids[key]))
                summary["new_signals"] += 1
                if live[key].alerts:
                    alerts.append(("signal", self._signal_text(asset.symbol, strategy, signal, live[key])))
                if live[key].ai_second_opinion:
                    ai_queue.append((signal.id, asset.symbol))

    async def _create_signal(
        self,
        session: AsyncSession,
        asset: Asset,
        strategy: Strategy,
        strategy_id: int,
        live: LiveStrategy,
        sig: Any,
        frames: dict[Timeframe, Bars],
        rules: ExecutionRules,
        risk: Any,
        state: PortfolioState,
        bar: int,
    ) -> Signal:
        i = len(sig.entry) - 1
        feats = {k: float(v[i]) for k, v in sig.features.items()}
        close = float(frames[Timeframe.M15].close[-1])
        plan = ExitPlan.from_dict(live.exit_plan)
        est_entry = close * (1 + rules.market_cost)
        levels = plan.levels(est_entry, atr=feats.get("atr"), structure_stop=feats.get("structure_stop"))
        stop, targets = levels if levels else (None, [])
        sizing = None
        if stop is not None:
            sizing = self._sizing(risk, asset, est_entry, stop, targets, state, live_limits=True)
        snapshot = {k: (round(v, 8) if math.isfinite(v) else None) for k, v in feats.items()}
        row = Signal(
            asset_id=asset.id,
            strategy_id=strategy_id,
            setup_key=f"{strategy.spec.key}:{asset.symbol}:{bar}",
            direction="BUY",
            state="ACTIVE",
            score=Decimal(100),
            score_breakdown={
                "note": "rule-based signal: every rule passed",
                "rules": {k: True for k in sig.conditions},
            },
            current_price=_f(close),
            entry_low=_f(close),
            entry_high=_f(close * 1.003),
            stop_loss=_f(stop),
            tp1=_f(targets[0]) if len(targets) > 0 else None,
            tp2=_f(targets[1]) if len(targets) > 1 else None,
            tp3=_f(targets[2]) if len(targets) > 2 else None,
            risk_reward=Decimal(sizing["targets"][0]["risk_reward"])
            if sizing and sizing["targets"]
            else None,
            timeframe_confirmation={
                "entry_timeframe": strategy.spec.entry_timeframe.value,
                "1d_uptrend": feats.get("d1_close", 0) > feats.get("d1_ema50", math.inf),
                "4h_uptrend": feats.get("h4_ema20", 0) > feats.get("h4_ema50", math.inf),
                "btc_not_falling": feats.get("btc_h4_close", 0) > feats.get("btc_h4_ema50", math.inf),
            },
            indicator_snapshot=snapshot,
            explanation="; ".join(sig.reasons(i)) or "All rules passed.",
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
            close,
            f"All rules of {strategy.spec.name} passed on the closed "
            f"{strategy.spec.entry_timeframe.value} candle",
        )
        return row

    def _sizing(
        self,
        risk: Any,
        asset: Asset,
        entry: float,
        stop: float,
        targets: list[float],
        state: PortfolioState,
        *,
        live_limits: bool,
    ) -> dict[str, Any] | None:
        capital = risk.trading_capital if risk.trading_capital > 0 else NOMINAL_CAPITAL
        limits = trepo.limits_from(risk)
        if not live_limits:
            limits = RiskLimits(
                limits.risk_per_trade_pct, 10**6, Decimal(100), Decimal(0), Decimal(100), 10**6
            )
        try:
            plan = plan_long_position(
                capital=capital,
                entry=Decimal(str(entry)),
                stop=Decimal(str(stop)),
                targets=[Decimal(str(t)) for t in targets],
                limits=limits,
                costs=CostModel.from_settings(risk.fee_rate_pct, risk.slippage_bps, None),
                rules=SymbolRules(asset.step_size, asset.min_qty, asset.min_notional, asset.tick_size),
                portfolio=state if live_limits else PortfolioState(),
            )
        except ValueError:
            return None
        return {
            "status": plan.status,
            "quantity": format(plan.quantity, "f"),
            "notional": format(plan.notional, "f"),
            "risk_amount": format(plan.risk_amount, "f"),
            "nominal_capital": risk.trading_capital <= 0,
            "reasons": plan.reasons,
            "warnings": plan.warnings,
            "targets": [
                {"price": format(t.price, "f"), "risk_reward": format(t.risk_reward, "f")}
                for t in plan.targets
            ],
        }

    # ------------------------------------------------------------------------------- open signal updates
    async def _advance_open_signals(
        self,
        session: AsyncSession,
        bar: int,
        rules: ExecutionRules,
        risk: Any,
        live: dict[str, LiveStrategy],
        summary: dict[str, Any],
        alerts: list[tuple[str, str]],
    ) -> None:
        q = (
            select(Signal, Asset)
            .join(Asset, Asset.id == Signal.asset_id)
            .where(Signal.state.in_(OPEN_STATES))
            .order_by(Signal.id)
        )
        rows = (await session.execute(q)).all()
        names = {s.spec.key: s for s in STRATEGIES.values()}
        for signal, asset in rows:
            key = signal.setup_key.split(":", 1)[0]
            strategy = names.get(key)
            notify = live[key].alerts if key in live else True
            plan = ExitPlan.from_dict(signal.exit_plan)
            signal_bar = int(signal.setup_key.rsplit(":", 1)[1])
            saved = {k: v for k, v in (signal.position or {}).items() if k != "last_bar"}
            pos = Position.from_state(saved) if saved else None
            last_seen = int(signal.position.get("last_bar", signal_bar)) if signal.position else signal_bar
            candles = await repo.get_closed_candles(
                session, asset.symbol, Timeframe.M15, start_ms=last_seen + BAR_MS, end_ms=bar, limit=1000
            )
            if not candles:
                if pos is None and bar - signal_bar > 8 * BAR_MS:
                    self._event(
                        session,
                        signal,
                        signal.state,
                        "EXPIRED",
                        bar + BAR_MS,
                        None,
                        "No candle arrived to enter on; signal expired",
                    )
                    signal.state, signal.closed_at = "EXPIRED", datetime.now(UTC)
                    summary["closed"] += 1
                continue
            summary["updated"] += 1
            for c in candles:
                t = c.open_time
                o, h, lo, cl = float(c.open), float(c.high), float(c.low), float(c.close)
                if pos is None:
                    if t != signal_bar + BAR_MS:
                        self._event(
                            session,
                            signal,
                            signal.state,
                            "EXPIRED",
                            t,
                            o,
                            "The candle after the signal is missing (data gap); no entry",
                        )
                        signal.state, signal.closed_at = "EXPIRED", datetime.now(UTC)
                        summary["closed"] += 1
                        break
                    pos = await self._fill(
                        session, signal, asset, strategy, plan, rules, risk, t, o, live.get(key)
                    )
                    if pos is None:
                        summary["closed"] += 1
                        break
                    if notify:
                        alerts.append(
                            (
                                "exit",
                                f"<b>{esc(asset.symbol)}</b> entered at {_px(pos.entry_price)} "
                                f"(stop {_px(pos.stop)}).",
                            )
                        )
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
                            f"{new} filled at {_px(fill.price)}",
                        )
                        signal.state = new
                        if notify and reason is None:
                            alerts.append(
                                (
                                    "exit",
                                    f"<b>{esc(asset.symbol)}</b> {new} hit at {_px(fill.price)} "
                                    f"({(fill.price / pos.entry_price - 1) * 100:+.2f}%)."
                                    + (
                                        " Stop moved to entry."
                                        if new == "TP1" and plan.breakeven_after_tp1
                                        else ""
                                    ),
                                )
                            )
                if reason is not None:
                    await self._close(session, signal, pos, reason, t)
                    summary["closed"] += 1
                    if notify:
                        tr = to_trade(pos, reason)
                        alerts.append(
                            (
                                "exit",
                                f"<b>{esc(asset.symbol)}</b> closed ({esc(_reason_words(reason))}) at "
                                f"{_px(tr.exit_price)}: {tr.pnl_pct:+.2f}% ({tr.r_multiple:+.2f}R).",
                            )
                        )
                    pos = None
                    break
            if pos is not None:
                signal.position = pos.to_state() | {"last_bar": candles[-1].open_time}

    async def _fill(
        self,
        session: AsyncSession,
        signal: Signal,
        asset: Asset,
        strategy: Strategy | None,
        plan: ExitPlan,
        rules: ExecutionRules,
        risk: Any,
        t: int,
        o: float,
        live: LiveStrategy | None,
    ) -> Position | None:
        snap = signal.indicator_snapshot or {}
        entry = o * (1 + rules.market_cost)
        levels = plan.levels(entry, atr=snap.get("atr"), structure_stop=snap.get("structure_stop"))
        if levels is None:
            self._event(
                session,
                signal,
                signal.state,
                "EXPIRED",
                t,
                o,
                "At the entry price the stop could not be placed sensibly; no entry",
            )
            signal.state, signal.closed_at = "EXPIRED", datetime.now(UTC)
            return None
        stop, targets = levels
        sized = self._sizing(risk, asset, entry, stop, targets, PortfolioState(), live_limits=False)
        if not sized or Decimal(sized["quantity"]) <= 0:
            self._event(
                session, signal, signal.state, "EXPIRED", t, o, "Position size rounds to zero; no entry"
            )
            signal.state, signal.closed_at = "EXPIRED", datetime.now(UTC)
            return None
        qty = float(sized["quantity"])
        pos = open_position(
            symbol=asset.symbol,
            signal_time=int(signal.setup_key.rsplit(":", 1)[1]),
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
        )
        signal.stop_loss = _f(stop)
        signal.tp1 = _f(targets[0]) if targets else None
        signal.tp2 = _f(targets[1]) if len(targets) > 1 else None
        signal.tp3 = _f(targets[2]) if len(targets) > 2 else None
        self._event(
            session,
            signal,
            signal.state,
            "TRIGGERED",
            t,
            entry,
            f"Paper entry at the open {_px(o)} plus costs = {_px(entry)}",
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
                    "entry_time": ms_to_datetime(t),
                    "entry_price": _f(entry),
                    "quantity": Decimal(sized["quantity"]),
                    "stop_loss": _f(stop),
                    "take_profit": _f(targets[0]) if targets else None,
                    "fees": _f(pos.entry_fee, 8) or Decimal(0),
                    "setup": (strategy.spec.name if strategy else signal.setup_key.split(":")[0])[:80],
                    "notes": "Opened automatically by the signal engine (paper trade).",
                    "tags": ["auto-paper"],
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
            f"Closed: {_reason_words(reason)} at {_px(tr.exit_price)} ({tr.r_multiple:+.2f}R)",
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
        lines = [
            f"<b>BUY signal: {esc(symbol)}</b>",
            f"{esc(strategy.spec.name)} v{esc(strategy.spec.version)}",
            f"Entry: market at the next open (about {_px(float(signal.current_price))})",
        ]
        if signal.stop_loss:
            stop = float(signal.stop_loss)
            lines.append(f"Stop: {_px(stop)} ({(stop / float(signal.current_price) - 1) * 100:+.2f}%)")
        for n, tp in enumerate((signal.tp1, signal.tp2, signal.tp3), 1):
            if tp is not None and n <= len(plan.take_profits):
                frac = plan.take_profits[n - 1].fraction * 100
                lines.append(
                    f"TP{n}: {_px(float(tp))} ({(float(tp) / float(signal.current_price) - 1) * 100:+.2f}%,"
                    f" sell {frac:g}%)"
                )
        s = signal.sizing or {}
        if s.get("quantity"):
            note = " (nominal 1,000 USDT capital)" if s.get("nominal_capital") else ""
            lines.append(
                f"Size at your risk: {s['quantity']} (~{s['notional']} USDT, "
                f"risk {s['risk_amount']} USDT){note}"
            )
            if s.get("status") == "blocked":
                lines.append("Your limits would block this trade: " + esc("; ".join(s.get("reasons", []))))
        lines.append(f"Hold at most {plan.max_hold_hours:g} h")
        lines.append("Why: " + esc(signal.explanation)[:600])
        if live.paper_trading:
            lines.append("A paper trade opens at the next candle.")
        return "\n".join(lines)

    async def alert(self, text: str, kind: str = "signal") -> bool:
        async with self.sessions() as session:
            cfg = await session.get(AlertSettings, 1)
        if not cfg or not cfg.enabled or not cfg.telegram_token_encrypted or not cfg.telegram_chat_id:
            return False
        if (kind == "signal" and not cfg.notify_signals) or (kind == "exit" and not cfg.notify_exits):
            return False
        try:
            token = KeyBox(self.settings.ai_key_encryption_secret).decrypt(
                "telegram", cfg.telegram_token_encrypted
            )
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
                text = (
                    f"<b>AI on {esc(symbol)}</b> ({esc(pred.model)}): {esc(pred.action)} "
                    f"{pred.confidence}/100. {esc(pred.summary or '')}"[:900]
                )
            await self.alert(text)
        except Exception as exc:
            log.warning("signals.ai_failed", extra=ctx(symbol=symbol, error=str(exc)))
            await self.alert(f"AI second opinion on {esc(symbol)} failed: {esc(str(exc))[:200]}")
        finally:
            await client.aclose()


def _reason_words(reason: str) -> str:
    return {
        "stop": "stop loss",
        "breakeven": "stop at entry after TP1",
        "trail": "trailing stop",
        "time": "time limit",
        "tp1": "TP1",
        "tp2": "TP2",
        "tp3": "TP3",
    }.get(reason, reason)
