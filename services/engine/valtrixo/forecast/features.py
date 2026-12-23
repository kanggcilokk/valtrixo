"""Model inputs from closed candles. The same function serves training and live forecasts.

``build`` returns one row per reference time. Every value is computed from a fixed window that ends with the
last candle closed at the reference time. So a row built from years of history equals the row the worker
builds from its 1000 newest hourly candles, and later candles cannot change it (both tested).

Returns are divided by the coin's own volatility, which lets one model learn from all coins at once. Missing
values stay NaN; LightGBM handles them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS
from valtrixo.forecast.baseline import MAX_GAP_SHARE, MIN_RETURNS, SPECS, Horizon
from valtrixo.signals.bars import Bars

F64 = NDArray[np.float64]
F32 = NDArray[np.float32]
I64 = NDArray[np.int64]

WINDOW = 1000  # hourly candles a row may use, the number the worker reads
RETURNS = WINDOW - 1
RET_HOURS = (1, 4, 12, 24, 72, 168, 720)
SMA_HOURS = (80, 200, 800)  # about the 20, 50 and 200 averages of the 4h chart
SMA_DAYS = (20, 50, 200)
RSI_HOURS = (14, 56, 336)  # 14 candles of 1h, 4h and 1d
RANGE_HOURS = (24, 168, 720)
SEASON_DAYS = 28
BTC_HOURS = (4, 24, 168)
FUNDING_DELAY_MS = 5 * MINUTE_MS

BASE_FEATURES: tuple[str, ...] = (
    *(f"ret_{n}h" for n in RET_HOURS),
    "vol_level",
    "vol_24_168",
    "vol_72_336",
    "vol_336_normal",
    "vol_range_24h",
    "vol_jump_24h",
    "vol_last_range",
    "season_next_1h",
    "season_next_4h",
    *(f"sma_{n}h" for n in SMA_HOURS),
    *(f"sma_{n}d" for n in SMA_DAYS),
    *(f"rsi_{n}h" for n in RSI_HOURS),
    *(f"pos_{n}h" for n in RANGE_HOURS),
    "volume_1h",
    "volume_24h",
    *(f"btc_ret_{n}h" for n in BTC_HOURS),
    "btc_vol_level",
    "btc_vol_24_168",
    "btc_sma_50d",
    "btc_sma_200d",
    "rel_btc_24h",
    "rel_btc_168h",
    "hour",
    "weekday",
)
FUNDING_FEATURES: tuple[str, ...] = ("funding_24h", "funding_168h")

# What a feature describes, for explaining a forecast in words.
GROUPS: dict[str, tuple[str, ...]] = {
    "short_trend": ("ret_1h", "ret_4h", "ret_12h", "ret_24h", "sma_80h", "pos_24h", "rsi_14h", "rsi_56h"),
    "long_trend": (
        "ret_72h",
        "ret_168h",
        "ret_720h",
        "sma_200h",
        "sma_800h",
        "sma_20d",
        "sma_50d",
        "sma_200d",
        "pos_168h",
        "pos_720h",
        "rsi_336h",
    ),
    "volatility": tuple(n for n in BASE_FEATURES if n.startswith("vol_")),
    "volume": ("volume_1h", "volume_24h"),
    "btc": tuple(n for n in BASE_FEATURES if n.startswith("btc_")),
    "vs_btc": ("rel_btc_24h", "rel_btc_168h"),
    "time": ("hour", "weekday", "season_next_1h", "season_next_4h"),
    "funding": FUNDING_FEATURES,
}


def names(market: str) -> tuple[str, ...]:
    return BASE_FEATURES + FUNDING_FEATURES if market == "futures" else BASE_FEATURES


@dataclass(frozen=True, slots=True)
class Funding:
    """Settled funding rates; ``time`` in ms, ascending."""

    time: I64
    rate: F64


@dataclass(frozen=True, slots=True)
class Hours:
    """Hourly candles on a complete grid: hours without a candle are NaN."""

    open_time: I64
    high: F64
    low: F64
    close: F64
    volume: F64  # USDT, approximately: base volume times close

    @classmethod
    def from_bars(cls, h1: Bars) -> Hours:
        if len(h1) == 0:
            empty = np.array([], dtype=np.float64)
            return cls(np.array([], dtype=np.int64), empty, empty, empty, empty)
        first, last = int(h1.open_time[0]), int(h1.open_time[-1])
        n = (last - first) // HOUR_MS + 1
        at = (h1.open_time - first) // HOUR_MS

        def spread(values: F64) -> F64:
            out = np.full(n, np.nan)
            out[at] = values
            return out

        return cls(
            first + np.arange(n, dtype=np.int64) * HOUR_MS,
            spread(h1.high),
            spread(h1.low),
            spread(h1.close),
            spread(h1.volume * h1.close),
        )

    def index_of(self, refs: I64) -> I64:
        """Position of the candle that closes at each reference time; -1 outside the grid."""
        if len(self.open_time) == 0:
            return np.full(len(refs), -1, dtype=np.int64)
        at = (refs - HOUR_MS - self.open_time[0]) // HOUR_MS
        ok = (at >= 0) & (at < len(self.open_time)) & (refs % HOUR_MS == 0)
        return np.where(ok, at, -1).astype(np.int64)


@dataclass(frozen=True, slots=True)
class Rows:
    refs: I64  # reference times that have a row
    x: F32  # one row per reference time, columns as in names(market)
    sigma: dict[Horizon, F64]  # volatility over the whole horizon (log return)
    close: F64  # reference price


def _windows(values: F64, at: I64, n: int) -> F64:
    """The ``n`` values ending at each position; NaN before the series starts."""
    padded = np.concatenate([np.full(n - 1, np.nan), values])
    return sliding_window_view(padded, n)[at]


def _known(x: F64) -> F64:
    """1.0 where a value exists, for counting."""
    return (~np.isnan(x)).astype(np.float64)


def _trailing_sum(values: F64, n: int) -> F64:
    total = np.concatenate([[0.0], np.cumsum(values)])
    ends = np.arange(1, len(values) + 1)
    return np.asarray(total[ends] - total[np.maximum(ends - n, 0)])


def _trailing_mean(values: F64, n: int) -> F64:
    """Mean of the known values among the last ``n``; NaN when more than half of them are missing."""
    count = _trailing_sum(_known(values), n)
    total = _trailing_sum(np.nan_to_num(values), n)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(count >= n / 2, total / count, np.nan)


def _weighted_vol(squared: F64, half_life: float) -> F64:
    """Root of the exponentially weighted mean of squared hourly returns over the last ``RETURNS`` hours."""
    weights = 0.5 ** (np.arange(RETURNS) / half_life)
    n = len(squared)
    total = np.convolve(np.nan_to_num(squared), weights)[:n]
    count = np.convolve(_known(squared), weights)[:n]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.sqrt(np.where(count > 0, total / count, np.nan))


def _filled(close: F64) -> F64:
    """Close with gaps carried forward; a missing hour did not change the last known price."""
    known = np.where(np.isnan(close), 0, np.arange(len(close)))
    return close[np.maximum.accumulate(known)] if len(close) else close


def _lagged(values: F64, at: I64, lag: int) -> F64:
    out = np.full(len(at), np.nan)
    ok = at >= lag
    out[ok] = values[at[ok] - lag]
    return out


@dataclass(frozen=True, slots=True)
class _Core:
    """Series of one coin from which its own features and, for BTC, those of the other coins are taken."""

    logc: F64
    r: F64
    vols: dict[int, F64]  # by half-life
    normal: F64


def _core(h: Hours) -> _Core:
    logc = np.log(_filled(h.close))
    raw = np.log(h.close)
    r = np.concatenate([[np.nan], np.diff(raw)]) if len(raw) else raw
    squared = r**2
    vols = {s.half_life_hours: _weighted_vol(squared, s.half_life_hours) for s in SPECS.values()}
    normal = np.sqrt(_trailing_mean(squared, RETURNS)) if len(r) else r
    return _Core(logc, r, vols, normal)


def _daily_gaps(d1: Bars, refs: I64, logc: F64, sigma: F64, days: Sequence[int]) -> list[F64]:
    """Distance to daily averages in units of the coin's volatility over that many days."""
    last = np.searchsorted(d1.close_time, refs - 1, side="right") - 1
    out = []
    for n in days:
        gap = np.full(len(refs), np.nan)
        # complete and current: n daily candles in a row, the newest being yesterday's
        ok = last >= n - 1
        idx = last[ok]
        current = d1.open_time[idx] == (refs[ok] // DAY_MS - 1) * DAY_MS
        whole = d1.open_time[idx] - d1.open_time[idx - (n - 1)] == (n - 1) * DAY_MS
        mean = sliding_window_view(d1.close, n)[idx - (n - 1)].mean(axis=1) if len(idx) else np.array([])
        value = (logc[ok] - np.log(mean)) / (sigma[ok] * np.sqrt(24 * n))
        gap[ok] = np.where(current & whole, value, np.nan)
        out.append(gap)
    return out


def _funding(funding: Funding | None, refs: I64) -> list[F64]:
    """Funding paid over the last day and week, per day, in percent. A settlement counts from
    ``FUNDING_DELAY_MS`` after it happened, so live and training see the same ones."""
    known = refs - FUNDING_DELAY_MS
    out = []
    for hours in (24, 168):
        total = np.full(len(refs), np.nan)
        if funding is not None and len(funding.time):
            cum = np.concatenate([[0.0], np.cumsum(funding.rate)])
            hi = np.searchsorted(funding.time, known, side="right")
            lo = np.searchsorted(funding.time, known - hours * HOUR_MS, side="right")
            whole = funding.time[0] <= known - (hours - 8) * HOUR_MS
            last = np.where(hi > 0, funding.time[np.maximum(hi - 1, 0)], 0)
            current = known - last <= 8 * HOUR_MS + FUNDING_DELAY_MS
            total = np.where(whole & current & (hi > lo), (cum[hi] - cum[lo]) * 24 / hours * 100, np.nan)
        out.append(total)
    return out


def build(
    market: str,
    h1: Bars,
    d1: Bars,
    btc_h1: Bars,
    btc_d1: Bars,
    refs: I64,
    *,
    funding: Funding | None = None,
) -> Rows:
    """Rows for the reference times with enough history; the others are left out."""
    h, b = Hours.from_bars(h1), Hours.from_bars(btc_h1)
    at, bat = h.index_of(refs), b.index_of(refs)
    ok = (at >= 0) & (bat >= 0)
    if ok.any():
        ok[ok] &= ~np.isnan(h.close[at[ok]]) & ~np.isnan(b.close[bat[ok]])
    if ok.any():
        known = _trailing_sum(_known(np.concatenate([[np.nan], np.diff(h.close)])), RETURNS)
        span = np.minimum(at[ok], RETURNS)
        ok[ok] &= (known[at[ok]] >= MIN_RETURNS) & (known[at[ok]] >= (1 - MAX_GAP_SHARE) * span)
    refs, at, bat = refs[ok], at[ok], bat[ok]
    if len(refs) == 0:
        empty = np.array([], dtype=np.float64)
        return Rows(refs, np.empty((0, len(names(market))), np.float32), {h_: empty for h_ in SPECS}, empty)

    c, bc = _core(h), _core(b)
    logc, blogc = c.logc[at], bc.logc[bat]
    sigma = c.vols[SPECS[Horizon.H24].half_life_hours][at]  # the unit most features are measured in
    bsigma = bc.vols[SPECS[Horizon.H24].half_life_hours][bat]
    fast, slow, slowest = (c.vols[SPECS[k].half_life_hours][at] for k in (Horizon.H1, Horizon.D3, Horizon.D7))
    moved = np.isfinite(sigma) & (sigma > 0) & (fast > 0) & np.isfinite(bsigma) & (bsigma > 0)
    if not moved.all():
        keep = refs[moved]
        return build(market, h1, d1, btc_h1, btc_d1, keep, funding=funding)

    cols: list[F64] = []
    with np.errstate(invalid="ignore", divide="ignore"):
        change = {n: logc - _lagged(c.logc, at, n) for n in {*RET_HOURS, *BTC_HOURS}}
        bchange = {n: blogc - _lagged(bc.logc, bat, n) for n in BTC_HOURS}
        cols += [change[n] / (sigma * np.sqrt(n)) for n in RET_HOURS]

        normal = c.normal[at]
        spread2 = np.log(h.high / h.low) ** 2
        parkinson = np.sqrt(_trailing_mean(spread2, 24)[at] / (4 * np.log(2)))
        plain24 = np.sqrt(_trailing_mean(c.r**2, 24)[at])
        cols += [
            np.log(sigma),
            np.log(fast / slow),
            np.log(sigma / slowest),
            np.log(slowest / normal),
            np.log(np.maximum(parkinson, 1e-9) / np.maximum(plain24, 1e-9)),
            np.nanmax(np.abs(np.nan_to_num(_windows(c.r, at, 24))), axis=1) / sigma,
            np.sqrt(spread2[at]) / sigma,
        ]

        # how lively the coming hours of the day usually are, from the same hours of the last four weeks
        usual = _trailing_mean(c.r**2, 24 * SEASON_DAYS)[at]
        by_lead = []
        for lead in (1, 2, 3, 4):
            days = np.stack([_lagged(c.r**2, at, 24 * d - lead) for d in range(1, SEASON_DAYS + 1)])
            seen = _known(days).sum(axis=0)
            mean = np.where(seen >= SEASON_DAYS / 2, np.nansum(days, axis=0) / np.maximum(seen, 1), np.nan)
            by_lead.append(mean)
        cols += [
            np.log(np.maximum(by_lead[0], 1e-12) / usual) / 2,
            np.log(np.maximum(np.mean(by_lead, axis=0), 1e-12) / usual) / 2,
        ]

        filled = np.exp(c.logc)
        for n in SMA_HOURS:
            mean = _trailing_sum(filled, n)[at] / n
            gap = (logc - np.log(mean)) / (sigma * np.sqrt(n))
            cols.append(np.where(at >= n - 1, gap, np.nan))
        cols += _daily_gaps(d1, refs, logc, sigma, SMA_DAYS)

        up, down = np.maximum(np.nan_to_num(c.r), 0), np.maximum(-np.nan_to_num(c.r), 0)
        for n in RSI_HOURS:
            gain, loss = _trailing_sum(up, n)[at], _trailing_sum(down, n)[at]
            total = gain + loss
            cols.append(np.where((at >= n) & (total > 1e-12), 100 * gain / total, np.nan))
        for n in RANGE_HOURS:
            top = np.nanmax(_windows(h.high, at, n), axis=1)
            bottom = np.nanmin(_windows(h.low, at, n), axis=1)
            place = (np.exp(logc) - bottom) / np.where(top > bottom, top - bottom, np.nan)
            cols.append(np.where(at >= n - 1, place, np.nan))

        month = np.maximum(_trailing_mean(h.volume, 720)[at], 1e-9)
        cols += [
            np.log(np.maximum(h.volume[at], 1e-9) / np.maximum(_trailing_mean(h.volume, 168)[at], 1e-9)),
            np.log(np.maximum(_trailing_mean(h.volume, 24)[at], 1e-9) / month),
        ]

        cols += [bchange[n] / (bsigma * np.sqrt(n)) for n in BTC_HOURS]
        bfast, bslow = (bc.vols[SPECS[k].half_life_hours][bat] for k in (Horizon.H1, Horizon.D3))
        cols += [np.log(bsigma), np.log(bfast / bslow)]
        cols += _daily_gaps(btc_d1, refs, blogc, bsigma, (50, 200))
        cols += [(change[n] - bchange[n]) / (sigma * np.sqrt(n)) for n in (24, 168)]

        cols += [
            ((refs // HOUR_MS) % 24).astype(np.float64),
            ((refs // DAY_MS + 3) % 7).astype(np.float64),  # 1970-01-01 was a Thursday; Monday is 0
        ]
        if market == "futures":
            cols += _funding(funding, refs)
    x = np.stack(cols, axis=1).astype(np.float32)
    x[~np.isfinite(x)] = np.nan
    return Rows(
        refs=refs,
        x=x,
        sigma={k: c.vols[s.half_life_hours][at] * np.sqrt(s.hours) for k, s in SPECS.items()},
        close=np.exp(logc),
    )


def outcomes(h1: Bars, refs: I64, horizon: Horizon) -> F64:
    """What happened: the log return from each reference time to the end of the horizon. NaN when a candle at
    either end is missing or has not closed yet."""
    h = Hours.from_bars(h1)
    start, end = h.index_of(refs), h.index_of(refs + horizon.spec.hours * HOUR_MS)
    out = np.full(len(refs), np.nan)
    ok = (start >= 0) & (end >= 0)
    out[ok] = np.log(h.close[end[ok]] / h.close[start[ok]])
    return out
