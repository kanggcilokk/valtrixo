"""How setups did in history after costs, and a walk-forward test of the engine as a whole. Pure functions.

Every setup of every source strategy is simulated as its own trade on hourly history, for the months the coin
belonged to the most liquid pairs (delisted coins included), with the engine's exit plan, fees, slippage,
spread and, for futures, funding. From these trades:

- a **record** per strategy over the last two years. ``losing``: the average trade lost, so its setups give no
  signals. ``trial``: the average is above zero but could be luck. ``proven``: the lower 95% bound is above
  zero. The unit for that bound is the week, because coins move together.
- a **walk-forward test**: month by month, the engine knows only the trades closed before the month, decides
  with the live rules, and trades one account with position and daily-loss limits. The same account is run
  without the engine (every setup taken) and compared with holding BTC and the basket.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from valtrixo.backtest.positions import (
    ExecutionRules,
    apply_funding,
    entry_price,
    open_position,
    step,
    to_trade,
)
from valtrixo.backtest.positions import close as close_position
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import rules as dr
from valtrixo.forecast.features import Funding
from valtrixo.forecast.history import Span, in_spans, month_starts
from valtrixo.signals.bars import Bars, aggregate
from valtrixo.signals.strategies import any_strategy

M15 = Timeframe.M15.milliseconds
HOLD_BARS = 1000  # more 15m candles than any short-term trade lasts
LOOKBACK_DAYS = 730
MIN_TRADES, MIN_WEEKS = 30, 12
Z95 = 1.645  # one-sided
TEST_DAYS = 540
DAILY_LOSS_PCT = 3.0


def quarter_hours(h1: Bars) -> Bars:
    """Hourly candles as four 15m candles. The first carries the hour's whole range, so an hour that touches
    both the stop and a target counts as a stop."""
    n = len(h1)
    t = (h1.open_time[:, None] + np.arange(4, dtype=np.int64) * M15).ravel()

    def spread(first: np.ndarray) -> np.ndarray:
        out = np.repeat(h1.close, 4).reshape(n, 4)
        out[:, 0] = first
        return out.ravel()

    return Bars(
        Timeframe.M15,
        t,
        spread(h1.open),
        spread(h1.high),
        spread(h1.low),
        np.repeat(h1.close, 4),
        np.repeat(h1.volume / 4, 4),
    )


def frames_from(h1: Bars, d1: Bars) -> dict[Timeframe, Bars]:
    return {
        Timeframe.M15: quarter_hours(h1),
        Timeframe.H1: h1,
        Timeframe.H4: aggregate(h1, Timeframe.H4),
        Timeframe.D1: d1,
    }


@dataclass(frozen=True, slots=True)
class SetupTrade:
    key: str
    side: int
    symbol: str
    signal_ms: int  # close of the candle the setup was decided on
    entry_ms: int
    exit_ms: int
    r: float
    stop_distance: float
    facts: dr.SetupFacts  # everything the score needs except the record at the time


NEEDED = (
    "atr",
    "close",
    "ema20",
    "vol_ratio",
    "d1_close",
    "d1_ema50",
    "h4_ema20",
    "h4_ema50",
    "h1_close",
    "h1_ema50",
    "btc_h4_close",
    "btc_h4_ema50",
    "btc_d1_close",
    "btc_d1_sma200",
)


@dataclass(frozen=True, slots=True)
class Outcome:
    """How one simulated trade went. ``result`` is a share of the position's value, after every cost."""

    entry_ms: int
    exit_ms: int
    r: float
    result: float
    stop_distance: float
    reward_risk: float | None
    closed: bool = True  # False: the history ended first
    marks: tuple[tuple[int, float], ...] = ()  # (end of a UTC day, result so far)


def simulate(
    b: Bars,
    i: int,
    key: str,
    side: int,
    atr: float,
    structure: float,
    costs: ExecutionRules,
    funding: Funding | None,
    *,
    daily_marks: bool = False,
) -> Outcome | None:
    """The setup decided on candle ``i`` as a trade; None without an entry. With ``daily_marks`` the result at
    the end of every day is kept, and a trade still open when the history ends is valued at its last price
    instead of left out."""
    plan = dr.plan_for(key)
    signal_price = float(b.close[i])
    levels = plan.levels(entry_price(signal_price, costs, side), atr=atr, structure_stop=structure, side=side)
    if levels is None or not atr > 0:
        return None
    zone = dr.entry_zone(signal_price, atr, side)
    for j in range(i + 1, min(i + 1 + dr.ENTRY_BARS, len(b))):
        if int(b.open_time[j]) != int(b.open_time[i]) + (j - i) * M15:
            return None  # a gap in the data
        o = float(b.open[j])
        what = dr.entry_step(zone, levels[0], side, o, float(b.high[j]), float(b.low[j]))
        if what == "invalid":
            return None
        if what == "fill":
            break
    else:
        return None
    return hold_trade(
        b, j, o, int(b.open_time[i]), key, side, atr, structure, costs, funding, daily_marks=daily_marks
    )


def hold_trade(
    b: Bars,
    j: int,
    o: float,
    signal_time: int,
    key: str,
    side: int,
    atr: float,
    structure: float,
    costs: ExecutionRules,
    funding: Funding | None,
    *,
    daily_marks: bool = False,
) -> Outcome | None:
    """From an entry at price ``o`` on candle ``j`` to the exit."""
    plan = dr.plan_for(key)
    entry = entry_price(o, costs, side)
    levels = plan.levels(entry, atr=atr, structure_stop=structure, side=side)
    if levels is None:
        return None
    stop, targets = levels
    t0 = int(b.open_time[j])
    risk = abs(entry - stop)
    # as live sizing does it: 1R is what a stop loses, costs included
    loss = risk + (costs.fee + costs.market_cost) * (entry + stop)
    p = open_position(
        symbol="",
        signal_time=signal_time,
        time=t0,
        ref_open=o,
        entry=entry,
        stop=stop,
        targets=targets,
        quantity=1 / loss,
        risk_amount=1.0,
        plan=plan,
        rules=costs,
        reasons=[],
        side=side,
        atr=atr,
    )
    value = entry / loss
    marks: list[tuple[int, float]] = []

    def outcome(end: int, reason: str, closed: bool) -> Outcome:
        r = to_trade(p, reason).r_multiple
        rr = dr.reward_risk(plan, entry, stop, costs.fee + costs.market_cost)
        return Outcome(t0, end, r, r / value, risk / entry, rr, closed, tuple(marks))

    f = int(np.searchsorted(funding.time, t0, side="right")) if funding is not None else 0
    for k in range(j, len(b)):
        t = int(b.open_time[k])
        if funding is not None:
            while f < len(funding.time) and int(funding.time[f]) <= t:
                apply_funding(p, float(funding.rate[f]), float(b.open[k]))
                f += 1
        c = float(b.close[k])
        _fills, reason = step(p, t, float(b.open[k]), float(b.high[k]), float(b.low[k]), c, plan, costs)
        if reason is not None:
            return outcome(t + M15, reason, True)
        if daily_marks and (t + M15) % DAY_MS == 0:
            done = sum(side * (x.price - entry) * x.quantity - x.fee for x in p.fills)
            running = side * (c - entry) * p.quantity
            marks.append((t + M15, (done + running - p.entry_fee - p.funding) / value))
    if not daily_marks:
        return None
    last = len(b) - 1
    close_position(
        p, int(b.open_time[last]), float(b.close[last]), p.quantity, "end", market=True, rules=costs
    )
    return outcome(int(b.open_time[last]) + M15, "end", False)


ORDER_SLIP = 0.001  # what a waiting order pays above its price when it is hit, on top of the usual costs


def order_limit(level: float, atr: float) -> float:
    """The highest price a buy order at ``level`` may pay: as far as a signal may be chased."""
    return dr.entry_zone(level, atr, 1).high


def fill_order(b: Bars, first_ms: int, until_ms: int, level: float, atr: float) -> tuple[Bars, float] | None:
    """A buy order that waits just above the market at ``level``, over the 15m candles in [first, until).
    Returns the price it was filled at and the candles from there on; None when it was not hit.

    The high of the candle that fills it came after the entry. Its low may be from before, so of that side
    only the close counts."""
    limit = order_limit(level, atr)
    first, last = (int(np.searchsorted(b.open_time, ms)) for ms in (first_ms, until_ms))
    hit = np.flatnonzero(b.high[first:last] > level)
    if not len(hit):
        return None
    for j in range(first + int(hit[0]), last):
        price = max(level, float(b.open[j]))
        if price > limit:  # it jumped past the order, which waits at its limit until the price is back
            if b.low[j] > limit:
                continue
            price = limit
        price = min(price * (1 + ORDER_SLIP), limit)
        part = slice(j, j + HOLD_BARS)
        o, high, low = b.open[part].copy(), b.high[part].copy(), b.low[part].copy()
        o[0], high[0], low[0] = price, max(float(high[0]), price), min(price, float(b.close[j]))
        return Bars(b.timeframe, b.open_time[part], o, high, low, b.close[part], b.volume[part]), price
    return None


def setup_trades(
    symbol: str,
    market: str,
    h1: Bars,
    d1: Bars,
    btc: Mapping[Timeframe, Bars] | None,
    spans: list[Span],
    costs: ExecutionRules,
    funding: Funding | None = None,
    keep: dict[str, tuple[np.ndarray, np.ndarray | None]] | None = None,
    detectors: Sequence[str] = (),
) -> list[SetupTrade]:
    """Every setup of the market's strategies on one coin, as independent trades. ``keep`` is filled with the
    ATR and the structure stop on every candle per strategy, for trades at other moments. ``detectors`` are
    looked at as well, and change nothing of the strategies: they do not count as confluence."""
    frames = frames_from(h1, d1)
    b = frames[Timeframe.M15]
    if len(b) < 200 or len(d1) < 60:
        return []
    closes = b.open_time + M15
    counted = in_spans(closes, spans)
    traded = np.concatenate([[0.0], np.cumsum(b.volume * b.close)])
    # one strategy at a time, keeping only what its setups need: all features of three years are ~300 MB
    entries: dict[int, dict[str, np.ndarray]] = {1: {}, -1: {}}
    found: list[tuple[str, int, int, dict[str, float]]] = []
    for k in (*dr.sources(market), *detectors):
        s = any_strategy(k).evaluate(frames, btc)
        if k not in detectors:
            entries[s.side][k] = s.entry
        if keep is not None:
            keep[k] = (s.features["atr"], s.features.get("structure_stop"))
        at = np.flatnonzero(s.entry & counted)
        columns = {n: s.features[n][at].tolist() for n in (*NEEDED, "structure_stop") if n in s.features}
        found += [(k, s.side, i, {n: c[j] for n, c in columns.items()}) for j, i in enumerate(at.tolist())]
    out: list[SetupTrade] = []
    for side in (1, -1):
        same = entries[side]
        for k, i, feats in ((k, i, f) for k, s_, i, f in found if s_ == side):
            atr, structure = feats.get("atr", math.nan), feats.get("structure_stop", math.nan)
            got = simulate(b, i, k, side, atr, structure, costs, funding)
            if got is None:
                continue
            out.append(
                SetupTrade(
                    k,
                    side,
                    symbol,
                    int(closes[i]),
                    got.entry_ms,
                    got.exit_ms,
                    got.r,
                    got.stop_distance,
                    dr.facts_from(
                        feats,
                        side=side,
                        tier="unmeasured",
                        mean_r=None,
                        confluence=dr.recent_count(same, k, i),
                        reward_risk=got.reward_risk,
                        quote_volume_24h=float(traded[i + 1] - traded[max(0, i - 95)]),
                    ),
                )
            )
    return out


# --------------------------------------------------------------------------------------------- records
def one_at_a_time(trades: Iterable[SetupTrade]) -> list[SetupTrade]:
    """Per strategy and coin, setups that came while its previous trade was still open are left out."""
    free: dict[tuple[str, str], int] = {}
    out = []
    for t in sorted(trades, key=lambda t: (t.signal_ms, t.symbol, t.key)):
        if t.signal_ms >= free.get((t.key, t.symbol), 0):
            out.append(t)
            free[(t.key, t.symbol)] = t.exit_ms
    return out


@dataclass(frozen=True, slots=True)
class Stats:
    trades: int
    weeks: int
    mean_r: float | None = None
    low_r: float | None = None
    win_rate: float | None = None
    profit_factor: float | None = None

    @property
    def tier(self) -> dr.Tier:
        if self.trades < MIN_TRADES or self.weeks < MIN_WEEKS or self.mean_r is None or self.low_r is None:
            return "unmeasured"
        if self.low_r > 0:
            return "proven"
        return "trial" if self.mean_r > 0 else "losing"

    def to_dict(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "weeks": self.weeks,
            "mean_r": self.mean_r,
            "low_r": self.low_r,
            "win_rate": self.win_rate,
            "profit_factor": self.profit_factor,
        }


def measure(results: Sequence[tuple[int, float]]) -> Stats:
    """Statistics of (time, R) results. The error of the mean treats each week as one observation."""
    if not results:
        return Stats(0, 0)
    t = np.array([x[0] for x in results], dtype=np.int64)
    r = np.array([x[1] for x in results], dtype=np.float64)
    _, week = np.unique(t // (7 * DAY_MS), return_inverse=True)
    mean = float(r.mean())
    off = np.bincount(week, r - mean)
    error = math.sqrt(float((off**2).sum())) / len(r)
    lost = float(-r[r < 0].sum())
    return Stats(
        len(r),
        len(off),
        mean,
        mean - Z95 * error,
        float((r > 0).mean()),
        float(r[r > 0].sum() / lost) if lost > 0 else None,
    )


Tiers = dict[str, tuple[dr.Tier, float | None]]


def records_at(trades: Sequence[SetupTrade], now_ms: int, keys: Iterable[str]) -> dict[str, Stats]:
    """What was known at ``now_ms``: trades already closed, decided within the last two years."""
    since = now_ms - LOOKBACK_DAYS * DAY_MS
    known: dict[str, list[tuple[int, float]]] = {k: [] for k in keys}
    for t in trades:
        if t.exit_ms <= now_ms and t.signal_ms >= since:
            known[t.key].append((t.signal_ms, t.r))
    return {k: measure(v) for k, v in known.items()}


# ---------------------------------------------------------------------------------------- walk-forward
@dataclass(slots=True)
class Account:
    """One account that risks a fixed share per trade; results count when a trade closes. The value of all
    open positions together stays within ``max_value`` times the account, so a large risk setting with a tight
    stop does not trade money the account does not have."""

    risk_pct: float
    max_open: int
    max_value: float = math.inf
    equity: float = 1.0
    open: dict[str, tuple[int, float, float, float]] = field(default_factory=dict)  # exit, R, stake, value
    curve: list[tuple[int, float]] = field(default_factory=list)
    taken: list[SetupTrade] = field(default_factory=list)

    def settle(self, now_ms: int) -> None:
        for symbol, (end, r, stake, _value) in sorted(self.open.items(), key=lambda kv: kv[1][0]):
            if end <= now_ms:
                self.equity += stake * r
                self.curve.append((end, self.equity))
                del self.open[symbol]

    def lost_today(self, now_ms: int) -> bool:
        day = now_ms // DAY_MS * DAY_MS
        before = next((e for t, e in reversed(self.curve) if t < day), 1.0)
        return self.equity <= before * (1 - DAILY_LOSS_PCT / 100)

    def take(self, t: SetupTrade) -> bool:
        if t.symbol in self.open or len(self.open) >= self.max_open or self.lost_today(t.signal_ms):
            return False
        room = self.max_value * self.equity - sum(value for _e, _r, _s, value in self.open.values())
        stake = min(self.equity * self.risk_pct / 100, room * t.stop_distance)
        if stake <= 0:
            return False
        self.open[t.symbol] = (t.exit_ms, t.r, stake, stake / t.stop_distance)
        self.taken.append(t)
        return True

    def summary(self) -> dict[str, Any]:
        self.settle(2**62)
        values = np.array([1.0, *(e for _t, e in self.curve)])
        fall = float((1 - values / np.maximum.accumulate(values)).max())
        return measure([(t.signal_ms, t.r) for t in self.taken]).to_dict() | {
            "return_pct": (self.equity - 1) * 100,
            "max_drawdown_pct": fall * 100,
        }


def score_trade(t: SetupTrade, tier: dr.Tier, mean_r: float | None) -> tuple[dr.SetupFacts, float]:
    x = replace(t.facts, tier=tier, mean_r=mean_r)
    return x, dr.score(x).total


def walk_forward(
    trades: Sequence[SetupTrade],
    start: int,
    end: int,
    *,
    keys: Sequence[str],
    min_score: float,
    min_reward_risk: float,
    risk_pct: float,
    max_open: int,
    max_value: float = math.inf,
) -> dict[str, Any]:
    """Run the engine and, next to it, an account that takes every setup, from ``start`` to ``end``."""
    ordered = sorted(trades, key=lambda t: (t.signal_ms, t.symbol, t.key))
    alone = one_at_a_time(ordered)
    engine, everything = Account(risk_pct, max_open, max_value), Account(risk_pct, max_open, max_value)
    tiers: Tiers = {}
    months = [m for m in month_starts(start, end)]
    current = -1
    by_tier: dict[str, list[tuple[int, float]]] = {}
    i = 0
    while i < len(ordered):
        now = ordered[i].signal_ms
        j = i
        while j < len(ordered) and ordered[j].signal_ms == now:
            j += 1
        group, i = ordered[i:j], j
        if not start <= now < end:
            continue
        month = int(np.searchsorted(months, now, side="right")) - 1
        if month != current:
            current = month
            tiers = {
                k: (s.tier, s.mean_r) for k, s in records_at(alone, max(months[month], start), keys).items()
            }
        engine.settle(now)
        everything.settle(now)
        ranked: list[tuple[float, SetupTrade]] = []
        for t in group:
            tier, mean_r = tiers.get(t.key, ("unmeasured", None))
            by_tier.setdefault(tier, []).append((t.signal_ms, t.r))
            x, total = score_trade(t, tier, mean_r)
            if not dr.check_signal(
                x, total=total, min_score=min_score, min_reward_risk=min_reward_risk
            ).blocked:
                ranked.append((total, t))
        for _total, t in sorted(ranked, key=lambda x: (-x[0], x[1].symbol)):
            engine.take(t)
        for t in sorted(group, key=lambda t: -t.facts.quote_volume_24h):
            everything.take(t)
    strategies: dict[str, list[tuple[int, float]]] = {}
    for t in engine.taken:
        strategies.setdefault(t.key, []).append((t.signal_ms, t.r))
    return {
        "from": start,
        "to": end,
        "engine": engine.summary(),
        "every_setup": everything.summary(),
        "by_strategy": {k: measure(v).to_dict() for k, v in strategies.items()},
        "by_record": {k: measure(v).to_dict() for k, v in by_tier.items()},
        "curve": _thin(engine.curve),
    }


def _thin(curve: Sequence[tuple[int, float]], points: int = 200) -> list[list[float]]:
    if not curve:
        return []
    at = np.unique(np.linspace(0, len(curve) - 1, min(points, len(curve))).astype(int))
    return [[float(curve[i][0]), round((curve[i][1] - 1) * 100, 3)] for i in at.tolist()]


def hold(closes: np.ndarray) -> dict[str, float]:
    """Return and worst fall of simply holding, from daily closes."""
    if len(closes) < 2:
        return {}
    v = closes / closes[0]
    return {
        "return_pct": float((v[-1] - 1) * 100),
        "max_drawdown_pct": float((1 - v / np.maximum.accumulate(v)).max() * 100),
    }


def basket(
    daily: Mapping[str, Bars], spans: Mapping[str, list[Span]], start: int, end: int
) -> dict[str, float]:
    """An equal-weight basket of the month's coins, rebalanced monthly, delisted coins included."""
    value, path = 1.0, [1.0]
    months = [max(m, start) for m in month_starts(start, end)]
    for i, m in enumerate(months):
        until = months[i + 1] if i + 1 < len(months) else end
        days = np.arange(m, until, DAY_MS)
        rows = []
        for symbol, spans_ in spans.items():
            b = daily.get(symbol)
            if b is None or not in_spans(np.array([m]), spans_)[0]:
                continue
            at = np.searchsorted(b.close_time, days - 1, side="right") - 1
            last = np.searchsorted(b.close_time, days + DAY_MS - 1, side="right") - 1
            if at[0] < 0:
                continue
            rows.append(b.close[last] / b.close[at[0]])
        if rows:
            growth = np.mean(rows, axis=0)
            path += (value * growth).tolist()
            value *= float(growth[-1])
    return hold(np.array(path))


def costs_for(
    market: str, fee_pct: float, maker_fee_pct: float | None, slippage_bps: float
) -> ExecutionRules:
    return ExecutionRules.from_settings(
        fee_pct, slippage_bps, 2.0, maker_fee_pct=maker_fee_pct if market == "futures" else None
    )


__all__ = [
    "Account",
    "SetupTrade",
    "Stats",
    "basket",
    "costs_for",
    "hold",
    "measure",
    "one_at_a_time",
    "records_at",
    "setup_trades",
    "simulate",
    "walk_forward",
]
