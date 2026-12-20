"""Multi-timeframe candle processor (pure, no I/O).

Input: a stream of native Binance 1m klines (closed and forming) per symbol.
Output: closed 1m candles, closed higher-timeframe candles aggregated from complete runs of closed
1m candles, and forming candles for every timeframe.

Guarantees:
  * idempotent: a closed 1m candle at or before the last processed one is ignored (duplicate);
  * gap-aware: a closed or forming 1m candle that skips minutes is *not* applied; the caller is told
    which minutes are missing so it can fetch them over REST and feed them in order (or, if Binance
    has no data for those minutes, call :meth:`accept_gap`);
  * a higher-timeframe candle is emitted only when every constituent 1m candle was seen; otherwise
    the bucket is reported in ``needs_native`` so the caller fetches Binance's own closed kline;
  * forming candles are never mixed into closed output.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from valtrixo.core.models import Candle, CandleSource
from valtrixo.core.timeframes import MINUTE_MS, Timeframe
from valtrixo.market.validation import Gap

ZERO = Decimal(0)


@dataclass(slots=True)
class _Bucket:
    timeframe: Timeframe
    start: int
    next_expected: int  # open time of the next 1m candle needed for a contiguous bucket
    broken: bool = False
    base_count: int = 0  # number of 1m candles covered
    open: Decimal = ZERO
    high: Decimal = ZERO
    low: Decimal = ZERO
    close: Decimal = ZERO
    volume: Decimal = ZERO
    quote_volume: Decimal = ZERO
    trades: int = 0
    taker_buy_base: Decimal = ZERO
    taker_buy_quote: Decimal = ZERO

    def add(self, c: Candle) -> None:
        if c.open_time != self.next_expected:
            self.broken = True
        if self.base_count == 0:
            self.open, self.high, self.low = c.open, c.high, c.low
        else:
            self.high = max(self.high, c.high)
            self.low = min(self.low, c.low)
        self.close = c.close
        self.volume += c.volume
        self.quote_volume += c.quote_volume
        self.trades += c.trades
        self.taker_buy_base += c.taker_buy_base
        self.taker_buy_quote += c.taker_buy_quote
        self.base_count += c.timeframe.base_candles
        self.next_expected = c.open_time + c.timeframe.milliseconds

    @property
    def complete(self) -> bool:
        return not self.broken and self.base_count == self.timeframe.base_candles

    def to_candle(self, symbol: str, closed: bool) -> Candle:
        return Candle(
            symbol=symbol,
            timeframe=self.timeframe,
            open_time=self.start,
            close_time=self.timeframe.close_time(self.start),
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            quote_volume=self.quote_volume,
            trades=self.trades,
            taker_buy_base=self.taker_buy_base,
            taker_buy_quote=self.taker_buy_quote,
            is_closed=closed,
            source=CandleSource.AGGREGATED,
        )

    def merged_with_forming(self, symbol: str, f: Candle) -> Candle:
        """A forming candle for this bucket: closed 1m candles so far plus the forming 1m candle."""
        if self.base_count == 0:
            o, h, lo = f.open, f.high, f.low
        else:
            o, h, lo = self.open, max(self.high, f.high), min(self.low, f.low)
        return Candle(
            symbol=symbol,
            timeframe=self.timeframe,
            open_time=self.start,
            close_time=self.timeframe.close_time(self.start),
            open=o,
            high=h,
            low=lo,
            close=f.close,
            volume=self.volume + f.volume,
            quote_volume=self.quote_volume + f.quote_volume,
            trades=self.trades + f.trades,
            taker_buy_base=self.taker_buy_base + f.taker_buy_base,
            taker_buy_quote=self.taker_buy_quote + f.taker_buy_quote,
            is_closed=False,
            source=CandleSource.AGGREGATED,
        )


@dataclass(slots=True)
class IngestResult:
    closed: list[Candle] = field(default_factory=list)  # closed 1m + complete higher-timeframe candles
    forming: list[Candle] = field(default_factory=list)  # forming candles, one per timeframe
    needs_native: list[tuple[Timeframe, int]] = field(default_factory=list)  # (tf, open_time) to fetch
    duplicate: bool = False
    gap: Gap | None = None  # set when the candle was NOT applied because earlier minutes are missing


@dataclass(slots=True)
class _SymbolState:
    last_closed_1m: int | None = None
    buckets: dict[Timeframe, _Bucket] = field(default_factory=dict)
    partial_buckets: set[Timeframe] = field(default_factory=set)  # forming view known to be incomplete


class CandleAggregator:
    def __init__(self, timeframes: Iterable[Timeframe]) -> None:
        tfs = sorted(set(timeframes), key=lambda t: t.milliseconds)
        if not tfs or tfs[0] is not Timeframe.M1:
            raise ValueError("timeframes must include 1m")
        self.higher: list[Timeframe] = tfs[1:]
        self._state: dict[str, _SymbolState] = {}

    # ------------------------------------------------------------------ state
    def _s(self, symbol: str) -> _SymbolState:
        return self._state.setdefault(symbol, _SymbolState())

    def last_closed_1m(self, symbol: str) -> int | None:
        return self._s(symbol).last_closed_1m

    def symbols(self) -> list[str]:
        return list(self._state)

    def drop_symbol(self, symbol: str) -> None:
        self._state.pop(symbol, None)

    def seed(self, symbol: str, last_closed_1m: int, history: Sequence[Candle]) -> list[Timeframe]:
        """Initialise ``symbol`` after a REST backfill.

        ``last_closed_1m`` is the open time of the newest closed 1m candle already persisted.
        ``history`` holds closed candles of any configured timeframe; for each higher timeframe the
        current bucket is rebuilt from the largest closed candles that tile
        ``[bucket_start, last_closed_1m + 1m)`` exactly. Returns the timeframes whose current bucket
        could not be tiled completely (their aggregate will be fetched natively at close).
        """
        state = _SymbolState(last_closed_1m=last_closed_1m)
        index: dict[tuple[Timeframe, int], Candle] = {
            (c.timeframe, c.open_time): c for c in history if c.symbol == symbol and c.is_closed
        }
        covered_end = last_closed_1m + MINUTE_MS
        incomplete: list[Timeframe] = []
        for tf in self.higher:
            start = tf.bucket_start(last_closed_1m)
            bucket = _Bucket(tf, start, start)
            if tf.bucket_start(covered_end) != start:
                # last_closed_1m was the final minute of the bucket: the next minute opens a new one.
                start = covered_end
                bucket = _Bucket(tf, start, start)
            else:
                smaller = [t for t in [Timeframe.M1, *self.higher] if t.milliseconds < tf.milliseconds]
                cursor = start
                while cursor < covered_end:
                    piece = None
                    for small in reversed(smaller):  # largest first
                        if small.is_aligned(cursor) and cursor + small.milliseconds <= covered_end:
                            piece = index.get((small, cursor))
                            if piece is not None:
                                break
                    if piece is None:
                        bucket.broken = True
                        break
                    bucket.add(piece)
                    cursor += piece.timeframe.milliseconds
            if bucket.broken:
                incomplete.append(tf)
                state.partial_buckets.add(tf)
            state.buckets[tf] = bucket
        self._state[symbol] = state
        return incomplete

    def accept_gap(self, symbol: str, gap: Gap) -> list[tuple[Timeframe, int]]:
        """Advance past minutes Binance has no data for. Affected buckets will be fetched natively."""
        state = self._s(symbol)
        needs: list[tuple[Timeframe, int]] = []
        resume = gap.last_missing + MINUTE_MS  # first minute after the gap
        for tf in self.higher:
            start = tf.bucket_start(gap.first_missing)
            while tf.close_time(start) < resume:  # bucket closes inside the gap: fetch it natively
                needs.append((tf, start))
                start = tf.next_open(start)
            bucket = state.buckets.get(tf)
            if bucket is not None and bucket.start != start:
                del state.buckets[tf]
                bucket = None
            if start != resume:  # the bucket that is still open after the gap lost some minutes
                if bucket is None:
                    bucket = _Bucket(tf, start, start)
                    state.buckets[tf] = bucket
                bucket.broken = True
                state.partial_buckets.add(tf)
            else:
                state.partial_buckets.discard(tf)
        state.last_closed_1m = max(state.last_closed_1m or gap.last_missing, gap.last_missing)
        return needs

    # ------------------------------------------------------------------ ingest
    def ingest(self, c: Candle) -> IngestResult:
        if c.timeframe is not Timeframe.M1:
            raise ValueError("the aggregator ingests 1m candles only")
        state = self._s(c.symbol)
        last = state.last_closed_1m
        result = IngestResult()

        if last is not None and c.open_time <= last:
            result.duplicate = True
            return result
        if last is not None and c.open_time > last + MINUTE_MS:
            first_missing = last + MINUTE_MS
            last_missing = c.open_time - MINUTE_MS
            result.gap = Gap(first_missing, last_missing, (last_missing - first_missing) // MINUTE_MS + 1)
            return result

        if not c.is_closed:
            result.forming.append(c)
            for tf in self.higher:
                bucket = self._bucket_for(state, tf, c.open_time)
                result.forming.append(bucket.merged_with_forming(c.symbol, c))
            return result

        # Closed 1m candle, contiguous with the previous one (or the very first for this symbol).
        result.closed.append(c)
        for tf in self.higher:
            bucket = self._bucket_for(state, tf, c.open_time)
            bucket.add(c)
            if c.close_time == tf.close_time(bucket.start):
                if bucket.complete:
                    result.closed.append(bucket.to_candle(c.symbol, closed=True))
                else:
                    result.needs_native.append((tf, bucket.start))
                del state.buckets[tf]
                state.partial_buckets.discard(tf)
        state.last_closed_1m = c.open_time
        return result

    def is_partial(self, symbol: str, timeframe: Timeframe) -> bool:
        """True when the forming candle for ``timeframe`` is missing earlier constituents."""
        return timeframe in self._s(symbol).partial_buckets

    @staticmethod
    def _bucket_for(state: _SymbolState, tf: Timeframe, open_time: int) -> _Bucket:
        start = tf.bucket_start(open_time)
        bucket = state.buckets.get(tf)
        if bucket is None or bucket.start != start:
            # A fresh bucket that does not start at its first minute is incomplete by construction.
            bucket = _Bucket(tf, start, start)
            if open_time != start:
                bucket.broken = True
                state.partial_buckets.add(tf)
            state.buckets[tf] = bucket
        return bucket
