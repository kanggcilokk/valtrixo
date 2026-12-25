"""Two trading modes, tested before either may give a signal. Pure functions; nothing here runs live.

- **Days** (jangka pendek): trend breakouts with the engine's exits, closed after a week at most. Buys (Spot
  and futures) follow the daily candles, shorts the 4H and daily ones.
- **Weeks** (jangka panjang): Spot only, decided once a day. Buy when the price is above where it was 10, 20,
  40 and 80 days ago, sell when no more than half of these still hold. A stop 3 daily ATR below the entry
  limits the damage of a crash in between.

Buying needs a healthy market in both: BTC's daily close above its 200-day average.

The rules and the conditions for passing were written down before the test on the server's data. They were
chosen on ten large coins, where every variation tried gave similar results; the variant with fewer trades was
taken because a person has to place them. Changing a rule means a new ``MODES_VERSION``.

Version 3 corrects how the short-term buys are read. Version 2 bought a breakout on any of the 50 most traded
coins and lost. Breakouts carry on in the largest coins and tend to be given back in smaller ones, so only the
15 most traded coins of the month are bought.

Version 4 leaves the 4H breakout out of those buys. Its stops are so close that costs and noise ate most of
its result; the daily breakout alone trades half as often and earns about three times as much per trade.
docs/TRADING_MODES.md has how both were found and everything that was tried.

Shorting breakdowns earned no more than shorting at random. The short mode now does the opposite: it shorts
weak coins while they bounce, in a market that is healthy as a whole.

Waiting for the daily close cost part of the move, so the short-term modes now look every hour, with the
levels and stops of the daily rules. The daily versions stay as spares: PAPER uses them when the hourly ones
fail. Changed rules get new keys, so the other modes and their PAPER trades go on as they were.

``spot_orders`` is that same breakout for somebody who cannot sit and wait for it. Every morning at 00:00 UTC
(07:00 WIB) buy orders go in at the level of the coins that are close to it, for one day; the other coins are
still looked at every hour. The level, the stop and the exits do not change.

``TRIALS`` are the buys the market filter holds back: the same rule, only while BTC is below its average. They
are no candidates. PAPER follows them apart from the modes, to see on new days whether the filter is worth it.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from valtrixo.backtest.positions import ExecutionRules, entry_price
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.forecast.features import Funding
from valtrixo.forecast.history import Span, in_spans, month_starts
from valtrixo.signals import indicators as ind
from valtrixo.signals.bars import Bars
from valtrixo.signals.strategies import any_strategy

MODES_VERSION = "4.0-uji"
WEEKS_START = 1_546_300_800_000  # 2019-01-01, the first year with enough liquid coins on Binance

# --- the weeks mode
HORIZONS = (10, 20, 40, 80)  # days
LEAVE_AT = 0.5  # sell when this share of the horizons, or less, is still up
WEEKS_STOP_ATR = 3.0
MARKET_DAYS = 200
MIN_STOP, MAX_STOP = 0.003, 0.5

# --- short-term buys
LARGEST = 15  # only the coins that traded most in the month before; 5 to 20 all worked in the research
ORDER_REACH = 1.5  # daily ATR: coins further below their level get no order in the morning
UNSEEN_FROM = 1_798_070_400_000  # 2026-12-24: everything before was looked at when the rule was chosen

# --- the account every mode is tested with, the same for everyone and apart from the owner's settings
RISK = 0.01
TREND_RISK = 0.015  # of the trend mode: it has two coins to spread over instead of ten
MAX_POSITIONS = 10
MAX_PER_COIN = 0.20
MAX_VALUE = 1.0  # never more than the account's own money

# --- what a mode has to show
MIN_TRADES, MIN_MONTHS = 60, 12
MIN_PAST = 30  # finished trades before their results may be used to say what is likely
WIN_TOLERANCE = 0.10
RANGE_SHARE = (0.35, 0.65)  # of winners inside a range that should hold half of them
BEST = 5
SIDE_WORD = {1: "long", -1: "short", 0: "both"}
# one-sided 95% when fourteen candidates have been tested (Bonferroni): Spot buys in five versions, futures
# buys in four, shorts in three, the weeks mode and the trend of BTC and ETH in one each
Z_STRICT = 2.69
# the same for the fifteenth candidate, the short in a weak market. The older ones keep the bound they were
# judged by: it was right when they were, and nothing about them changed
Z_FIFTEEN = 2.72
# what a sale is taxed with in Indonesia since August 2025, of its value: at a licensed exchange, and abroad
SALES_TAX = {"local": 0.0021, "abroad": 0.01}

# --- the same coins and exits, bought at random moments: what the signal itself adds
RANDOM_DRAWS = 6  # random moments per real trade
RANDOM_ACCOUNTS = 200
RANDOM_BEATEN = 0.95

# --- the same test on the years before the weekly one, which starts three years ago. Fixed days, so it is
# measured once. From the first month in which BTC's futures have a 200-day average and enough coins trade
OLDER_FROM, OLDER_TO = 1_593_561_600_000, 1_701_388_800_000  # 2020-07-01, 2023-12-01
TOGETHER_BEATEN = 0.975  # of random accounts over both periods: a second chance has to show more


@dataclass(frozen=True, slots=True)
class TrendRule:
    """The mode that is long or short BTC and ETH (``decision.trend``)."""

    days: tuple[int, ...] = (20, 50, 100)  # of the averages
    side: int = 0  # only longs or only shorts, to see what each adds
    strict: bool = False  # out as soon as the averages no longer all agree
    late_days: int = 0  # everything this many days after the close it was decided on


@dataclass(frozen=True, slots=True)
class Mode:
    key: str
    market: str
    side: int  # 0: both
    term: str  # "days", "weeks" or "trend"
    strategies: tuple[str, ...] = ()  # of a days mode
    market_filter: bool = True
    late_days: int = 0  # enter this many days after the signal, to see what being late costs
    coins: int | None = None  # only the most traded so many of the month; None: every coin that counts
    needs: int = 0  # the market the filter wants: +1 healthy, -1 weak, 0 the one that suits the side
    of: str | None = None  # a comparison for this mode, not a candidate
    every: int = DAY_MS  # how often it decides
    spare: bool = False  # a comparison that is tested in full: PAPER uses it when the mode itself fails
    # orders in the morning at the level: "first" with the hourly signals for the other coins, "only" without
    orders: str = ""
    risk: float = RISK  # of the account, lost at the stop
    trend: TrendRule = TrendRule()  # of the trend mode
    # tested by ``decision.regimes``, not in the weekly test of the others: their results stay as they are
    apart: bool = False
    strict: float = Z_STRICT  # the bound for "proven"

    @property
    def regime(self) -> int:
        return self.needs or self.side

    @property
    def full(self) -> bool:
        """Whether it is compared with random entries: only then can it pass."""
        return self.term == "days" and (self.of is None or self.spare)


HOURLY_TREND, DAILY_TREND = ("trend_1d_hourly",), ("trend_1d",)
HOURLY_FADE, FADE = ("fade_hourly_short",), ("fade_1d_short",)
BREAKDOWN = ("trend_4h_short", "trend_1d_short")
WEAK_SHORT = ("weak_1d_short",)


def _hours(key: str, market: str, side: int, strategies: tuple[str, ...], **kw: Any) -> Mode:
    """A short-term mode that looks every hour, in a healthy market."""
    return Mode(key, market, side, "days", strategies, needs=1, every=HOUR_MS, **kw)


def _held_back(key: str, market: str, of: str) -> Mode:
    """The hourly buys that ``of`` leaves out, because BTC is below its average."""
    return Mode(key, market, 1, "days", HOURLY_TREND, needs=-1, every=HOUR_MS, coins=LARGEST, of=of)


def _trend(key: str, rule: TrendRule, of: str | None = "futures_trend") -> Mode:
    return Mode(key, "futures", rule.side, "trend", market_filter=False, risk=TREND_RISK, trend=rule, of=of)


def _weak(key: str, strategies: tuple[str, ...], of: str | None = "futures_weak_short", **kw: Any) -> Mode:
    return Mode(key, "futures", -1, "days", strategies, needs=-1, of=of, apart=True, strict=Z_FIFTEEN, **kw)


MODES: tuple[Mode, ...] = (
    _trend("futures_trend", TrendRule(), of=None),
    _trend("futures_trend_long", TrendRule(side=1)),
    _trend("futures_trend_short", TrendRule(side=-1)),
    _trend("futures_trend_strict", TrendRule(strict=True)),
    _trend("futures_trend_fast", TrendRule(days=(10, 30, 60))),
    _trend("futures_trend_slow", TrendRule(days=(30, 60, 120))),
    _trend("futures_trend_late", TrendRule(late_days=1)),
    _hours("spot_orders", "spot", 1, HOURLY_TREND, coins=LARGEST, orders="first"),
    _hours("spot_orders_only", "spot", 1, HOURLY_TREND, coins=LARGEST, orders="only", of="spot_orders"),
    _hours("spot_orders_10", "spot", 1, HOURLY_TREND, coins=10, orders="first", of="spot_orders"),
    _hours("spot_orders_20", "spot", 1, HOURLY_TREND, coins=20, orders="first", of="spot_orders"),
    _hours("spot_hours", "spot", 1, HOURLY_TREND, coins=LARGEST),
    _hours("spot_hours_any", "spot", 1, HOURLY_TREND, coins=LARGEST, market_filter=False, of="spot_hours"),
    _held_back("spot_hours_weak", "spot", of="spot_hours"),
    _hours("spot_hours_10", "spot", 1, HOURLY_TREND, coins=10, of="spot_hours"),
    _hours("spot_hours_20", "spot", 1, HOURLY_TREND, coins=20, of="spot_hours"),
    _hours("spot_hours_all", "spot", 1, HOURLY_TREND, of="spot_hours"),
    Mode("spot_days", "spot", 1, "days", DAILY_TREND, coins=LARGEST, of="spot_hours", spare=True),
    Mode("spot_weeks", "spot", 1, "weeks"),
    Mode("spot_weeks_any", "spot", 1, "weeks", market_filter=False, of="spot_weeks"),
    Mode("spot_weeks_late", "spot", 1, "weeks", late_days=1, of="spot_weeks"),
    _hours("futures_hours_long", "futures", 1, HOURLY_TREND, coins=LARGEST),
    _hours(
        "futures_hours_long_any",
        "futures",
        1,
        HOURLY_TREND,
        coins=LARGEST,
        market_filter=False,
        of="futures_hours_long",
    ),
    _held_back("futures_hours_long_weak", "futures", of="futures_hours_long"),
    _hours("futures_hours_long_10", "futures", 1, HOURLY_TREND, coins=10, of="futures_hours_long"),
    _hours("futures_hours_long_20", "futures", 1, HOURLY_TREND, coins=20, of="futures_hours_long"),
    _hours("futures_hours_long_all", "futures", 1, HOURLY_TREND, of="futures_hours_long"),
    Mode(
        "futures_days_long",
        "futures",
        1,
        "days",
        DAILY_TREND,
        coins=LARGEST,
        of="futures_hours_long",
        spare=True,
    ),
    _hours("futures_hours_fade", "futures", -1, HOURLY_FADE),
    _hours(
        "futures_hours_fade_any", "futures", -1, HOURLY_FADE, market_filter=False, of="futures_hours_fade"
    ),
    _hours("futures_hours_fade_15", "futures", -1, HOURLY_FADE, coins=LARGEST, of="futures_hours_fade"),
    _hours("futures_hours_fade_20", "futures", -1, ("fade20_hourly_short",), of="futures_hours_fade"),
    _hours("futures_hours_fade_30", "futures", -1, ("fade30_hourly_short",), of="futures_hours_fade"),
    Mode("futures_days_fade", "futures", -1, "days", FADE, needs=1, of="futures_hours_fade", spare=True),
    Mode(
        "futures_days_short", "futures", -1, "days", BREAKDOWN, market_filter=False, of="futures_hours_fade"
    ),
    # short what breaks down while BTC is below its 200-day average (needs=-1), and give it 20 days
    _weak("futures_weak_short", WEAK_SHORT, of=None),
    _weak("futures_weak_short_any", WEAK_SHORT, market_filter=False),
    _weak("futures_weak_short_15", WEAK_SHORT, coins=LARGEST),
    _weak("futures_weak_short_week", ("weak_1d_short_week",)),
)

# on PAPER as well, but apart: no part of the modes' results, nothing to follow with money
TRIALS = ("spot_hours_weak", "futures_hours_long_weak")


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
    key: str = ""  # the strategy, of a days mode
    order: bool = False  # bought by an order that waited since ``signal_ms``
    filled: bool = True  # False: an order that was not hit. It only kept a place and money until ``exit_ms``

    @property
    def held_from(self) -> int:
        """Since when it takes up room in the account."""
        return self.signal_ms if self.order else self.entry_ms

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
@dataclass(frozen=True, slots=True)
class Mornings:
    """What a coin's daily candles say each time a day has closed: where a buy order goes, if anywhere."""

    at: np.ndarray  # the close of the day, when the order is placed
    level: np.ndarray
    atr: np.ndarray
    ok: np.ndarray

    @classmethod
    def of(cls, d1: Bars, btc_h4: Bars) -> Mornings:
        """The rules of the hourly breakout, for a price at the level: above the daily EMA50, and BTC's 4H
        close above its EMA50. Only for coins that have the level still ahead of them, and near."""
        at = d1.open_time + DAY_MS
        level = ind.highest(d1.high, int(any_strategy(HOURLY_TREND[0]).spec.params["breakout_bars"]))
        atr = ind.atr(d1.high, d1.low, d1.close, 14)
        i = np.searchsorted(btc_h4.close_time, at, side="left") - 1
        average = ind.ema(btc_h4.close, 50)
        with np.errstate(invalid="ignore"):
            rising = btc_h4.close[i] > average[i]
            near = (d1.close <= level) & (level - d1.close <= ORDER_REACH * atr)
            ok = (i >= 0) & rising & near & (level > ind.ema(d1.close, 50)) & (atr > 0)
        return cls(at, level, atr, np.asarray(ok, dtype=bool))


class DaysCoin:
    """One coin's candles with what the strategies saw, so that a trade can start at any moment."""

    def __init__(
        self,
        symbol: str,
        side: int,
        strategies: Sequence[str],
        h1: Bars,
        d1: Bars,
        btc: Mapping[Timeframe, Bars],
        market: Market,
        costs: ExecutionRules,
        funding: Funding | None = None,
        regime: int = 0,
    ) -> None:
        frames = rec.frames_from(h1, d1)
        self.symbol, self.side, self.costs, self.funding = symbol, side, costs, funding
        self.mornings = Mornings.of(d1, btc[Timeframe.H4]) if len(d1) and Timeframe.H4 in btc else None
        self.bars = b = frames[Timeframe.M15]
        self.closes = b.open_time + rec.M15
        self.allowed = market.at(self.closes, regime or side)
        self.traded = np.concatenate([[0.0], np.cumsum(b.volume * b.close)])
        self.entries: dict[str, np.ndarray] = {}
        self.atr: dict[str, np.ndarray] = {}
        if len(b) < 200 or len(d1) < 60:
            return
        for key in strategies:
            s = any_strategy(key).evaluate(frames, btc)
            self.entries[key], self.atr[key] = s.entry, s.features["atr"]

    def trade(self, key: str, i: int) -> ModeTrade | None:
        """Bought or shorted after candle ``i`` with the strategy's own stop and exits."""
        got = rec.simulate(
            self.bars,
            i,
            key,
            self.side,
            float(self.atr[key][i]),
            math.nan,
            self.costs,
            self.funding,
            daily_marks=True,
        )
        if got is None:
            return None
        return ModeTrade(
            self.symbol,
            self.side,
            int(self.closes[i]),
            got.entry_ms,
            got.exit_ms,
            got.result,
            got.stop_distance,
            float(self.traded[i + 1] - self.traded[max(0, i - 95)]),
            got.marks,
            got.closed,
            key,
        )

    def setups(self, spans: list[Span]) -> list[tuple[ModeTrade, bool]]:
        """Every setup in ``spans`` as a trade, with whether the market filter allowed it."""
        counted = in_spans(self.closes, spans)
        out = []
        for key, entry in self.entries.items():
            for i in np.flatnonzero(entry & counted).tolist():
                t = self.trade(key, i)
                if t is not None:
                    out.append((t, bool(self.allowed[i])))
        return out

    def orders(self, key: str, spans: list[Span]) -> list[tuple[ModeTrade, bool]]:
        """The morning orders in ``spans``, also those that were not hit, with whether the market filter
        allowed them."""
        m = self.mornings
        if m is None or key not in self.entries:
            return []
        out = []
        for d in np.flatnonzero(m.ok & in_spans(m.at, spans)).tolist():
            at, level, atr = int(m.at[d]), float(m.level[d]), float(m.atr[d])
            i = int(np.searchsorted(self.bars.open_time, at)) - 1  # the last candle before it
            if i < 0 or i + 1 >= len(self.bars) or int(self.closes[i]) != at:
                continue
            levels = dr.plan_for(key).levels(
                entry_price(level, self.costs, 1), atr=atr, structure_stop=math.nan, side=1
            )
            if levels is None:
                continue
            volume = float(self.traded[i + 1] - self.traded[max(0, i - 95)])
            ok = bool(self.allowed[i])
            hit = rec.fill_order(self.bars, at, at + DAY_MS, level, atr)
            got = None
            if hit is not None:
                rest, price = hit
                got = rec.hold_trade(
                    rest, 0, price, at, key, 1, atr, math.nan, self.costs, self.funding, daily_marks=True
                )
            if got is None:
                distance = 1 - levels[0] / entry_price(level, self.costs, 1)
                gone = (self.symbol, 1, at, at, at + DAY_MS, 0.0, distance, volume, ())
                out.append((ModeTrade(*gone, key=key, order=True, filled=False), ok))
                continue
            made = (self.symbol, 1, at, got.entry_ms, got.exit_ms, got.result, got.stop_distance, volume)
            out.append((ModeTrade(*made, got.marks, got.closed, key, order=True), ok))
        return out

    def random(
        self, like: Sequence[ModeTrade], spans: list[Span], market_filter: bool
    ) -> list[list[ModeTrade]]:
        """For each real trade, ``RANDOM_DRAWS`` trades of the same strategy at random moments at which the
        mode could have traded this coin. The same candles always give the same draws."""
        rng = np.random.default_rng(zlib.crc32(f"{self.symbol}{self.side}".encode()))
        could = in_spans(self.closes, spans) & (self.allowed | (not market_filter))
        out = []
        moments: dict[str, np.ndarray] = {}
        for t in like:
            if t.key not in moments:
                moments[t.key] = np.flatnonzero(could & np.isfinite(self.atr[t.key]))
            at = moments[t.key]
            if not len(at):
                continue
            drawn = [self.trade(t.key, i) for i in rng.choice(at, RANDOM_DRAWS).tolist()]
            found = [d for d in drawn if d is not None]
            if found:
                out.append(found)
        return out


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
    return DaysCoin(symbol, side, strategies, h1, d1, btc, market, costs, funding).setups(spans)


def one_per_coin(trades: Iterable[ModeTrade]) -> list[ModeTrade]:
    """In time order, without setups that came while the coin's previous trade was still open. On a day with
    an order for the coin the order is the only way in."""
    free: dict[str, int] = {}
    ordered: dict[str, int] = {}  # the day of the coin's newest order
    out = []
    for t in sorted(trades, key=lambda t: (t.signal_ms, t.symbol, t.order, t.entry_ms)):
        if t.signal_ms < free.get(t.symbol, 0):
            continue
        if t.order:
            ordered[t.symbol] = t.signal_ms
        elif t.signal_ms <= ordered.get(t.symbol, -DAY_MS) + DAY_MS:
            continue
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


def random_totals(pool: Sequence[Sequence[ModeTrade]], start: int, end: int) -> list[float]:
    """Results of accounts that took the same number of trades in the same coins, but at random moments."""
    rng = np.random.default_rng(1)
    out = []
    for _ in range(RANDOM_ACCOUNTS if pool else 0):
        picks = [draws[int(rng.integers(len(draws)))] for draws in pool]
        out.append(run_account(one_per_coin(picks), start, end).total)
    return sorted(out)


def yearly(total: float, days: int) -> float:
    return float((1 + total) ** (365 / days) - 1) if days > 0 and total > -1 else -1.0


def run_account(
    trades: Sequence[ModeTrade], start: int, end: int, extra_cost: float = 0.0, *, risk: float = RISK
) -> Run:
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
                worth += o.value * (o.trade.result - extra_cost) if o.trade.filled else 0.0
                del held[symbol]

    for day in range(start, end, DAY_MS):
        close = day + DAY_MS
        while q < len(queue) and queue[q].held_from < close:
            t = queue[q]
            q += 1
            settle(t.held_from)
            if t.symbol in held or len(held) >= MAX_POSITIONS:
                continue
            total = worth + sum(o.value * o.now for o in held.values())
            room = MAX_VALUE * total - sum(o.value for o in held.values())
            value = min(total * risk / t.stop_distance, total * MAX_PER_COIN, room)
            if value <= 0.005 * total:
                continue
            held[t.symbol] = _Open(t, value)
            taken += t.filled
        settle(close)
        for o in held.values():
            marks = o.trade.marks
            while o.next_mark < len(marks) and marks[o.next_mark][0] <= close:
                o.now = marks[o.next_mark][1]
                o.next_mark += 1
        total = worth + sum(o.value * o.now for o in held.values())
        ends.append(close)
        path.append(total)
        invested = sum(o.value for o in held.values() if o.trade.filled)
        used.append(invested / total if total > 0 else 0.0)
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


POTENTIAL_CHECK = "potential_right"
# May run on PAPER without having passed its test, as long as the only condition it misses is the one on the
# figures its signals would give. Those are then left out. Asked for by the owner on 24 December 2026, after
# the test on the server: +18% a year, fall 16%, better than every random account, only this one missed. The
# conditions stayed as they were, so it has not passed, and without that nothing is ready for real money.
UNPROVEN = ("futures_trend",)


def missed(report: Mapping[str, Any]) -> set[str]:
    """The conditions that a report did not meet."""
    return {c["code"] for c in report.get("checks") or () if not c["passed"]}


def runs_unproven(key: str, report: Mapping[str, Any]) -> bool:
    return key in UNPROVEN and missed(report) == {POTENTIAL_CHECK}


def judge(
    trades: Sequence[ModeTrade],
    run: Run,
    dear: Run,
    halves: Sequence[Run],
    btc: Mapping[str, float],
    told: Any,
    random: Sequence[float] | None = None,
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
    checks = [
        Check("enough", len(trades) >= MIN_TRADES and len(months) >= MIN_MONTHS),
        Check("double_cost", dear.total > 0),
        Check("better_than_btc", better),
        Check("both_halves", all(h.total > 0 for h in halves)),
        Check(POTENTIAL_CHECK, honest),
    ]
    if random is not None:
        checks.append(Check("better_than_random", beaten(random, run.total) >= RANDOM_BEATEN))
    return checks


def market_now(btc_d1: Bars) -> dict[str, Any] | None:
    """BTC against its 200-day average on the last finished day, and since when it has been on that side."""
    average = ind.sma(btc_d1.close, MARKET_DAYS)
    known = np.isfinite(average)
    if not len(average) or not known[-1]:
        return None
    strong = btc_d1.close > average
    other = np.flatnonzero(known & (strong != strong[-1]))
    first = int(other[-1]) + 1 if len(other) else int(np.flatnonzero(known)[0])
    return {
        "strong": bool(strong[-1]),
        "distance_pct": float(btc_d1.close[-1] / average[-1] - 1) * 100,
        "since": int(btc_d1.open_time[first]) + DAY_MS,
    }


def beaten(random: Sequence[float], total: float) -> float:
    """Share of the random accounts that did worse."""
    return float(np.mean(np.array(random) < total)) if len(random) else 0.0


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
    pool: Sequence[Sequence[ModeTrade]] | None = None,
    luck: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Everything there is to say about a mode in [start, end). ``pool`` holds the random trades to compare
    it with, only for days modes that are candidates; ``luck`` the results of random accounts themselves."""

    def account(rows: Sequence[ModeTrade], a: int = start, b: int = end, extra_cost: float = 0.0) -> Run:
        return run_account(rows, a, b, extra_cost, risk=mode.risk)

    # orders that were not hit are no trades, but they did take up room in the account
    every = [t for t in one_per_coin(trades) if start <= t.signal_ms < end]
    chosen = [t for t in every if t.filled]
    middle = start + (end - start) // DAY_MS // 2 * DAY_MS
    run = account(every)
    dear = account(every, extra_cost=2 * (costs.fee + costs.market_cost))
    taxed = {k: account(every, extra_cost=x) for k, x in SALES_TAX.items()}
    best = sorted(chosen, key=lambda t: -t.result)[:BEST]
    plain = account([t for t in every if t not in best])
    halves = [account(every, start, middle), account(every, middle, end)]
    ends = btc_d1.open_time + DAY_MS
    inside = btc_d1.close[(ends >= start) & (ends <= end)]
    btc = rec.hold(inside)
    told = check_potential(chosen)
    random = random_totals(pool, start, end) if pool is not None else luck
    checks = judge(chosen, run, dear, halves, btc, told, random)
    unseen = None
    if mode.of is None and start < UNSEEN_FROM < end:
        later = account(every, UNSEEN_FROM)
        unseen = _figures(later) | {"from": UNSEEN_FROM, "taken": later.taken}
    passed = all(c.passed for c in checks)
    low = run.monthly_low(mode.strict)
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
        "side": SIDE_WORD[mode.side],
        "compare_with": mode.of,
        "from": start,
        "to": end,
        "verdict": verdict,
        "checks": [{"code": c.code, "passed": c.passed} for c in checks],
        "account": _figures(run) | {"taken": run.taken, "used_pct": run.used * 100},
        "double_cost": _figures(dear),
        "after_tax": {k: _figures(r) | {"tax_pct": SALES_TAX[k] * 100} for k, r in taxed.items()},
        "halves": [_figures(h) for h in halves],
        # trend trading lives from a few large winners; this shows how much
        "without_best": _figures(plain) | {"left_out": len(best)},
        "random": {
            "accounts": len(random),
            "beaten": beaten(random, run.total),
            "return_pct": float(np.median(random)) * 100,
            "best_return_pct": float(np.quantile(random, RANDOM_BEATEN)) * 100,
            "totals_pct": [round(x * 100, 3) for x in random],
        }
        if random
        else None,
        "unseen": unseen,
        "market": market_now(btc_d1),
        "largest": mode.coins,
        "monthly_low_pct": ordinary * 100 if ordinary is not None else None,
        "monthly_low_strict_pct": low * 100 if low is not None else None,
        "hold_btc": btc | {"yearly_pct": yearly(btc.get("return_pct", 0.0) / 100, len(run.worth)) * 100},
        "hold_basket": dict(basket or {}),
        "years": by_year(run, ends, btc_d1.close),
        "trades": len(chosen),
        "orders": _orders(every, start, end) if mode.orders else None,
        "still_open": len(chosen) - len(done),
        "win_rate": float((results > 0).mean()) if len(results) else None,
        "average_pct": float(results.mean()) * 100 if len(results) else None,
        "profit_factor": float(results[results > 0].sum() / lost) if lost > 0 else None,
        "potential": now.to_dict(float(np.median(recent))) if now is not None else None,
        "potential_check": told,
        "curve": _thin(run),
    }


def _orders(trades: Sequence[ModeTrade], start: int, end: int) -> dict[str, Any]:
    """How much work the morning orders are, and how often they are hit."""
    placed = [t for t in trades if t.order]
    days = len({t.signal_ms for t in placed})
    hit = sum(t.filled for t in placed)
    return {
        "placed": len(placed),
        "hit": hit,
        "days": days,
        "days_share": days / max((end - start) // DAY_MS, 1),
        "per_day": len(placed) / days if days else None,
        "signals": sum(not t.order for t in trades),  # bought on an hourly signal instead
    }


def with_older(r: dict[str, Any], older: dict[str, Any] | None) -> dict[str, Any]:
    """The weekly report ``r`` of a short-term mode together with the same test on the older years.

    A mode has to have earned something in the older years too, at double costs. And one that beats too few
    random accounts in the last three years may still pass when it beats enough of them over both periods."""
    if older is None:
        return r | {"older": None}
    a, o = r["account"], older["account"]
    now, then = r["random"], older["random"]
    both = None
    if now and then:
        # every pair of a random account of the one period and one of the other
        pairs = np.outer(1 + np.array(now["totals_pct"]) / 100, 1 + np.array(then["totals_pct"]) / 100)
        both = beaten(pairs.ravel().tolist(), (1 + a["return_pct"] / 100) * (1 + o["return_pct"] / 100))
    out = r | {
        "older": {
            **{k: older[k] for k in ("from", "to", "double_cost", "trades", "coins", "delisted_coins")},
            **{k: older[k] for k in ("account", "hold_btc", "hold_basket", "years")},
            "random": {k: then[k] for k in ("beaten", "return_pct")} if then else None,
            "together_beaten": both,
        }
    }
    if not now:
        return out
    earned = older["trades"] >= MIN_PAST and older["double_cost"]["return_pct"] > 0
    second = both is not None and both >= TOGETHER_BEATEN
    checks = [
        c | {"passed": c["passed"] or second} if c["code"] == "better_than_random" else c for c in r["checks"]
    ] + [{"code": "older_years", "passed": earned}]
    low = r["monthly_low_strict_pct"]
    verdict = "failed"
    if all(c["passed"] for c in checks):
        verdict = "proven" if low is not None and low > 0 else "paper"
    return out | {"checks": checks, "verdict": verdict}


def term_of(key: str) -> str:
    """ "days", "weeks" or "trend", also for a mode that no longer exists."""
    gone = next((x for x in ("trend", "weeks") if x in key), "days")
    return next((m.term for m in MODES if m.key == key), gone)


def risk_of(key: str) -> float:
    return next((m.risk for m in MODES if m.key == key), RISK)


def rule_of(key: str) -> TrendRule:
    return next((m.trend for m in MODES if m.key == key), TrendRule())


def strategy_of(key: str) -> str:
    """The strategy whose exits a days mode uses."""
    return next((m.strategies[0] for m in MODES if m.key == key and m.strategies), DAILY_TREND[0])


def row_key(mode: Mode) -> str:
    return f"mode:{mode.key}"


def older_key(mode: Mode) -> str:
    return f"{row_key(mode)}@2020"


def _thin(r: Run, points: int = 240) -> list[list[float]]:
    if not len(r.ends):
        return []
    at = np.unique(np.linspace(0, len(r.ends) - 1, min(points, len(r.ends))).astype(int))
    return [[float(r.ends[i]), round(float(r.worth[i] - 1) * 100, 3)] for i in at.tolist()]
