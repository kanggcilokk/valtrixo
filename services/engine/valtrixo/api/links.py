"""Checks for "this trade follows that signal", shared by the portfolio and the journal."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db.models import ModeTrade
from valtrixo.decision.modes import TRIALS

EARLY = timedelta(minutes=15)  # clocks differ a little, and a signal is timed by its candle


async def check_link(
    session: AsyncSession, trade_id: int, symbol: str, market: str, side: str, at: datetime
) -> ModeTrade:
    """The signal, when a trade in ``symbol`` at ``at`` can have followed it."""

    def refuse(why: str) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, why)

    signal = await session.get(ModeTrade, trade_id)
    if signal is None:
        raise refuse("sinyal itu tidak ada")
    if (signal.symbol, signal.market, signal.side) != (symbol, market, side):
        where = "Spot" if signal.market == "spot" else f"Futures {signal.side.upper()}"
        raise refuse(f"sinyal itu untuk {signal.symbol} {where}, bukan untuk trade ini")
    if signal.mode in TRIALS:
        raise refuse("itu dari uji tanpa filter BTC, bukan sinyal buat diikuti")
    if at < signal.signal_at - EARLY:
        raise refuse("waktu trade ini sebelum sinyalnya keluar, jadi tidak mungkin mengikutinya")
    return signal
