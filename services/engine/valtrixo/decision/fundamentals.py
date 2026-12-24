"""What is known about a coin besides its price. Shown, not used for advice: tested on up to 78 coins from
2016 to 2026, none of these measures ranked coins the same way in both halves of those years
(docs/LONG_TERM.md). Pure functions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import numpy as np

FRESH = timedelta(days=6)
SAME_COIN = 0.10  # a coin whose price differs more than this from Binance's is another one with the same name
MIN_SHARED = 3
LARGE, MEDIUM = 10e9, 1e9
WINDOW, MIN_VALUES = 30, 20
YEAR = 365
NEAR = 5


class Day(Protocol):
    day: datetime
    price: float | None
    market_cap: float | None
    mvrv: float | None
    active_addresses: float | None


@dataclass(frozen=True, slots=True)
class Fundamentals:
    as_of: datetime
    market_cap: float | None
    size: str | None  # "large", "medium" or "small"
    supply_change_pct: float | None  # coins in circulation against a year ago
    active_addresses: float | None  # a day, average of the last month
    active_change_pct: float | None  # against the same month a year ago
    mvrv: float | None


def same_coin(days: Sequence[Day], closes: Mapping[datetime, float]) -> bool:
    ratios = [d.price / closes[d.day] for d in days if d.price and closes.get(d.day)][-10:]
    return len(ratios) >= MIN_SHARED and abs(float(np.median(ratios)) - 1) <= SAME_COIN


def _last(days: Sequence[Day], name: str, now: datetime) -> float | None:
    for d in reversed(days):
        if now - d.day > FRESH:
            return None
        value = getattr(d, name)
        if value is not None:
            return float(value)
    return None


def _supply(days: Sequence[Day], at: datetime) -> float | None:
    near = [d for d in days if abs((d.day - at).days) <= NEAR and d.price and d.market_cap]
    if not near:
        return None
    d = min(near, key=lambda x: abs((x.day - at).days))
    return float(d.market_cap or 0) / float(d.price or 1)


def _month(days: Sequence[Day], end: datetime) -> float | None:
    start = end - timedelta(days=WINDOW)
    values = [d.active_addresses for d in days if start < d.day <= end and d.active_addresses is not None]
    return float(np.mean(values)) if len(values) >= MIN_VALUES else None


def _change(now: float | None, before: float | None) -> float | None:
    return (now / before - 1) * 100 if now and before else None


def look(days: Sequence[Day], closes: Mapping[datetime, float], now: datetime) -> Fundamentals | None:
    """``days`` oldest first; ``closes`` are Binance's daily closes by day. None when Coin Metrics has nothing
    recent on the coin, or has another coin under its name."""
    filled = [d for d in days if d.price or d.market_cap or d.mvrv or d.active_addresses]
    if not filled or now - filled[-1].day > FRESH or not same_coin(filled, closes):
        return None
    last = filled[-1].day
    cap = _last(filled, "market_cap", now)
    before = last - timedelta(days=YEAR)
    active = _month(filled, last)
    return Fundamentals(
        as_of=last,
        market_cap=cap,
        size=None if cap is None else "large" if cap >= LARGE else "medium" if cap >= MEDIUM else "small",
        supply_change_pct=_change(_supply(filled, last), _supply(filled, before)),
        active_addresses=active,
        active_change_pct=_change(active, _month(filled, before)),
        mvrv=_last(filled, "mvrv", now),
    )
