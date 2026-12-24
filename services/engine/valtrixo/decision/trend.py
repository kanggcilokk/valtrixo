"""LONG and SHORT on BTC and ETH futures, by the side of three moving averages. Pure functions.

The rule, decided once a day on the daily close (00:00 UTC, 07:00 WIB):

- LONG when the close is above its 20, 50 and 100-day averages, SHORT when it is below all three.
- Out when two of the three have changed sides, or at a stop 3 daily ATR from the entry. After a stop the same
  side is not taken again before the three have disagreed once.
- In between: wait.
- A trend is taken at its start. When the averages have agreed for more than five days without a trade, as
  they may have when PAPER starts, the rule waits for the next one: it was measured from the first day, and
  shorts that joined after more than ten days have earned nothing.

A close has to pass an average by 2% to change its side, so that a price that hangs around one does not make
a trade every day. Unlike the other modes it does not wait for a healthy market: a falling one is a side too.

It risks 1.5% of the account per trade instead of 1%, because there are two coins instead of ten.

Written down on 24 December 2026, before the test on the server's futures candles. Its background, what was
tried and what speaks against it: docs/TRADING_MODES.md, "BTC and ETH, long and short".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.timeframes import DAY_MS
from valtrixo.decision import modes as mo
from valtrixo.forecast.features import Funding
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars

COINS = ("BTCUSDT", "ETHUSDT")
BAND = 0.02
STOP_ATR = 3.0
# the first month in which both contracts have a 100-day average on Binance Futures
START = 1_583_020_800_000  # 2020-03-01
WARMUP_DAYS = 200  # before a decision: the averages, and time for every one of them to have found its side
JOIN_DAYS = 5  # so many closes after the averages agreed a trade may still start; a day may be missed
RANDOM_ACCOUNTS = 200
SHIFT_DAYS = 100  # a random account follows the rule at least this many days away from when it was right


def sides(close: np.ndarray, days: Sequence[int]) -> np.ndarray:
    """Per average (rows) and day the side the close is on: 1 above, -1 below, 0 not known yet. Within the
    band around an average the side stays what it was."""
    out = np.zeros((len(days), len(close)), dtype=np.int64)
    for row, n in enumerate(days):
        with np.errstate(invalid="ignore"):
            away = close / ind.sma(close, n) - 1
        side = 0
        for i, x in enumerate(away.tolist()):
            if x > BAND:
                side = 1
            elif x < -BAND:
                side = -1
            out[row, i] = side
    return out


def votes(close: np.ndarray, days: Sequence[int]) -> np.ndarray:
    """How many averages the close is above, minus how many it is below; 0 until every side is known."""
    each = sides(close, days)
    return np.where((each != 0).all(axis=0), each.sum(axis=0), 0)


def wanted(vote: int, held: int, rule: mo.TrendRule) -> int:
    """The side to hold after a close: all averages agree to get in, most of them to stay."""
    everyone = len(rule.days)
    if abs(vote) == everyone:
        side = 1 if vote > 0 else -1
    elif held and vote * held > 0 and not rule.strict:
        side = held
    else:
        side = 0
    return side if not rule.side or side == rule.side else 0


def agreed_days(vote: np.ndarray, rule: mo.TrendRule) -> np.ndarray:
    """Per close how many in a row, itself included, all averages have agreed on one side; 0: they do not."""
    out = np.zeros(len(vote), dtype=np.int64)
    before = 0
    for i, v in enumerate(vote.tolist()):
        side = wanted(v, 0, rule)
        out[i] = 0 if not side else out[i - 1] + 1 if side == before else 1
        before = side
    return out


def result(ref: float, price: float, side: int, costs: ExecutionRules) -> float:
    """Of a position entered at the market price ``ref`` and left at ``price``, as a share of its value."""
    entry = ref * (1 + side * costs.market_cost)
    out = price * (1 - side * costs.market_cost)
    return (side * (out - entry) - costs.fee * (entry + out)) / entry


def paid(funding: Funding | None, start: int, end: int, side: int) -> float:
    """What a position paid in funding between two moments, as a share of its value: longs pay a positive
    rate, shorts receive it."""
    if funding is None:
        return 0.0
    a, b = (int(np.searchsorted(funding.time, ms, side="right")) for ms in (start, end))
    return side * float(funding.rate[a:b].sum())


def stop_of(ref: float, atr: float, side: int) -> float:
    return ref - side * STOP_ATR * atr


def agreed_since(vote: np.ndarray, side: int, rule: mo.TrendRule) -> bool:
    """Whether all averages agreed on ``side`` at every one of these closes: after a stop there is no new
    trade on that side as long as they do."""
    return all(wanted(v, 0, rule) == side for v in vote.tolist())


def held_back(d1: Bars, rule: mo.TrendRule, side: int, stopped_ms: int) -> bool:
    """Whether the stop at ``stopped_ms`` still keeps a new trade on ``side`` away."""
    since = d1.open_time + DAY_MS >= stopped_ms
    return agreed_since(votes(d1.close, rule.days)[since], side, rule)


def trades(
    symbol: str,
    d1: Bars,
    rule: mo.TrendRule,
    costs: ExecutionRules,
    funding: Funding | None = None,
    *,
    start: int = START,
    vote: np.ndarray | None = None,
) -> list[mo.ModeTrade]:
    """The rule on one coin: decided on a daily close, done at the next daily open. A trade still open when
    the history ends is valued at the last price. ``vote`` replaces the coin's own, for random accounts."""
    n = len(d1)
    if n < max(rule.days) + 2:
        return []
    ends = d1.open_time + DAY_MS
    vote = votes(d1.close, rule.days) if vote is None else vote
    atr = ind.atr(d1.high, d1.low, d1.close, 14)
    out: list[mo.ModeTrade] = []
    stopped = 0  # the side of a stop, until the averages disagree
    agreed = agreed_days(vote, rule)
    i = max(int(np.searchsorted(ends, start)), rule.late_days)
    while i < n - 1:
        side = wanted(int(vote[i - rule.late_days]), 0, rule)
        if side != stopped:
            stopped = 0
        late = agreed[i - rule.late_days] > JOIN_DAYS
        gap = int(d1.open_time[i + 1]) != int(ends[i])
        if not side or stopped or late or gap or not np.isfinite(atr[i]):
            i += 1
            continue
        ref = float(d1.open[i + 1])
        stop = stop_of(ref, float(atr[i]), side)
        distance = abs(1 - stop / ref)
        if not mo.MIN_STOP < distance < mo.MAX_STOP:
            i += 1
            continue
        marks: list[tuple[int, float]] = []
        price, end, closed = float(d1.close[n - 1]), int(ends[n - 1]), False
        k = i + 1
        while k < n:
            o, worst = float(d1.open[k]), float(d1.low[k] if side > 0 else d1.high[k])
            if side * (o - stop) <= 0:
                price, end, closed = o, int(d1.open_time[k]), True
                stopped = side if agreed_since(vote[k - 1 : k], side, rule) else 0
                break
            if side * (worst - stop) <= 0:
                price, end, closed, stopped = stop, int(ends[k]), True, side
                break
            if wanted(int(vote[k - rule.late_days]), side, rule) != side and k + 1 < n:
                price, end, closed = float(d1.open[k + 1]), int(ends[k]), True
                break
            marks.append((int(ends[k]), result(ref, float(d1.close[k]), side, costs)))
            k += 1
        entered = int(d1.open_time[i + 1])
        out.append(
            mo.ModeTrade(
                symbol,
                side,
                int(ends[i]),
                entered,
                end,
                result(ref, price, side, costs) - paid(funding, entered, end, side),
                distance,
                float(d1.close[i] * d1.volume[i]),
                tuple(marks),
                closed,
            )
        )
        i = max(k, i + 1)
    return out


def random_totals(
    daily: Mapping[str, Bars],
    rule: mo.TrendRule,
    costs: ExecutionRules,
    funding: Mapping[str, Funding | None],
    end: int,
    risk: float,
) -> list[float]:
    """Results of accounts that follow the same rule at the wrong time: every coin's sides are moved by the
    same number of days, a different one for each account. They are as often long and short, change as often
    and have the same stops, so what is left is whether the averages knew when."""
    days = min((len(b) for b in daily.values()), default=0)
    if days <= 2 * SHIFT_DAYS + max(rule.days):
        return []
    rng = np.random.default_rng(1)
    known = max(rule.days)
    own = {s: votes(b.close, rule.days) for s, b in daily.items()}
    out = []
    for _ in range(RANDOM_ACCOUNTS):
        by = int(rng.integers(SHIFT_DAYS, days - known - SHIFT_DAYS))
        rows: list[mo.ModeTrade] = []
        for s, b in daily.items():
            moved = np.concatenate([own[s][:known], np.roll(own[s][known:], by)])
            rows += trades(s, b, rule, costs, funding.get(s), vote=moved)
        out.append(mo.run_account(rows, START, end, risk=risk).total)
    return sorted(out)


# --------------------------------------------------------------------------------------- the coin right now
@dataclass(frozen=True, slots=True)
class Now:
    """What the newest daily close says, and at which close that changes."""

    close: float
    vote: int
    days: int  # so many closes in a row all averages have agreed; 0: they do not
    averages: list[tuple[int, float, int]]  # days, value, side
    long_above: float | None  # a close above it makes all averages agree on LONG
    short_below: float | None
    out_long: float | None  # a close below it ends a LONG
    out_short: float | None


def now(d1: Bars, rule: mo.TrendRule) -> Now | None:
    """None when an average is not known yet. The prices are for a close with today's averages; those move a
    little every day."""
    if len(d1) < max(rule.days):
        return None
    each = sides(d1.close, rule.days)[:, -1].tolist()
    if 0 in each:
        return None
    days = int(agreed_days(votes(d1.close, rule.days), rule)[-1])
    means = [float(ind.sma(d1.close, n)[-1]) for n in rule.days]
    vote = sum(each)

    def ends(side: int) -> float | None:
        """The close at which too few averages are left on ``side``."""
        lines = sorted((m * (1 - side * BAND) for m, x in zip(means, each, strict=True) if x == side))
        if side < 0:
            lines.reverse()
        # from the nearest: how many have to change before no majority is left
        spare = len(lines) - (len(each) // 2 + 1)
        return lines[-1 - spare] if spare >= 0 else None

    up = [m * (1 + BAND) for m, x in zip(means, each, strict=True) if x < 0]
    down = [m * (1 - BAND) for m, x in zip(means, each, strict=True) if x > 0]
    return Now(
        close=float(d1.close[-1]),
        vote=vote,
        days=days,
        averages=[(n, m, x) for n, m, x in zip(rule.days, means, each, strict=True)],
        long_above=max(up) if up else None,
        short_below=min(down) if down else None,
        out_long=ends(1),
        out_short=ends(-1),
    )
