"""Spot portfolio: transactions the owner records, replayed into holdings, average cost, P/L and the USDT
balance. Only these endpoints write portfolio data (signals never do), and every change is audited."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from valtrixo.api.deps import ReadRole, SessionDep, WriteRole
from valtrixo.api.links import check_link
from valtrixo.api.schemas_portfolio import (
    AssetDetailOut,
    AssetPatch,
    AuditOut,
    FundamentalsOut,
    HoldingOut,
    MarketOut,
    OutlookOut,
    OverviewOut,
    PortfolioWarning,
    RangeOut,
    ReverseIn,
    TransactionIn,
    TransactionListOut,
    TransactionOut,
)
from valtrixo.core.timeframes import ms_to_datetime
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import portfolio_repo as prepo
from valtrixo.db.models import ModeTrade, PortfolioAsset, PortfolioTransaction, PortfolioTransactionAudit
from valtrixo.decision import outlook as ol
from valtrixo.portfolio.ledger import QUOTE, Kind, LedgerError, LedgerState, Tx, ValuedHolding, replay, value
from valtrixo.portfolio.lots import split
from valtrixo.portfolio.prices import PriceSource, PriceUnavailableError, UnknownSymbolError

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])
FUTURE_TOLERANCE = timedelta(minutes=5)
FEE_PLACES = Decimal("1e-8")


def _price_source(request: Request) -> PriceSource:
    source: PriceSource = request.app.state.prices
    return source


PricesDep = Annotated[PriceSource, Depends(_price_source)]


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _fmt(d: Decimal) -> str:
    return format(d.quantize(Decimal("0.01")), ",f").replace(",", "_").replace(".", ",").replace("_", ".")


def _tx_out(
    row: PortfolioTransaction,
    audit: list[PortfolioTransactionAudit] | None = None,
    modes: dict[int, ModeTrade] | None = None,
) -> TransactionOut:
    out = TransactionOut.model_validate(row)
    out.total = row.quantity * row.price if row.price is not None else None
    out.audit = [AuditOut.model_validate(a) for a in audit or []]
    followed = (modes or {}).get(row.mode_trade_id or 0)
    out.follows = followed.mode if followed is not None else None
    return out


# ------------------------------------------------------------------------------------------ checks
def _check_time(when: datetime) -> None:
    if when > _now() + FUTURE_TOLERANCE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Waktu transaksi tidak boleh di masa depan.")


async def _check_pair(prices: PriceSource, asset: str) -> None:
    if await prices.exists(f"{asset}{QUOTE}") is False:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{asset}{QUOTE} tidak ada di Binance Spot.")


async def _fee_value(body: TransactionIn, prices: PriceSource) -> tuple[Decimal | None, str | None]:
    """The fee's USDT value and where it came from."""
    if body.fee == 0 or body.fee_asset is None:
        return None, None
    if body.fee_asset == QUOTE:
        return body.fee, "usdt"
    if body.fee_asset == body.asset and body.price is not None:
        return body.fee * body.price, "coin"
    if body.fee_usdt is not None:
        return body.fee_usdt, "manual"
    pair = f"{body.fee_asset}{QUOTE}"
    manual = "isi nilai fee dalam USDT secara manual."
    try:
        price = await prices.at(pair, body.executed_at)
    except UnknownSymbolError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"{pair} tidak ada di Binance Spot; {manual}"
        ) from exc
    except PriceUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Harga {body.fee_asset} saat transaksi tidak bisa diambil dari Binance sekarang; coba lagi atau "
            f"{manual}",
        ) from exc
    if price is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Binance tidak punya harga {pair} pada menit itu; {manual}"
        )
    return (body.fee * price).quantize(FEE_PLACES), "auto"


def _check_ledger(txs: list[tuple[Tx, int | None]], prefix: str = "") -> None:
    try:
        replay(tx for tx, _link in txs)
        split(txs)  # a sale closes no more than was bought for its signal
    except LedgerError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{prefix}{exc}") from exc


async def _modes(session: SessionDep, rows: list[PortfolioTransaction]) -> dict[int, ModeTrade]:
    return await mrepo.by_id(session, {r.mode_trade_id for r in rows if r.mode_trade_id})


async def _check_follows(session: SessionDep, body: TransactionIn) -> None:
    if body.mode_trade_id is not None:
        await check_link(
            session, body.mode_trade_id, f"{body.asset}{QUOTE}", "spot", "long", body.executed_at
        )


def _candidate(body: TransactionIn, fee_usdt: Decimal | None, tx_id: int | None) -> Tx:
    return Tx(
        id=tx_id,
        kind=Kind(body.kind),
        asset=body.asset,
        quantity=body.quantity,
        executed_at=body.executed_at,
        price=body.price,
        fee=body.fee,
        fee_asset=body.fee_asset,
        fee_usdt=fee_usdt,
    )


def _assign(
    row: PortfolioTransaction, body: TransactionIn, fee_usdt: Decimal | None, source: str | None
) -> None:
    row.kind = body.kind
    row.asset = body.asset
    row.quantity = body.quantity
    row.price = body.price
    row.fee = body.fee
    row.fee_asset = body.fee_asset
    row.fee_usdt = fee_usdt
    row.fee_usdt_source = source
    row.executed_at = body.executed_at
    row.note = body.note.strip() if body.note and body.note.strip() else None
    row.mode_trade_id = body.mode_trade_id


# ------------------------------------------------------------------------------------------- writes
@router.post("/transactions", response_model=TransactionOut, status_code=status.HTTP_201_CREATED)
async def create_transaction(
    body: TransactionIn, session: SessionDep, prices: PricesDep, _: WriteRole
) -> TransactionOut:
    """Record a transaction. Refused (409) when it would sell more than was held at that moment."""
    _check_time(body.executed_at)
    if body.kind in ("BUY", "SELL"):
        await _check_pair(prices, body.asset)
    await _check_follows(session, body)
    fee_usdt, source = await _fee_value(body, prices)
    await prepo.lock_for_write(session)
    existing = [(prepo.to_tx(r), r.mode_trade_id) for r in await prepo.active_transactions(session)]
    _check_ledger([*existing, (_candidate(body, fee_usdt, None), body.mode_trade_id)])
    row = PortfolioTransaction()
    _assign(row, body, fee_usdt, source)
    session.add(row)
    await session.flush()
    if body.kind == "BUY":
        await prepo.ensure_asset(session, body.asset)
    await prepo.add_audit(session, row, "create", None)
    await session.commit()
    await session.refresh(row)
    audit = await prepo.audit_for(session, [row.id])
    return _tx_out(row, audit.get(row.id), await _modes(session, [row]))


@router.put("/transactions/{tx_id}", response_model=TransactionOut)
async def edit_transaction(
    tx_id: int, body: TransactionIn, session: SessionDep, prices: PricesDep, _: WriteRole
) -> TransactionOut:
    """Replace a transaction's fields. Every later transaction is recomputed; refused (409) when that would
    make a later sale larger than the holding. The previous values stay in the audit history."""
    _check_time(body.executed_at)
    current = await prepo.get_transaction(session, tx_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transaksi tidak ditemukan")
    if body.kind in ("BUY", "SELL") and body.asset != current.asset:
        await _check_pair(prices, body.asset)
    await _check_follows(session, body)
    fee_usdt, source = await _fee_value(body, prices)
    await prepo.lock_for_write(session)
    row = await prepo.get_transaction(session, tx_id, for_update=True)
    assert row is not None
    await session.refresh(row)
    if row.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "Transaksi yang sudah dibatalkan tidak bisa diedit.")
    rows = await prepo.active_transactions(session)
    others = [(prepo.to_tx(r), r.mode_trade_id) for r in rows if r.id != tx_id]
    _check_ledger([*others, (_candidate(body, fee_usdt, tx_id), body.mode_trade_id)])
    before = prepo.snapshot(row)
    _assign(row, body, fee_usdt, source)
    await session.flush()
    if prepo.snapshot(row) != before:
        if body.kind == "BUY":
            await prepo.ensure_asset(session, body.asset)
        await prepo.add_audit(session, row, "edit", before)
    await session.commit()
    await session.refresh(row)
    audit = await prepo.audit_for(session, [row.id])
    return _tx_out(row, audit.get(row.id), await _modes(session, [row]))


@router.post("/transactions/{tx_id}/reverse", response_model=TransactionOut)
async def reverse_transaction(
    tx_id: int, body: ReverseIn, session: SessionDep, _: WriteRole
) -> TransactionOut:
    """Cancel a transaction. It stays in the history, marked reversed; refused (409) when a later sale
    depends on it."""
    await prepo.lock_for_write(session)
    row = await prepo.get_transaction(session, tx_id, for_update=True)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transaksi tidak ditemukan")
    await session.refresh(row)
    if row.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "Transaksi ini sudah dibatalkan.")
    rows = await prepo.active_transactions(session)
    others = [(prepo.to_tx(r), r.mode_trade_id) for r in rows if r.id != tx_id]
    _check_ledger(others, "Transaksi ini tidak bisa dibatalkan: ")
    before = prepo.snapshot(row)
    reason = body.reason.strip() if body.reason and body.reason.strip() else None
    row.status = "reversed"
    row.reversed_at = _now()
    row.reverse_reason = reason
    await session.flush()
    await prepo.add_audit(session, row, "reverse", before, reason)
    await session.commit()
    await session.refresh(row)
    audit = await prepo.audit_for(session, [row.id])
    return _tx_out(row, audit.get(row.id), await _modes(session, [row]))


@router.patch("/assets/{asset}", response_model=AssetDetailOut)
async def patch_asset(
    asset: str, body: AssetPatch, session: SessionDep, prices: PricesDep, _: WriteRole
) -> AssetDetailOut:
    """Turn tracking off (no more personal HOLD/SELL advice; history stays) or on, say what the coin is held
    for, and keep a note or an invalidation price. The advice follows with the next 15m candle."""
    row = await session.get(PortfolioAsset, asset.upper())
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "aset ini belum ada di portfolio")
    if body.tracked is not None and body.tracked != row.tracked:
        row.tracked = body.tracked
        row.tracked_changed_at = _now()
    if body.note is not None:
        row.note = body.note.strip() or None
    if body.clear_invalidation:
        row.invalidation_price = None
    elif body.invalidation_price is not None:
        row.invalidation_price = body.invalidation_price
    if body.purpose is not None:
        row.purpose = body.purpose
    await session.commit()
    return await asset_detail(asset, session, prices, _)


# -------------------------------------------------------------------------------------------- reads
@router.get("/transactions", response_model=TransactionListOut)
async def list_transactions(
    session: SessionDep,
    _: ReadRole,
    asset: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9]{1,20}$")] = None,
    include_reversed: bool = True,
    limit: Annotated[int, Query(ge=1, le=1000)] = 300,
) -> TransactionListOut:
    rows = await prepo.list_transactions(
        session, asset=asset.upper() if asset else None, include_reversed=include_reversed, limit=limit
    )
    audit = await prepo.audit_for(session, [r.id for r in rows])
    modes = await _modes(session, rows)
    return TransactionListOut(transactions=[_tx_out(r, audit.get(r.id), modes) for r in rows])


@router.get("/transactions/{tx_id}", response_model=TransactionOut)
async def get_transaction(tx_id: int, session: SessionDep, _: ReadRole) -> TransactionOut:
    row = await prepo.get_transaction(session, tx_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transaksi tidak ditemukan")
    audit = await prepo.audit_for(session, [row.id])
    return _tx_out(row, audit.get(row.id), await _modes(session, [row]))


async def _state(session: SessionDep) -> LedgerState:
    return replay([prepo.to_tx(r) for r in await prepo.active_transactions(session)], strict=False)


async def _market_prices(
    session: SessionDep, prices: PriceSource, assets: list[str]
) -> tuple[dict[str, Decimal], dict[str, tuple[str, datetime]], bool]:
    """Latest price per held coin: Binance first, the newest stored candle when Binance cannot be asked or
    does not list the pair. Returns prices, their source and time, and whether Binance answered."""
    symbols = [f"{a}{QUOTE}" for a in assets]
    out: dict[str, Decimal] = {}
    meta: dict[str, tuple[str, datetime]] = {}
    reached = True
    try:
        live = await prices.current(symbols)
    except PriceUnavailableError:
        live, reached = {}, False
    now = _now()
    for a in assets:
        p = live.get(f"{a}{QUOTE}")
        if p is not None:
            out[a], meta[a] = p, ("binance", now)
    missing = [f"{a}{QUOTE}" for a in assets if a not in out]
    for sym, (close, at) in (await prepo.latest_closes(session, missing)).items():
        a = sym.removesuffix(QUOTE)
        out[a], meta[a] = close, ("stored", at)
    return out, meta, reached


def _holding_out(
    v: ValuedHolding, row: PortfolioAsset | None, meta: dict[str, tuple[str, datetime]]
) -> HoldingOut:
    src = meta.get(v.asset) if v.price is not None else None
    return HoldingOut(
        asset=v.asset,
        tracked=row.tracked if row is not None else True,
        quantity=v.quantity,
        avg_cost=v.avg_cost,
        cost=v.cost,
        price=v.price,
        price_source="binance" if src and src[0] == "binance" else "stored" if src else None,
        price_at=src[1] if src else None,
        market_value=v.market_value,
        unrealized_pnl=v.unrealized_pnl,
        unrealized_pct=v.unrealized_pct,
        realized_pnl=v.realized_pnl,
        fees_usdt=v.fees_usdt,
        allocation_pct=v.allocation_pct,
        buys=v.buys,
        sells=v.sells,
        first_at=v.first_at,
        last_at=v.last_at,
        note=row.note if row is not None else None,
        invalidation_price=row.invalidation_price if row is not None else None,
        purpose=row.purpose if row is not None else None,
    )


@router.get("/overview", response_model=OverviewOut)
async def overview(session: SessionDep, prices: PricesDep, _: ReadRole) -> OverviewOut:
    """Holdings at average cost and market value, realized and unrealized P/L, the capital still invested
    and the USDT balance, each reported on its own."""
    state = await _state(session)
    held = sorted(a for a, h in state.holdings.items() if h.quantity > 0)
    price_map, meta, reached = await _market_prices(session, prices, held)
    v = value(state, price_map)
    rows = await prepo.assets(session)
    warnings: list[PortfolioWarning] = [
        PortfolioWarning(level="warning", message=f"Transaksi #{e.tx.id} dilewati: {e}")
        for e in state.skipped
    ]
    if v.usdt_balance < 0:
        warnings.append(
            PortfolioWarning(
                level="warning",
                message=f"Saldo USDT negatif ({_fmt(v.usdt_balance)}). Catat deposit USDT yang terlewat.",
            )
        )
    if v.missing_prices:
        warnings.append(
            PortfolioWarning(
                level="warning",
                message="Belum ada harga untuk " + ", ".join(v.missing_prices) + "; nilainya belum dihitung.",
            )
        )
    stored = sorted(a for a, (src, _at) in meta.items() if src == "stored")
    if stored:
        why = "Binance tidak bisa dihubungi" if not reached else "Binance tidak memberi harga"
        warnings.append(
            PortfolioWarning(
                level="info",
                message=f"{why}; harga {', '.join(stored)} diambil dari candle terakhir yang tersimpan.",
            )
        )
    return OverviewOut(
        as_of=_now(),
        invested=v.invested,
        market_value=v.market_value,
        usdt_balance=v.usdt_balance,
        total_value=v.total_value,
        realized_pnl=v.realized_pnl,
        unrealized_pnl=v.unrealized_pnl,
        unrealized_pct=v.unrealized_pct,
        fees_usdt=v.fees_usdt,
        deposited=v.deposited,
        withdrawn=v.withdrawn,
        usdt_allocation_pct=v.usdt_allocation_pct,
        complete=v.complete,
        holdings=[_holding_out(h, rows.get(h.asset), meta) for h in v.holdings],
        closed=[_holding_out(h, rows.get(h.asset), meta) for h in v.closed],
        warnings=warnings,
    )


@router.get("/assets/{asset}", response_model=AssetDetailOut)
async def asset_detail(asset: str, session: SessionDep, prices: PricesDep, _: ReadRole) -> AssetDetailOut:
    """One coin: its holding and every transaction that changed it (fees paid in it included)."""
    asset = asset.upper()
    state = await _state(session)
    if asset not in state.holdings:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "aset ini belum ada di portfolio")
    held = sorted(a for a, h in state.holdings.items() if h.quantity > 0)
    price_map, meta, _reached = await _market_prices(session, prices, held)
    v = value(state, price_map)  # all holdings, so the allocation is of the whole portfolio
    valued = next(h for h in [*v.holdings, *v.closed] if h.asset == asset)
    row = await session.get(PortfolioAsset, asset)
    txs = await prepo.list_transactions(
        session, asset=asset, include_reversed=True, limit=1000, with_fees=True
    )
    audit = await prepo.audit_for(session, [t.id for t in txs])
    modes = await _modes(session, txs)
    return AssetDetailOut(
        holding=_holding_out(valued, row, meta),
        transactions=[_tx_out(t, audit.get(t.id), modes) for t in txs],
    )


@router.get("/assets/{asset}/outlook", response_model=OutlookOut)
async def asset_outlook(asset: str, session: SessionDep, _: ReadRole) -> OutlookOut:
    """The market, price ranges for the coming months, and the fundamentals of a coin."""
    asset = asset.upper()
    if await session.get(PortfolioAsset, asset) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "aset ini belum ada di portfolio")
    now = int(_now().timestamp() * 1000)
    report = await ol.test_report(session)
    m = await ol.market(session, now)
    c = await ol.coin(session, asset, now, report)
    return OutlookOut(
        asset=asset,
        price=c.price,
        volatility_pct=c.volatility_pct,
        market=MarketOut(
            kind=m.kind,
            hold=m.hold,
            since=ms_to_datetime(m.since),
            distance_pct=m.distance_pct,
            mvrv=m.mvrv,
        )
        if m is not None
        else None,
        ranges=[RangeOut(days=r.days, low=r.low, high=r.high, inside=r.inside) for r in c.ranges],
        fundamentals=FundamentalsOut.model_validate(c.fundamentals) if c.fundamentals else None,
        test=report,
    )
