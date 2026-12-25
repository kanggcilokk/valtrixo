"""What the categories would do now and what they did, for the API and for the terminal (read-only).

python -m valtrixo.categories.status                # now, and the last seven days
python -m valtrixo.categories.status --preview 14   # what would have been a category in the last 14 days
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.alerts import layout
from valtrixo.categories import messages as say
from valtrixo.categories import rules as cr
from valtrixo.categories.service import RECENT, Permits, name_of, permits_by_key, proofs
from valtrixo.core.config import Settings, get_settings
from valtrixo.db import category_repo as crepo
from valtrixo.db import decision_repo as drepo
from valtrixo.db.models import Opportunity
from valtrixo.db.session import create_engine, session_factory
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision.paper_service import NAMES as MODE_NAMES
from valtrixo.decision.regimes import NAMES as APART_NAMES
from valtrixo.signals.strategies import any_strategy

SHOWN = 20
ENOUGH = 30  # finished ones before an average says anything
QUIET = timedelta(hours=3)  # the tracker looks every hour


def label(key: str) -> str:
    """The name of a row of the regime test."""
    if key.startswith("mode:"):
        mode = key.removeprefix("mode:")
        return MODE_NAMES.get(mode) or APART_NAMES.get(mode, mode)
    try:
        return any_strategy(key).spec.name
    except KeyError:
        return key


def allowed(permits: Permits, market: str, trend: str, volatility: str) -> list[cr.Proof]:
    """What the evidence allows a category in this market, the best first. A mode's own conditions come on
    top."""
    apart = {mo.row_key(m) for m in mo.MODES if m.apart}
    found = [
        cr.prove(key, cells, trend, volatility)
        for (m, key), cells in permits.items()
        if m == market and key not in apart
    ]
    return sorted((p for p in found if p.category != cr.REJECTED), key=lambda p: p.rank, reverse=True)


async def overview(session: AsyncSession, settings: Settings, now: datetime) -> dict[str, Any]:
    ready = await crepo.migrated(session)
    rows = await drepo.newest_permits(session, pm.VERSION, RECENT) if ready else []
    tested = {m: max(r.created_at for r in rows if r.market == m) for m in {r.market for r in rows}}
    permits = permits_by_key(r for r in rows if now - r.created_at <= cr.MAX_AGE)
    regimes = await crepo.regimes_now(session, now) if ready else {}
    state = await crepo.state(session) if ready else None
    week = now - timedelta(days=7)
    listed, complete = await crepo.became(session, week) if ready else (0, 0)
    return {
        "enabled": settings.categories_enabled and settings.opportunities_enabled,
        "version": cr.VERSION,
        "at": state.at if state else None,
        "running": state is not None and now - state.updated_at < QUIET,
        "last": state.details if state else {},
        "markets": [
            {
                "market": market,
                "tested_at": tested.get(market),
                "test_fresh": market in tested and now - tested[market] <= cr.MAX_AGE,
                "trend": r.trend,
                "volatility": r.volatility,
                "allowed": [
                    {"key": p.key, "name": label(p.key), "category": p.category, "missing": list(p.missed)}
                    for p in allowed(permits, market, r.trend, r.volatility)
                ],
            }
            for market, r in sorted(regimes.items(), reverse=True)
        ],
        "week": [dict(r) for r in await crepo.counts(session, week, now)] if ready else [],
        "rejected": [dict(r) for r in await crepo.why_rejected(session, week)] if ready else [],
        "watchlist": {"listed": listed, "complete": complete},
        "told_twice": await crepo.told_twice(session, week) if ready else 0,
        "newest": [
            {
                "id": o.id,
                "category": c.category,
                "current": c.current,
                "market": o.market,
                "symbol": o.symbol,
                "side": o.side,
                "strategy_name": name_of(o),
                "at": o.signal_at,
                "state": o.state,
                "result_r": o.result_r,
                "told": c.told_as is not None,
                "quiet": c.quiet,
            }
            for c, o in (await crepo.newest(session, SHOWN) if ready else [])
        ],
    }


async def preview(session: AsyncSession, days: int, now: datetime) -> list[tuple[Opportunity, cr.Proof]]:
    """What the evidence would have made of the opportunities that are on record. Size and Risk Engine are
    left out: what the owner held at the time is not known. By the newest test, which those days are part of,
    so it shows how often a message would come and not how good they are."""
    permits = permits_by_key(await drepo.newest_permits(session, pm.VERSION, RECENT))
    q = select(Opportunity).where(
        Opportunity.signal_at > now - timedelta(days=days), Opportunity.complete, Opportunity.late.is_(False)
    )
    out = []
    for o in (await session.execute(q.order_by(Opportunity.signal_at, Opportunity.id))).scalars():
        best = cr.best(proofs(permits, o, o.regime_trend, o.regime_volatility))
        if best is not None and best.category != cr.REJECTED:
            out.append((o, best))
    return out


# ---------------------------------------------------------------------------------------------- the terminal
def _when(at: datetime | None) -> str:
    return layout.clock(at) if at is not None else "belum pernah"


def words(v: dict[str, Any]) -> str:
    lines = [f"Kategori     : {'NYALA' if v['enabled'] else 'MATI'}, terakhir jalan {_when(v['at'])}"]
    if not v["markets"]:
        lines.append("Kondisi pasar: belum tercatat, nyalakan pelacak peluang dulu (opportunities.sh on)")
    for m in v["markets"]:
        where = "Spot" if m["market"] == "spot" else "Futures"
        lines.append(f"{where:<13}: {say.market_words(m['trend'], m['volatility']).lower()}")
        if not m["test_fresh"]:
            lines.append(f"    uji terakhir {_when(m['tested_at'])}, terlalu lama: tidak ada kategori dulu")
        elif not m["allowed"]:
            lines.append("    tidak ada strategi yang boleh jadi OPPORTUNITY di kondisi ini")
        for a in m["allowed"]:
            name = "bukti untuk HIGH CONVICTION" if a["category"] == cr.HIGH else "OPPORTUNITY"
            lines.append(f"    {a['name']}: {name}")
    lines.append("Tujuh hari terakhir")
    by = {r["category"]: r for r in v["week"]}
    for key, name in (
        (cr.HIGH, "HIGH CONVICTION"),
        (cr.OPPORTUNITY, "OPPORTUNITY"),
        (cr.REJECTED, "Ditolak"),
    ):
        r = by.get(key)
        if r is None:
            lines.append(f"    {name:<16} 0")
            continue
        result = f", rata-rata {r['mean_r']:+.2f}R" if r["closed"] >= ENOUGH else ""
        told = f", {r['told']} dikirim" if key != cr.REJECTED else ""
        lines.append(f"    {name:<16} {r['found']}{told}, {r['closed']} selesai{result}")
    lines += [f"        {r['found']:>4}x {r['example']}" for r in v["rejected"][:6]]
    w = v["watchlist"]
    lines.append(f"    {'WATCHLIST':<16} {w['listed']}, {w['complete']} jadi setup lengkap dalam sehari")
    lines.append(f"Pesan dobel  : {v['told_twice']}")
    return "\n".join(lines)


def preview_words(found: Sequence[tuple[Opportunity, cr.Proof]], days: int) -> str:
    own = [(o, p) for o, p in found if not o.refs and o.kind == "plan"]
    lines = [
        f"{days} hari terakhir: {len(found)} setup yang buktinya cukup, {len(own)} bukan dari PAPER.",
        "Ukuran posisi dan Risk Engine belum dihitung di sini, jadi yang dikirim bisa lebih sedikit.",
    ]
    per_day = Counter(layout.day(o.signal_at) for o, _p in own)
    if per_day:
        lines.append(f"Paling ramai {max(per_day.values())} dalam sehari.")
    for o, _p in own[-SHOWN:]:
        side = "BUY" if o.market == "spot" else o.side.upper()
        lines.append(f"  {layout.clock(o.signal_at)}  {side} {o.symbol.removesuffix('USDT')}, {name_of(o)}")
    return "\n".join(lines)


async def _main(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings, pool_size=1, max_overflow=0)
    try:
        async with session_factory(engine)() as session:
            now = datetime.now(UTC)
            if args.preview:
                print(preview_words(await preview(session, args.preview, now), args.preview))
            else:
                print(words(await overview(session, settings, now)))
        return 0
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m valtrixo.categories.status")
    p.add_argument("--preview", type=int, metavar="DAYS", choices=range(1, 91), default=None)
    return asyncio.run(_main(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
