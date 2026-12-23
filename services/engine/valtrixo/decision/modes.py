"""Two trading modes, tested before either may give a signal. Pure functions; nothing here runs live.

- **Days** (jangka pendek): the 4H and 1D trend breakouts with the engine's exits, closed after a week at
  most. Spot and futures.
- **Weeks** (jangka panjang): Spot only, decided once a day. Buy when the price is above where it was 10, 20,
  40 and 80 days ago, sell when no more than half of these still hold. A stop 3 daily ATR below the entry
  limits the damage of a crash in between.

Buying needs a healthy market in both: BTC's daily close above its 200-day average.

The rules and the conditions for passing were written down before the test on the server's data. They were
chosen on ten large coins, where every variation tried gave similar results; the variant with fewer trades was
taken because a person has to place them. Changing a rule means a new ``MODES_VERSION``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from valtrixo.backtest.positions import ExecutionRules
from valtrixo.core.timeframes import DAY_MS, Timeframe
from valtrixo.decision import records as rec
from valtrixo.forecast.features import Funding
from valtrixo.forecast.history import Span, in_spans, month_starts
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import STRATEGIES

MODES_VERSION = "2.0-uji"
WEEKS_START = 1_546_300_800_000  # 2019-01-01, the first year with enough liquid coins on Binance

# --- the weeks mode
HORIZONS = (10, 20, 40, 80)  # days
LEAVE_AT = 0.5  # sell when this share of the horizons, or less, is still up
WEEKS_STOP_ATR = 3.0
MARKET_DAYS = 200
MIN_STOP, MAX_STOP = 0.003, 0.5

# --- the account every mode is tested with, the same for everyone and apart from the owner's settings
RISK = 0.01
MAX_POSITIONS = 10
MAX_PER_COIN = 0.20
MAX_VALUE = 1.0  # never more than the account's own money

# --- what a mode has to show
MIN_TRADES, MIN_MONTHS = 60, 12
MIN_PAST = 30  # finished trades before their results may be used to say what is likely
WIN_TOLERANCE = 0.10
RANGE_SHARE = (0.35, 0.65)  # of winners inside a range that should hold half of them
BEST = 5
Z_STRICT = 2.24  # one-sided 95% for four modes tested at once (Bonferroni)


@dataclass(frozen=True, slots=True)
class Mode:
    key: str
    market: str
    side: int
    term: str  # "days" or "weeks"
    strategies: tuple[str, ...] = ()  # of a days mode
    market_filter: bool = True
    late_days: int = 0  # enter this many days after the signal, to see what being late costs
    of: str | None = None  # a comparison for this mode, not a candidate


LONG_TREND, SHORT_TREND = ("trend_4h", "trend_1d"), ("trend_4h_short", "trend_1d_short")
MODES: tuple[Mode, ...] = (
    Mode("spot_days", "spot", 1, "days", LONG_TREND),
    Mode("spot_days_any", "spot", 1, "days", LONG_TREND, market_filter=False, of="spot_days"),
    Mode("spot_weeks", "spot", 1, "weeks"),
    Mode("spot_weeks_any", "spot", 1, "weeks", market_filter=False, of="spot_weeks"),
    Mode("spot_weeks_late", "spot", 1, "weeks", late_days=1, of="spot_weeks"),
    Mode("futures_days_long", "futures", 1, "days", LONG_TREND),
    Mode(
        "futures_days_long_any", "futures", 1, "days", LONG_TREND, market_filter=False, of="futures_days_long"
    ),
    # on the ten coins, shorting only in a weak market did worse than shorting always
    Mode("futures_days_short", "futures", -1, "days", SHORT_TREND, market_filter=False),
    Mode("futures_days_short_weak", "futures", -1, "days", SHORT_TREND, of="futures_days_short"),
)


@dataclass(frozen=True, slots=True)
class ModeTrade:
    symbol: str
    side: int
    signal_ms: int
    entry_ms: int
    exit_ms: int
    result: float  # share of the position's value, after fees, slippage, spread and funding
    stop_distance: float
    volume: float  # USDT traded in the 24 hours before the signal
    marks: tuple[tuple[int, float], ...]
    closed: bool = True

    @property
    def days(self) -> float:
        return (self.exit_ms - self.entry_ms) / DAY_MS


# ------------------------------------------------------------------------------------------ the market
@dataclass(frozen=True, slots=True)
class Market:
    """BTC's daily close against its 200-day average, by the time the day ended."""

    ends: np.ndarray
    strong: np.ndarray

    @classmethod
    def of(cls, btc_d1: Bars) -> Market:
        return cls(btc_d1.open_time + DAY_MS, btc_d1.close > ind.sma(btc_d1.close, MARKET_DAYS))

    def at(self, ms: np.ndarray, side: int) -> np.ndarray:
        """Whether the newest finished day at each moment supported ``side``. False when unknown."""
        i = np.searchsorted(self.ends, ms, side="right") - 1
        fresh = (i >= MARKET_DAYS - 1) & (ms - self.ends[np.maximum(i, 0)] < 2 * DAY_MS)
        return np.asarray(fresh & (self.strong[np.maximum(i, 0)] == (side > 0)), dtype=bool)


# -------------------------------------------------------------------------------------- weeks: one coin
def horizons_up(close: np.ndarray) -> np.ndarray:
    """Share of the horizons over which the price rose. NaN until the longest is known."""
    n = len(close)
    out = np.zeros(n)
    for h in HORIZONS:
        up = np.full(n, np.nan)
        up[h:] = close[h:] > close[:-h]
        out += up / len(HORIZONS)
    return out


def weeks_trades(
    symbol: str,
    d1: Bars,
    market: Market,
    spans: list[Span],
    costs: ExecutionRules,
    *,
    market_filter: bool = True,
    late_days: int = 0,
) -> list[ModeTrade]:
    """The weeks mode on one coin, one trade at a time: decided on a daily close, done at the next daily open.
    A trade still open when the history ends (also of a delisted coin) is valued at the last price."""
    n = len(d1)
    if n < HORIZONS[-1] + 2:
        return []
    ends = d1.open_time + DAY_MS
    up = horizons_up(d1.close)
    atr = ind.atr(d1.high, d1.low, d1.close, 14)
    strong = market.at(ends, 1) if market_filter else np.ones(n, dtype=bool)
    may_buy = (up == 1.0) & strong & in_spans(ends, spans) & np.isfinite(atr)
    leave = (up <= LEAVE_AT) | ~strong
    out: list[ModeTrade] = []
    i = HORIZONS[-1]
    while i < n - 1:
        j = i + 1 + late_days
        late = late_days > 0 and bool(leave[i + 1 : j].any())  # over before it could be bought
        if not may_buy[i] or j >= n or late or d1.open_time[j] != ends[i] + late_days * DAY_MS:
            i += 1
            continue
        ref = float(d1.open[j])
        stop = ref - WEEKS_STOP_ATR * float(atr[i])
        distance = 1 - stop / ref
        if not MIN_STOP < distance < MAX_STOP:
            i += 1
            continue
        entry = ref * (1 + costs.market_cost)

        def value(price: float, entry: float = entry) -> float:
            return (price * (1 - costs.market_cost) * (1 - costs.fee) - entry * (1 + costs.fee)) / entry

        marks: list[tuple[int, float]] = []
        price, end, closed = float(d1.close[n - 1]), int(ends[n - 1]), False
        k = j
        while k < n:
            if d1.open[k] <= stop:
                price, end, closed = float(d1.open[k]), int(d1.open_time[k]), True
                break
            if d1.low[k] <= stop:
                price, end, closed = stop, int(ends[k]), True
                break
            if leave[k] and k + 1 < n:
                price, end, closed = float(d1.open[k + 1]), int(ends[k]), True
                break
            marks.append((int(ends[k]), value(float(d1.close[k]))))
            k += 1
        volume = float(d1.close[i] * d1.volume[i])
        out.append(
            ModeTrade(
                symbol,
                1,
                int(ends[i]),
                int(d1.open_time[j]),
                end,
                value(price),
                distance,
                volume,
                tuple(marks),
                closed,
            )
        )
        i = max(k, i + 1)
    return out


# --------------------------------------------------------------------------------------- days: one coin
def days_trades(
    symbol: str,
    side: int,
    strategies: Sequence[str],
    h1: Bars,
    d1: Bars,
    btc: Mapping[Timeframe, Bars],
    market: Market,
    spans: list[Span],
    costs: ExecutionRules,
    funding: Funding | None = None,
) -> list[tuple[ModeTrade, bool]]:
    """Every setup of the strategies as a trade, with whether the market filter allowed it."""
    frames = rec.frames_from(h1, d1)
    b = frames[Timeframe.M15]
    if len(b) < 200 or len(d1) < 60:
        return []
    closes = b.open_time + rec.M15
    counted = in_spans(closes, spans)
    allowed = market.at(closes, side)
    traded = np.concatenate([[0.0], np.cumsum(b.volume * b.close)])
    out: list[tuple[ModeTrade, bool]] = []
    for key in strategies:
        s = STRATEGIES[key].evaluate(frames, btc)
        for i in np.flatnonzero(s.entry & counted).tolist():
            got = rec.simulate(
                b, i, key, side, float(s.features["atr"][i]), math.nan, costs, funding, daily_marks=True
            )
            if got is None:
                continue
            volume = float(traded[i + 1] - traded[max(0, i - 95)])
            trade = ModeTrade(
                symbol,
                side,
                int(closes[i]),
                got.entry_ms,
                got.exit_ms,
                got.result,
                got.stop_distance,
                volume,
                got.marks,
                got.closed,
            )
            out.append((trade, bool(allowed[i])))
    return out


def one_per_coin(trades: Iterable[ModeTrade]) -> list[ModeTrade]:
    """In time order, without setups that came while the coin's previous trade was still open."""
    free: dict[str, int] = {}
    out = []
    for t in sorted(trades, key=lambda t: (t.signal_ms, t.symbol, t.entry_ms)):
        if t.signal_ms >= free.get(t.symbol, 0):
            out.append(t)
            free[t.symbol] = t.exit_ms
    return out


# ------------------------------------------------------------------------------------------ the account
@dataclass(slots=True)
class _Open:
    trade: ModeTrade
    value: float
    next_mark: int = 0
    now: float = 0.0


@dataclass(frozen=True, slots=True)
class Run:
    """One account's life: its worth at the end of every day, starting at 1."""

    ends: np.ndarray
    worth: np.ndarray
    taken: int
    used: float  # average share of the money that was invested

    @property
    def total(self) -> float:
        return float(self.worth[-1] - 1) if len(self.worth) else 0.0

    @property
    def fall(self) -> float:
        path = np.concatenate([[1.0], self.worth])
        return float((1 - path / np.maximum.accumulate(path)).max())

    @property
    def yearly(self) -> float:
        return yearly(self.total, len(self.worth))

    def monthly_low(self, z: float) -> float | None:
        """Lower bound of the average result per 30 days."""
        path = np.concatenate([[1.0], self.worth])[::30]
        if len(path) < 7 or path.min() <= 0:
            return None
        r = np.diff(np.log(path))
        return float(np.expm1(r.mean() - z * r.std(ddof=1) / math.sqrt(len(r))))


def yearly(total: float, days: int) -> float:
    return float((1 + total) ** (365 / days) - 1) if days > 0 and total > -1 else -1.0


def run_account(trades: Sequence[ModeTrade], start: int, end: int, extra_cost: float = 0.0) -> Run:
    """Trade the signals of [start, end) in time order, valued every day. Of signals at the same moment the
    coin that trades most goes first. ``extra_cost`` is taken off every trade's result."""
    queue = sorted(
        (t for t in trades if start <= t.signal_ms < end), key=lambda t: (t.signal_ms, -t.volume, t.symbol)
    )
    worth = 1.0  # closed results
    held: dict[str, _Open] = {}
    ends, path, used = [], [], []
    q = taken = 0

    def settle(until: int) -> None:
        nonlocal worth
        for symbol, o in sorted(held.items(), key=lambda kv: kv[1].trade.exit_ms):
            if o.trade.exit_ms <= until:
                worth += o.value * (o.trade.result - extra_cost)
                del held[symbol]

    for day in range(start, end, DAY_MS):
        close = day + DAY_MS
        while q < len(queue) and queue[q].entry_ms < close:
            t = queue[q]
            q += 1
            settle(t.entry_ms)
            if t.symbol in held or len(held) >= MAX_POSITIONS:
                continue
            total = worth + sum(o.value * o.now for o in held.values())
            room = MAX_VALUE * total - sum(o.value for o in held.values())
            value = min(total * RISK / t.stop_distance, total * MAX_PER_COIN, room)
            if value <= 0.005 * total:
                continue
            held[t.symbol] = _Open(t, value)
            taken += 1
        settle(close)
        for o in held.values():
            marks = o.trade.marks
            while o.next_mark < len(marks) and marks[o.next_mark][0] <= close:
                o.now = marks[o.next_mark][1]
                o.next_mark += 1
        total = worth + sum(o.value * o.now for o in held.values())
        ends.append(close)
        path.append(total)
        used.append(sum(o.value for o in held.values()) / total if total > 0 else 0.0)
    return Run(np.array(ends), np.array(path), taken, float(np.mean(used)) if used else 0.0)


# ------------------------------------------------------------------------------------------- potential
@dataclass(frozen=True, slots=True)
class Potential:
    """What trades of this mode usually did. Results are in stop distances, so they fit any coin."""

    trades: int
    win: float
    up: tuple[float, float]  # the middle half of the winners
    down: tuple[float, float]  # the middle half of the losers, both negative
    up_days: tuple[float, float]
    down_days: tuple[float, float]
    average: float

    def to_dict(self, stop_distance: float) -> dict[str, Any]:
        """For a trade with this stop, in percent."""
        s = stop_distance * 100
        return {
            "trades": self.trades,
            "stop_pct": -s,
            "win": self.win,
            "up_pct": [x * s for x in self.up],
            "down_pct": [x * s for x in self.down],
            "up_days": list(self.up_days),
            "down_days": list(self.down_days),
            "average_pct": self.average * s,
        }


def _middle(x: np.ndarray) -> tuple[float, float]:
    low, high = np.quantile(x, (0.25, 0.75)).tolist()
    return float(low), float(high)


def potential(past: Sequence[ModeTrade]) -> Potential | None:
    """From finished trades. None when there are too few, or no winner or no loser among them."""
    if len(past) < MIN_PAST:
        return None
    r = np.array([t.result / t.stop_distance for t in past])
    d = np.array([t.days for t in past])
    won = r > 0
    if won.sum() < 5 or (~won).sum() < 5:
        return None
    return Potential(
        len(past),
        float(won.mean()),
        _middle(r[won]),
        _middle(r[~won]),
        _middle(d[won]),
        _middle(d[~won]),
        float(r.mean()),
    )


def check_potential(trades: Sequence[ModeTrade]) -> dict[str, Any] | None:
    """Month by month, say what is likely from trades that had finished before, and compare with what
    happened."""
    done = [t for t in trades if t.closed]
    if not done:
        return None
    months = month_starts(done[0].signal_ms, done[-1].signal_ms + 1)
    said: list[tuple[Potential, ModeTrade]] = []
    for i, month in enumerate(months):
        until = months[i + 1] if i + 1 < len(months) else math.inf
        p = potential([t for t in done if t.exit_ms <= month])
        if p is not None:
            said += [(p, t) for t in done if month <= t.signal_ms < until]
    if len(said) < MIN_PAST:
        return None

    def share(rows: list[tuple[float, tuple[float, float]]]) -> float | None:
        return float(np.mean([lo <= x <= hi for x, (lo, hi) in rows])) if rows else None

    won = [(p, t) for p, t in said if t.result > 0]
    lost = [(p, t) for p, t in said if t.result <= 0]
    return {
        "trades": len(said),
        "win_said": float(np.mean([p.win for p, _t in said])),
        "win_real": len(won) / len(said),
        "average_said_pct": float(np.mean([p.average * t.stop_distance for p, t in said])) * 100,
        "average_real_pct": float(np.mean([t.result for _p, t in said])) * 100,
        "up_inside": share([(t.result / t.stop_distance, p.up) for p, t in won]),
        "up_days_inside": share([(t.days, p.up_days) for p, t in won]),
        "down_inside": share([(t.result / t.stop_distance, p.down) for p, t in lost]),
    }


# --------------------------------------------------------------------------------------------- the verdict
@dataclass(frozen=True, slots=True)
class Check:
    code: str
    passed: bool


def judge(
    trades: Sequence[ModeTrade],
    run: Run,
    dear: Run,
    halves: Sequence[Run],
    btc: Mapping[str, float],
    told: Any,
) -> list[Check]:
    """The conditions, written down before the test. All must hold before a mode may give PAPER signals."""
    months = {int(t.signal_ms // (30 * DAY_MS)) for t in trades}
    fall = btc.get("max_drawdown_pct", 0.0) / 100
    held = yearly(btc.get("return_pct", 0.0) / 100, len(run.worth))
    better = run.yearly > 0 and (run.fall == 0 or fall == 0 or run.yearly / run.fall > held / fall)
    honest = (
        told is not None
        and abs(told["win_said"] - told["win_real"]) <= WIN_TOLERANCE
        and told["up_inside"] is not None
        and RANGE_SHARE[0] <= told["up_inside"] <= RANGE_SHARE[1]
    )
    return [
        Check("enough", len(trades) >= MIN_TRADES and len(months) >= MIN_MONTHS),
        Check("double_cost", dear.total > 0),
        Check("better_than_btc", better),
        Check("both_halves", all(h.total > 0 for h in halves)),
        Check("potential_right", honest),
    ]


def _figures(r: Run) -> dict[str, Any]:
    return {"return_pct": r.total * 100, "yearly_pct": r.yearly * 100, "max_drawdown_pct": r.fall * 100}


def by_year(r: Run, btc_ends: np.ndarray, btc_close: np.ndarray) -> list[dict[str, Any]]:
    """Result per calendar year next to BTC's."""
    out = []
    path = np.concatenate([[1.0], r.worth])
    years = 1970 + (r.ends - 1).astype("datetime64[ms]").astype("datetime64[Y]").astype(int)
    for y in np.unique(years).tolist():
        at = np.flatnonzero(years == y)
        a, b = int(at[0]), int(at[-1])
        i = np.searchsorted(btc_ends, (r.ends[a] - DAY_MS, r.ends[b]), side="right") - 1
        btc = float(btc_close[i[1]] / btc_close[i[0]] - 1) * 100 if i[0] >= 0 else None
        out.append({"year": int(y), "return_pct": float(path[b + 1] / path[a] - 1) * 100, "btc_pct": btc})
    return out


def report(
    mode: Mode,
    trades: Sequence[ModeTrade],
    start: int,
    end: int,
    btc_d1: Bars,
    costs: ExecutionRules,
    basket: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Everything there is to say about a mode in [start, end)."""
    chosen = [t for t in one_per_coin(trades) if start <= t.signal_ms < end]
    middle = start + (end - start) // DAY_MS // 2 * DAY_MS
    run = run_account(chosen, start, end)
    dear = run_account(chosen, start, end, extra_cost=2 * (costs.fee + costs.market_cost))
    best = sorted(chosen, key=lambda t: -t.result)[:BEST]
    plain = run_account([t for t in chosen if t not in best], start, end)
    halves = [run_account(chosen, start, middle), run_account(chosen, middle, end)]
    ends = btc_d1.open_time + DAY_MS
    inside = btc_d1.close[(ends >= start) & (ends <= end)]
    btc = rec.hold(inside)
    told = check_potential(chosen)
    checks = judge(chosen, run, dear, halves, btc, told)
    passed = all(c.passed for c in checks)
    low = run.monthly_low(Z_STRICT)
    done = [t for t in chosen if t.closed]
    now = potential(done)
    results = np.array([t.result for t in done])
    lost = float(-results[results < 0].sum()) if len(results) else 0.0
    recent = [t.stop_distance for t in chosen if t.signal_ms >= end - 365 * DAY_MS] or [
        t.stop_distance for t in chosen
    ]
    verdict = ("proven" if low is not None and low > 0 else "paper") if passed else "failed"
    ordinary = run.monthly_low(rec.Z95)
    return {
        "mode": mode.key,
        "term": mode.term,
        "side": "long" if mode.side > 0 else "short",
        "compare_with": mode.of,
        "from": start,
        "to": end,
        "verdict": verdict,
        "checks": [{"code": c.code, "passed": c.passed} for c in checks],
        "account": _figures(run) | {"taken": run.taken, "used_pct": run.used * 100},
        "double_cost": _figures(dear),
        "halves": [_figures(h) for h in halves],
        # trend trading lives from a few large winners; this shows how much
        "without_best": _figures(plain) | {"left_out": len(best)},
        "monthly_low_pct": ordinary * 100 if ordinary is not None else None,
        "monthly_low_strict_pct": low * 100 if low is not None else None,
        "hold_btc": btc | {"yearly_pct": yearly(btc.get("return_pct", 0.0) / 100, len(run.worth)) * 100},
        "hold_basket": dict(basket or {}),
        "years": by_year(run, ends, btc_d1.close),
        "trades": len(chosen),
        "still_open": len(chosen) - len(done),
        "win_rate": float((results > 0).mean()) if len(results) else None,
        "average_pct": float(results.mean()) * 100 if len(results) else None,
        "profit_factor": float(results[results > 0].sum() / lost) if lost > 0 else None,
        "potential": now.to_dict(float(np.median(recent))) if now is not None else None,
        "potential_check": told,
        "curve": _thin(run),
    }


def row_key(mode: Mode) -> str:
    return f"mode:{mode.key}"


def _thin(r: Run, points: int = 240) -> list[list[float]]:
    if not len(r.ends):
        return []
    at = np.unique(np.linspace(0, len(r.ends) - 1, min(points, len(r.ends))).astype(int))
    return [[float(r.ends[i]), round(float(r.worth[i] - 1) * 100, 3)] for i in at.tolist()]
