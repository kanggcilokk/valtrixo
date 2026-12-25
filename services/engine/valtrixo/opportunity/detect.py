"""Finding opportunities on closed candles with the strategies that exist. Pure functions, no database.

No rule is added, changed or loosened here. A setup is what ``signals.strategies`` says it is on one candle
close, looked at with the same candles and the same number of them as the live engine. Three kinds:

- every short-term strategy of the engine, the strategy lab and the PAPER modes, and the detectors that are
  only recorded (``plan``);
- the long-term Spot rule of the ``spot_weeks`` mode (``weeks``);
- the BTC and ETH futures rule of the ``futures_trend`` mode (``trend``).

A setup of which only the strategy's own BTC condition fails is found too, marked ``complete=False``. It is
always a rejected one: this is how the tracker sees what that filter costs or saves.

Left out: the long-term strategies of the strategy lab (they hold for up to a year), and the comparisons of
the weekly test that never run on PAPER.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np

from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import modes as mo
from valtrixo.decision import rules as dr
from valtrixo.decision import trend as tr
from valtrixo.decision.paper_service import DAILY_BARS, selected, trials
from valtrixo.paper.live import CANDLES
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import REQUIRED_TFS, STRATEGIES, SignalSet, any_strategy

VERSION = "2"  # of the tracker; a change in what is found or how it is followed gets a new one. 2: detectors
WEEKS, TREND = "weeks", "trend_btc_eth"  # names of the two rules that are not strategy classes
LATE_TREND_FACT, HELD_FACT = "agreed_days", "held_back"
Frames = dict[Timeframe, Bars]


@dataclass(frozen=True, slots=True)
class Found:
    """A setup on one candle close, before anything has judged it."""

    market: str
    symbol: str
    side: int
    strategy: str
    timeframe: str
    kind: str  # plan, weeks or trend
    signal_ms: int
    price: float
    atr: float
    structure: float | None
    complete: bool
    features: dict[str, float] = field(default_factory=dict)
    setup: dr.Setup | None = None  # as the decision engine sees it, for its own judgement


def tracked(market: str) -> tuple[str, ...]:
    """The short-term strategies that are looked at in a market, each once."""
    lab = [k for k, s in STRATEGIES.items() if s.spec.horizon == "short" and market in s.spec.markets]
    modes = [k for m in (*selected(), *trials()) if m.market == market for k in m.strategies]
    return tuple(dict.fromkeys([*lab, *modes, *dr.detectors(market)]))


def expected_open(tf: Timeframe, at_ms: int) -> int:
    """Open time of the newest candle that has closed at ``at_ms``."""
    return at_ms // tf.milliseconds * tf.milliseconds - tf.milliseconds


def window(b: Bars, at_ms: int, size: int) -> Bars:
    """The newest ``size`` candles that had closed at ``at_ms``."""
    n = int(np.searchsorted(b.open_time, at_ms - b.timeframe.milliseconds, side="right"))
    part = slice(max(0, n - size), n)
    return Bars(
        b.timeframe,
        b.open_time[part],
        b.open[part],
        b.high[part],
        b.low[part],
        b.close[part],
        b.volume[part],
    )


def frames_at(frames: Mapping[Timeframe, Bars], at_ms: int) -> Frames:
    """What the live engine reads at that close: the same timeframes and the same number of candles."""
    return {tf: window(frames[tf], at_ms, CANDLES[tf]) for tf in REQUIRED_TFS}


def missing_at(frames: Mapping[Timeframe, Bars], at_ms: int) -> list[Timeframe]:
    """Timeframes whose newest candle at that close is not there. Nothing is decided on them."""
    late = []
    for tf in REQUIRED_TFS:
        b = frames[tf]
        if not len(b) or int(b.open_time[-1]) != expected_open(tf, at_ms):
            late.append(tf)
    return late


def plan_setups(
    frames: Mapping[Timeframe, Bars],
    btc: Mapping[Timeframe, Bars] | None,
    market: str,
    symbol: str,
    at_ms: int,
) -> list[Found]:
    """Setups of the short-term strategies on the newest 15m candle of ``frames``, which closed at
    ``at_ms``."""
    # a strategy decides at the close of its own timeframe only
    keys = [k for k in tracked(market) if at_ms % any_strategy(k).spec.entry_timeframe.milliseconds == 0]
    engine = set(dr.sources(market))
    sets: dict[str, SignalSet] = {k: any_strategy(k).evaluate(frames, btc) for k in keys}
    asked: dict[str, SignalSet] = {}
    out: list[Found] = []
    for k, s in sets.items():
        i = len(s.entry) - 1
        if i < 0 or not all(bool(v[i]) for name, v in s.conditions.items() if not name.startswith("btc_")):
            continue
        features = {n: float(v[i]) for n, v in s.features.items()}
        atr, price = features.get("atr", math.nan), float(frames[Timeframe.M15].close[-1])
        if not atr > 0:
            continue
        complete = bool(s.entry[i])
        structure = features.get("structure_stop", math.nan)
        setup = None
        if k in engine and complete:
            for j in engine - sets.keys() - asked.keys():  # it also counts those that decide less often
                asked[j] = any_strategy(j).evaluate(frames, btc)
            same = {j: x.entry for j, x in (sets | asked).items() if j in engine and x.side == s.side}
            setup = dr.Setup(k, s.side, features, s.reasons(i), dr.recent_count(same, k, i))
        out.append(
            Found(
                market=market,
                symbol=symbol,
                side=s.side,
                strategy=k,
                timeframe=any_strategy(k).spec.entry_timeframe.value,
                kind="plan",
                signal_ms=at_ms,
                price=price,
                atr=atr,
                structure=structure if math.isfinite(structure) else None,
                complete=complete,
                features=features,
                setup=setup,
            )
        )
    return out


def weeks_setup(d1: Bars, symbol: str, at_ms: int) -> Found | None:
    """The long-term Spot rule after a daily close: the price is above where it was at every horizon."""
    b = window(d1, at_ms, DAILY_BARS)
    if at_ms % DAY_MS or len(b) <= mo.HORIZONS[-1] or int(b.open_time[-1]) != at_ms - DAY_MS:
        return None
    atr = float(ind.atr(b.high, b.low, b.close, 14)[-1])
    if mo.horizons_up(b.close)[-1] != 1.0 or not atr > 0:
        return None
    price = float(b.close[-1])
    return Found("spot", symbol, 1, WEEKS, "1d", "weeks", at_ms, price, atr, None, True)


def trend_setup(d1: Bars, symbol: str, rule: mo.TrendRule, at_ms: int) -> Found | None:
    """The BTC and ETH rule after a daily close: all averages agree on a side. Since how many closes they do
    is kept as a fact, because the rule itself does not join a trend after ``trend.JOIN_DAYS``."""
    b = window(d1, at_ms, DAILY_BARS)
    if at_ms % DAY_MS or not len(b) or int(b.open_time[-1]) != at_ms - DAY_MS:
        return None
    atr = float(ind.atr(b.high, b.low, b.close, 14)[-1])
    vote = tr.votes(b.close, rule.days)
    side = tr.wanted(int(vote[-1]), 0, rule)
    if not side or not atr > 0:
        return None
    agreed = float(tr.agreed_days(vote, rule)[-1])
    price = float(b.close[-1])
    facts = {LATE_TREND_FACT: agreed}
    return Found("futures", symbol, side, TREND, "1d", "trend", at_ms, price, atr, None, True, facts)
