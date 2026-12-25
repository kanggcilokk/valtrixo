"""One line per category for the Monday recap. The only place outside the tracker's process that reads the
categories, and it reads only; an error here leaves the line out and the recap as it was."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.db import category_repo as crepo

log = logging.getLogger("valtrixo.categories.recap")


async def lines(session: AsyncSession, start: datetime, end: datetime) -> list[str]:
    """What was found in the week; nothing while the categories are switched off."""
    try:
        async with session.begin_nested():
            if not await crepo.migrated(session):
                return []
            found = {r["category"]: r for r in await crepo.counts(session, start, end)}
    except Exception:
        log.exception("categories.recap_failed")
        return []
    if not found:
        return []
    out = []
    for key, name in (("high", "HIGH CONVICTION"), ("opportunity", "OPPORTUNITY")):
        r = found.get(key)
        told = f", {r['told']} dikirim terpisah dari PAPER" if r is not None and r["told"] else ""
        out.append(f"{name}: {r['found'] if r is not None else 0}{told}.")
    out.append(
        f"Ditolak: {found['rejected']['found'] if 'rejected' in found else 0}, hasilnya tetap diikuti."
    )
    return out
