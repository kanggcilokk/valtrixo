"""Dynamic scanning universe: the top-N eligible Binance Spot USDT pairs ranked by 24h quote volume, plus the
pairs of coins the owner holds (watched, but not ranked: they get no new BUY signals from being held)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, MutableMapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from valtrixo.core.logging import ctx
from valtrixo.core.models import BookTicker, SymbolInfo, Ticker24h
from valtrixo.core.timeframes import DAY_MS
from valtrixo.market.binance_rest import BinanceRequestError, BinanceRestClient

log = logging.getLogger(__name__)


class ExclusionReason(StrEnum):
    WRONG_QUOTE = "wrong_quote_asset"
    INACTIVE = "inactive"
    STABLECOIN = "stablecoin_pair"
    MANUAL = "manual_exclusion"
    NO_TICKER = "no_ticker"
    LOW_LIQUIDITY = "insufficient_liquidity"
    NO_BOOK = "no_order_book"
    WIDE_SPREAD = "spread_too_wide"
    INSUFFICIENT_HISTORY = "insufficient_history"
    BELOW_RANK_CUTOFF = "below_rank_cutoff"


@dataclass(frozen=True, slots=True)
class UniverseParams:
    quote_asset: str
    size: int
    min_quote_volume: Decimal
    max_spread_bps: Decimal
    min_history_days: int
    excluded_base_assets: frozenset[str]
    excluded_symbols: frozenset[str]
    held_symbols: frozenset[str] = frozenset()  # portfolio coins, always watched while they trade


@dataclass(frozen=True, slots=True)
class Candidate:
    info: SymbolInfo
    quote_volume: Decimal
    last_price: Decimal
    price_change_percent: Decimal
    spread_bps: Decimal
    listed_since_ms: int | None = None

    @property
    def symbol(self) -> str:
        return self.info.symbol


@dataclass(slots=True)
class UniverseSelection:
    selected: list[Candidate] = field(default_factory=list)  # ranked, rank 1 = most liquid
    held: list[str] = field(default_factory=list)  # portfolio pairs outside the ranked selection
    excluded: dict[str, ExclusionReason] = field(default_factory=dict)
    weight_limit_per_minute: int | None = None
    market_symbols: list[SymbolInfo] = field(default_factory=list)  # every symbol quoted in the quote asset

    @property
    def ranked_symbols(self) -> list[str]:
        return [c.symbol for c in self.selected]

    @property
    def symbols(self) -> list[str]:
        """Every pair to stream and store: the ranked selection, then held pairs outside it."""
        return self.ranked_symbols + self.held


def prefilter(
    symbols: Iterable[SymbolInfo],
    tickers: Iterable[Ticker24h],
    books: Iterable[BookTicker],
    params: UniverseParams,
) -> tuple[list[Candidate], dict[str, ExclusionReason]]:
    """Apply every filter that needs no extra request. Returns candidates ranked by quote volume."""
    tick = {t.symbol: t for t in tickers}
    book = {b.symbol: b for b in books}
    excluded: dict[str, ExclusionReason] = {}
    candidates: list[Candidate] = []
    for s in symbols:
        if s.quote_asset != params.quote_asset:
            continue  # not part of this market at all; not worth recording
        if s.status != "TRADING" or not s.is_spot_trading_allowed:
            excluded[s.symbol] = ExclusionReason.INACTIVE
            continue
        if s.base_asset.upper() in params.excluded_base_assets:
            excluded[s.symbol] = ExclusionReason.STABLECOIN
            continue
        if s.symbol in params.excluded_symbols:
            excluded[s.symbol] = ExclusionReason.MANUAL
            continue
        t = tick.get(s.symbol)
        if t is None:
            excluded[s.symbol] = ExclusionReason.NO_TICKER
            continue
        if t.quote_volume < params.min_quote_volume:
            excluded[s.symbol] = ExclusionReason.LOW_LIQUIDITY
            continue
        b = book.get(s.symbol)
        spread = b.spread_bps if b is not None else None
        if spread is None:
            excluded[s.symbol] = ExclusionReason.NO_BOOK
            continue
        if spread > params.max_spread_bps:
            excluded[s.symbol] = ExclusionReason.WIDE_SPREAD
            continue
        candidates.append(Candidate(s, t.quote_volume, t.last_price, t.price_change_percent, spread))
    candidates.sort(key=lambda c: (-c.quote_volume, c.symbol))
    return candidates, excluded


async def build_universe(
    client: BinanceRestClient,
    params: UniverseParams,
    listing_cache: MutableMapping[str, int | None],
    now_ms: int,
) -> UniverseSelection:
    """Fetch exchange state and select the universe.

    ``listing_cache`` maps symbol -> first daily kline open time and is updated in place so that the
    history check costs one request per symbol for the lifetime of the cache (persist it in ``assets``).
    """
    symbols, weight_limit = await client.exchange_info()
    tickers = await client.tickers_24h()
    books = await client.book_tickers()
    ranked, excluded = prefilter(symbols, tickers, books, params)

    selection = UniverseSelection(
        excluded=excluded,
        weight_limit_per_minute=weight_limit,
        market_symbols=[s for s in symbols if s.quote_asset == params.quote_asset],
    )
    min_age_ms = params.min_history_days * DAY_MS
    for cand in ranked:
        if len(selection.selected) >= params.size:
            selection.excluded[cand.symbol] = ExclusionReason.BELOW_RANK_CUTOFF
            continue
        if cand.symbol not in listing_cache or listing_cache[cand.symbol] is None:
            try:
                listing_cache[cand.symbol] = await client.first_daily_open_time(cand.symbol)
            except BinanceRequestError as exc:
                log.warning("universe.listing_lookup_failed", extra=ctx(symbol=cand.symbol, error=str(exc)))
                listing_cache[cand.symbol] = None
        listed = listing_cache[cand.symbol]
        if listed is None or now_ms - listed < min_age_ms:
            selection.excluded[cand.symbol] = ExclusionReason.INSUFFICIENT_HISTORY
            continue
        selection.selected.append(
            Candidate(
                cand.info,
                cand.quote_volume,
                cand.last_price,
                cand.price_change_percent,
                cand.spread_bps,
                listed,
            )
        )
    ranked_now = set(selection.ranked_symbols)
    selection.held = sorted(
        s.symbol
        for s in selection.market_symbols
        if s.symbol in params.held_symbols
        and s.symbol not in ranked_now
        and s.status == "TRADING"
        and s.is_spot_trading_allowed
    )
    log.info(
        "universe.built",
        extra=ctx(
            selected=len(selection.selected),
            held=len(selection.held),
            candidates=len(ranked),
            excluded=len(selection.excluded),
        ),
    )
    return selection
