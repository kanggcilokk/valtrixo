"""What the Risk Engine sees now and what it did, for the dashboard and for the terminal (read-only).

python -m valtrixo.risk.status
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.config import Settings, get_settings
from valtrixo.db.models import Asset, Signal, Strategy
from valtrixo.db.session import create_engine, session_factory
from valtrixo.risk import engine as re_
from valtrixo.risk import limits as rl
from valtrixo.signals.strategies import STRATEGIES

SHOWN = 30  # signals in the list
ENOUGH = 30  # finished signals before an average says anything
SOURCES = {"journal": "Jurnal", "portfolio": "Portfolio", "signal": "sinyal terkirim"}


def _side(book: rl.Book, side: rl.Side) -> dict[str, Any]:
    limits = book.limits
    return {
        "side": side,
        "used_pct": rl.plain(limits.share(book.risk(side))),
        "used": rl.plain(book.risk(side)),
        "limit_pct": rl.plain(limits.direction_pct),
        "holds": [{"code": r.code, "text": r.text} for r in rl.standing(book, side)],
        "positions": [
            {
                "source": p.source,
                "symbol": p.symbol,
                "market": p.market,
                "value": rl.plain(p.value),
                "risk": rl.plain(p.risk) if p.risk is not None else None,
                "risk_pct": rl.plain(limits.share(p.risk)) if p.risk is not None else None,
                "ref": p.ref,
            }
            for p in book.positions
            if p.side == side and not p.long_term
        ],
    }


def _results(rows: list[Signal]) -> dict[str, Any]:
    done = [float(s.result_r) for s in rows if s.result_r is not None]
    return {
        "signals": len(rows),
        "finished": len(done),
        "enough": len(done) >= ENOUGH,
        "wins": sum(r > 0 for r in done),
        "average_r": round(sum(done) / len(done), 2) if done else None,
    }


async def overview(session: AsyncSession, settings: Settings, now: datetime) -> dict[str, Any]:
    book = await re_.load_book(session, settings, now)
    limits = book.limits
    q = (
        select(Signal, Asset.symbol, Strategy.name)
        .join(Asset, Asset.id == Signal.asset_id)
        .join(Strategy, Strategy.id == Signal.strategy_id)
        .where(Signal.sizing.has_key(re_.KEY))
        .order_by(Signal.id.desc())
    )
    judged = [
        (s, symbol, name, re_.verdict_of(s) or {}) for s, symbol, name in (await session.execute(q)).all()
    ]
    held = [s for s, _, _, v in judged if v.get("held")]
    why = Counter(r["code"] for _, _, _, v in judged if v.get("held") for r in v["reasons"])
    return {
        "enabled": settings.risk_engine_enabled,
        "version": rl.VERSION,
        "at": now,
        "capital": rl.plain(limits.capital),
        "directions": [_side(book, "long"), _side(book, "short")],
        "daily": {
            "realized": rl.plain(book.realized_today),
            "lost": rl.plain(book.lost_today()),
            "limit": rl.plain(book.daily_limit()),
            "limit_pct": rl.plain(limits.daily_loss_pct),
            "open_losses": rl.plain(book.losing()),
        },
        "exposure": {
            "value": rl.plain(book.exposure()),
            "pct": rl.plain(limits.share(book.exposure())),
            "limit_pct": rl.plain(limits.exposure_pct),
            "long_term": rl.plain(book.long_term()),
            "long_term_coins": sorted({p.coin for p in book.positions if p.long_term}),
        },
        "warnings": book.warnings,
        "signals": [
            {
                "id": s.id,
                "symbol": symbol,
                "market": s.market,
                "side": s.side,
                "strategy_name": STRATEGIES[name].spec.name if name in STRATEGIES else name,
                "at": s.data_as_of,
                "state": s.state,
                "result_r": format(s.result_r, "f") if s.result_r is not None else None,
                "held": bool(v.get("held")),
                "reasons": v.get("reasons", []),
                "after_pct": v.get("after_pct"),
            }
            for s, symbol, name, v in judged[:SHOWN]
        ],
        "results": {
            "held": _results(held),
            "passed": _results([s for s, _, _, v in judged if not v.get("held")]),
            "reasons": dict(why.most_common()),
        },
    }


def lines(o: dict[str, Any]) -> list[str]:
    """The overview for a terminal."""
    out = [
        f"Risk Engine : {'NYALA' if o['enabled'] else 'MATI'} (aturan v{o['version']})",
        f"Modal       : {o['capital']} USDT",
    ]
    for d in o["directions"]:
        word = d["side"].upper()
        out.append(
            f"Risiko {word:<5}: {d['used_pct']}% dari batas {d['limit_pct']}% modal ({d['used']} USDT)"
        )
        for p in d["positions"]:
            risk = f"risiko {p['risk']} USDT" if p["risk"] is not None else "risiko tidak diketahui"
            out.append(f"  - {p['symbol']} {p['market']}, dari {SOURCES[p['source']]}: {risk}")
        held = "ditahan" if o["enabled"] else "akan ditahan kalau nyala"
        out += [f"  ! {word} {held}: {h['text']}" for h in d["holds"]]
    e, daily = o["exposure"], o["daily"]
    out.append(f"Rugi hari ini: {daily['lost']} dari batas {daily['limit']} USDT (sejak 07:00 WIB)")
    out.append(f"Eksposur    : {e['pct']}% dari batas {e['limit_pct']}% modal")
    if Decimal(e["long_term"]) > 0:
        out.append(
            f"  jangka panjang, tidak dihitung: {e['long_term']} USDT ({', '.join(e['long_term_coins'])})"
        )
    out += [f"Peringatan  : {w}" for w in o["warnings"]]
    r = o["results"]
    checked = r["held"]["signals"] + r["passed"]["signals"]
    out.append(f"Sinyal live : {checked} diperiksa, {r['held']['signals']} ditahan")
    out += [f"  {code}: {n}" for code, n in r["reasons"].items()]
    return out


async def main() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    try:
        async with session_factory(engine)() as session:
            print("\n".join(lines(await overview(session, settings, datetime.now(UTC)))))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
