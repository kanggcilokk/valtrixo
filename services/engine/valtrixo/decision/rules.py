"""The decision engine's rules for new positions. Pure functions, shared by the live engine and its backtest.

A setup is a strategy whose rules all pass on a closed candle. It becomes a signal only when

1. the strategy's own record in history, after costs, is not a loss (``records.py``);
2. its score reaches the threshold; and
3. every check passes: spread, reward/risk, risk limits and, for futures, liquidation and funding.

The score compares setups. It is not a probability of winning: in the test before release it separated bad
setups from less bad ones, and could not turn a losing strategy into a profitable one. That is why the record
comes first. Changing any rule here means a new ``ENGINE_VERSION``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

import numpy as np

from valtrixo.core.timeframes import Timeframe
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import PRESETS, ExitPlan, TakeProfit
from valtrixo.signals.strategies import DETECTORS, ENTRY_TF, STRATEGIES, SignalSet, any_strategy

ENGINE_VERSION = "1.0"
MIN_SCORE = 65.0

# Trend strategies normally trail without a target. The engine gives them staged targets, moves the stop to
# the entry after the first and holds a week at most, the owner's limit. In tests on 2022-2024 prices this
# made no measurable difference to the result.
TREND_PLAN = ExitPlan(
    0.05,
    (TakeProfit(2.0, 0.3), TakeProfit(4.0, 0.2)),
    max_hold_hours=168,
    stop_mode="atr",
    atr_mult=2.0,
    targets_in_r=True,
    trail_atr_mult=3.0,
    breakeven_after_tp1=True,
)

# Exits of strategies that only a trading mode uses and that do not follow the plan above. ``weak_1d_short``:
# a stop of 3 daily ATR and nothing else, for 20 days at most; the other one lasts a week, to compare.
MODE_PLANS: dict[str, ExitPlan] = {
    key: ExitPlan(
        0.05,
        (),
        max_hold_hours=24 * days,
        stop_mode="atr",
        atr_mult=3.0,
        targets_in_r=True,
        breakeven_after_tp1=False,
    )
    for key, days in (("weak_1d_short", 20), ("weak_1d_short_week", 7))
}

# The history used for records has hourly candles, so strategies that decide on 15m candles cannot be measured
# and give no signals. Long-term strategies hold for months; the engine is for trades of up to a week.
SOURCES: tuple[str, ...] = tuple(
    k
    for k, s in STRATEGIES.items()
    if s.spec.horizon == "short" and s.spec.entry_timeframe.milliseconds > ENTRY_TF.milliseconds
)

CONFLUENCE_BARS = 96  # setups of other strategies in the last 24 hours
ZONE_CHASE_ATR = 0.25  # how far past the signal price an entry is still allowed
ZONE_PULLBACK_ATR = 0.5
ZONE_CHASE_MAX = 0.01  # and never more than 1% worse than the signal price
ENTRY_BARS = 16  # 15m candles an entry may wait for the zone (4 hours)
MAX_SPREAD_BPS = 20.0
EXTREME_FUNDING = 0.001  # per settlement, against the position

Tier = Literal["proven", "trial", "losing", "unmeasured"]
Agreement = Literal["with", "against", "none"]


# the trend plan with a stop half as wide: it buys close to where it is wrong
MODE_PLANS["range_floor"] = replace(TREND_PLAN, atr_mult=1.0)


def plan_for(key: str) -> ExitPlan:
    """The exit plan the engine uses for a strategy, live and in the record."""
    if key in MODE_PLANS:
        return MODE_PLANS[key]
    preset = any_strategy(key).spec.default_preset
    return TREND_PLAN if preset == "trend" else PRESETS[preset]


def sources(market: str, side: str | None = None) -> list[str]:
    """Strategies that may be used in a market."""
    return [
        k
        for k in SOURCES
        if market in STRATEGIES[k].spec.markets and (side is None or STRATEGIES[k].spec.side == side)
    ]


def detectors(market: str) -> list[str]:
    """Strategies that are recorded and tested only. Never among ``sources``: the engine's records, scores and
    signals do not know them."""
    return [k for k, s in DETECTORS.items() if market in s.spec.markets]


# ------------------------------------------------------------------------------------------ entry zone
@dataclass(frozen=True, slots=True)
class Zone:
    low: float
    high: float

    def __contains__(self, price: float) -> bool:
        return self.low <= price <= self.high


def entry_zone(price: float, atr: float, side: int) -> Zone:
    """Where an entry is still the trade that was decided: a little past the signal price, or a pullback of up
    to half an ATR."""
    chase = min(ZONE_CHASE_ATR * atr, ZONE_CHASE_MAX * price)
    back = ZONE_PULLBACK_ATR * atr
    return Zone(price - back, price + chase) if side > 0 else Zone(price - chase, price + back)


def entry_step(zone: Zone, stop: float, side: int, o: float, high: float, low: float) -> str:
    """One 15m candle of waiting: ``fill`` at its open, ``invalid`` when the stop is touched before an entry,
    or ``wait``."""
    if side * (o - stop) <= 0:
        return "invalid"
    if o in zone:
        return "fill"
    touched = low <= stop if side > 0 else high >= stop
    return "invalid" if touched else "wait"


# ----------------------------------------------------------------------------------------------- score
@dataclass(frozen=True, slots=True)
class Part:
    code: str
    label: str
    points: float
    maximum: float
    note: str


@dataclass(frozen=True, slots=True)
class ScoreCard:
    parts: tuple[Part, ...]

    @property
    def total(self) -> float:
        return round(sum(p.points for p in self.parts), 1)

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "parts": [
                {
                    "code": p.code,
                    "label": p.label,
                    "points": round(p.points, 1),
                    "max": p.maximum,
                    "note": p.note,
                }
                for p in self.parts
            ],
        }


def _share(x: float, low: float, high: float) -> float:
    """0 at ``low``, 1 at ``high``, linear between; 0.5 when unknown."""
    if not math.isfinite(x):
        return 0.5
    return min(1.0, max(0.0, (x - low) / (high - low)))


def average_target_r(plan: ExitPlan) -> float | None:
    """The plan's targets in R, weighted by what is sold there; what trails counts at the last target. None
    for a plan without fixed targets, or with targets in percent."""
    if not plan.take_profits or not plan.targets_in_r:
        return None
    return sum(t.pct * t.fraction for t in plan.take_profits) + plan.remainder * plan.take_profits[-1].pct


def reward_risk(plan: ExitPlan, entry: float, stop: float, cost: float) -> float | None:
    """Average reward over risk after costs. ``cost`` is one market fill's cost as a share of the price."""
    gross = average_target_r(plan)
    risk = abs(entry - stop)
    if gross is None or risk <= 0:
        return None
    paid = 2 * cost * entry
    return (gross * risk - paid) / (risk + paid)


@dataclass(frozen=True, slots=True)
class SetupFacts:
    """What the score looks at, all known when the setup's candle closed."""

    side: int  # +1 long, -1 short
    tier: Tier
    mean_r: float | None  # of the strategy's record
    volume_ratio: float
    extension_atr: float  # how far the price already ran from its EMA20, in the trade's direction
    confluence: int  # other strategies with a setup in the same direction in the last 24 hours
    trend_1d: bool
    trend_4h: bool
    trend_1h: bool
    btc_4h: bool
    btc_1d: bool
    reward_risk: float | None
    quote_volume_24h: float
    spread_bps: float | None = None
    forecast: Agreement = "none"


def facts_from(
    features: Mapping[str, float],
    *,
    side: int,
    tier: Tier,
    mean_r: float | None,
    confluence: int,
    reward_risk: float | None,
    quote_volume_24h: float,
    spread_bps: float | None = None,
    forecast: Agreement = "none",
) -> SetupFacts:
    def f(name: str) -> float:
        return features.get(name, math.nan)

    def leads(a: str, b: str) -> bool:
        return side * (f(a) - f(b)) > 0  # False when either is unknown

    atr = f("atr")
    return SetupFacts(
        side=side,
        tier=tier,
        mean_r=mean_r,
        volume_ratio=f("vol_ratio"),
        extension_atr=side * (f("close") - f("ema20")) / atr if atr > 0 else math.nan,
        confluence=confluence,
        trend_1d=leads("d1_close", "d1_ema50"),
        trend_4h=leads("h4_ema20", "h4_ema50"),
        trend_1h=leads("h1_close", "h1_ema50"),
        btc_4h=leads("btc_h4_close", "btc_h4_ema50"),
        btc_1d=leads("btc_d1_close", "btc_d1_sma200"),
        reward_risk=reward_risk,
        quote_volume_24h=quote_volume_24h,
        spread_bps=spread_bps,
        forecast=forecast,
    )


def score(x: SetupFacts) -> ScoreCard:
    """Weights from the design: setup 30, forecast 25, trend 15, reward/risk, BTC and liquidity 10 each."""
    mean = x.mean_r or 0.0
    record = 15.0 if x.tier == "proven" else 5 + 5 * _share(mean, 0.0, 0.2) if x.tier == "trial" else 0.0
    volume = 5 * _share(x.volume_ratio, 0.8, 2.0)
    fresh = 5 * (1 - _share(x.extension_atr, 1.0, 3.0))
    company = 5 * min(x.confluence, 2) / 2
    setup = Part(
        "setup",
        "Kualitas setup",
        record + volume + fresh + company,
        30,
        f"rekam jejak {record:.0f}/15, volume {volume:.0f}/5, belum lari jauh {fresh:.0f}/5, "
        f"didukung {x.confluence} strategi lain {company:.0f}/5",
    )
    forecast = Part(
        "forecast",
        "Forecast",
        {"with": 25.0, "none": 12.5, "against": 0.0}[x.forecast],
        25,
        {
            "with": "arah forecast yang terbukti searah",
            "none": "netral: belum ada horizon yang arahnya terbukti",
            "against": "arah forecast yang terbukti berlawanan",
        }[x.forecast],
    )
    agree = [n for n, ok in (("1D", x.trend_1d), ("4H", x.trend_4h), ("1H", x.trend_1h)) if ok]
    trend = Part(
        "trend",
        "Trend multi-timeframe",
        5.0 * len(agree),
        15,
        f"searah di {', '.join(agree)}" if agree else "tidak ada timeframe yang searah",
    )
    rr = Part(
        "reward_risk",
        "Reward/risk",
        10 * _share(x.reward_risk, 1.0, 3.0) if x.reward_risk is not None else 0.0,
        10,
        f"rata-rata target 1:{x.reward_risk:.1f} setelah biaya"
        if x.reward_risk is not None
        else "tanpa target tetap",
    )
    btc = [n for n, ok in (("4H", x.btc_4h), ("1D", x.btc_1d)) if ok]
    market = Part(
        "market",
        "Kondisi BTC",
        5.0 * len(btc),
        10,
        f"BTC mendukung di {', '.join(btc)}" if btc else "BTC tidak mendukung",
    )
    size = 7 * _share(math.log10(max(x.quote_volume_24h, 1.0)), math.log10(5e6), 8.0)
    tight = 3 * (1 - _share(x.spread_bps, 2.0, MAX_SPREAD_BPS)) if x.spread_bps is not None else 2.0
    liquidity = Part(
        "liquidity",
        "Likuiditas dan spread",
        size + tight,
        10,
        f"volume 24 jam {x.quote_volume_24h / 1e6:,.0f} juta USDT"
        + (f", spread {x.spread_bps:.1f} bps" if x.spread_bps is not None else ""),
    )
    return ScoreCard((setup, forecast, trend, rr, market, liquidity))


# ------------------------------------------------------------------------------------------ finding setups
@dataclass(frozen=True, slots=True)
class Setup:
    key: str
    side: int
    features: dict[str, float]
    reasons: list[str]
    confluence: int


def recent_count(entries: Mapping[str, np.ndarray], key: str, i: int, bars: int = CONFLUENCE_BARS) -> int:
    """Strategies other than ``key`` with a setup in the ``bars`` candles ending at ``i``."""
    first = max(0, i - bars + 1)
    return sum(1 for k, e in entries.items() if k != key and bool(e[first : i + 1].any()))


def find_setups(
    frames: Mapping[Timeframe, Bars], btc: Mapping[Timeframe, Bars] | None, keys: Sequence[str]
) -> list[Setup]:
    """Setups whose rules all pass on the newest 15m candle, with the support of other strategies counted per
    direction."""
    sets: dict[str, SignalSet] = {k: STRATEGIES[k].evaluate(frames, btc) for k in keys}
    out: list[Setup] = []
    for k, s in sets.items():
        i = len(s.entry) - 1
        if i < 0 or not bool(s.entry[i]):
            continue
        same = {j: x.entry for j, x in sets.items() if x.side == s.side}
        out.append(
            Setup(
                k,
                s.side,
                {n: float(v[i]) for n, v in s.features.items()},
                s.reasons(i),
                recent_count(same, k, i),
            )
        )
    return out


# ------------------------------------------------------------------------------------------ last checks
@dataclass(frozen=True, slots=True)
class Checks:
    """``blocked`` empty means the signal may go out."""

    blocked: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)


def check_signal(
    x: SetupFacts,
    *,
    total: float,
    min_score: float,
    min_reward_risk: float,
    sizing_reasons: Sequence[str] = (),
    leverage: int | None = None,
    liquidation_distance: float | None = None,  # share of the price
    stop_distance: float | None = None,
    funding_rate: float | None = None,
) -> Checks:
    blocked: list[str] = []
    risks: list[str] = []
    if x.tier in ("losing", "unmeasured"):
        blocked.append(
            "Strategi ini rugi di histori setelah biaya."
            if x.tier == "losing"
            else "Rekam jejak strategi ini belum cukup."
        )
    if total < min_score:
        blocked.append(f"Skor {total:.0f}, minimal {min_score:.0f}.")
    if x.forecast == "against":
        blocked.append("Forecast yang terbukti berlawanan arah.")
    if x.reward_risk is None or x.reward_risk < min_reward_risk:
        got = "tidak ada" if x.reward_risk is None else f"1:{x.reward_risk:.1f}"
        blocked.append(f"Reward/risk {got}, minimalmu 1:{min_reward_risk:g}.")
    if x.spread_bps is not None and x.spread_bps > MAX_SPREAD_BPS:
        blocked.append(f"Spread {x.spread_bps:.0f} bps, terlalu lebar.")
    blocked += list(sizing_reasons)
    if liquidation_distance is not None and stop_distance is not None:
        if liquidation_distance <= stop_distance:
            blocked.append("Likuidasi lebih dekat dari stop loss.")
        elif liquidation_distance < 3 * stop_distance and (leverage or 1) > 1:
            risks.append(
                f"Likuidasi sekitar {liquidation_distance * 100:.0f}% dari entry di leverage {leverage}x."
            )
    if funding_rate is not None:
        against = x.side * funding_rate  # a positive rate is paid by longs
        if against >= EXTREME_FUNDING:
            blocked.append(f"Funding {funding_rate * 100:+.3f}% per settlement melawan posisi ini.")
        elif against >= EXTREME_FUNDING / 4:
            risks.append(f"Funding {funding_rate * 100:+.3f}% per settlement dibayar posisi ini.")
    if x.tier == "trial":
        risks.append("Rekam jejak strategi ini belum terbukti untung; masih tahap paper.")
    if not x.trend_1d:
        risks.append("Trend harian belum searah.")
    if not x.btc_4h:
        risks.append("BTC 4 jam tidak mendukung arah ini.")
    if x.extension_atr > 2.5:
        risks.append(f"Harga sudah lari {x.extension_atr:.1f} ATR dari rata-ratanya.")
    return Checks(blocked, risks)
