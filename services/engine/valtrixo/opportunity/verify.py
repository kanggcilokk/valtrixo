"""Checks what the tracker recorded against the candles and the engines' own tables. Read-only.

    python -m valtrixo.opportunity.verify            # the last 7 days
    python -m valtrixo.opportunity.verify --days 30

Every opportunity is found again and followed again from the stored candles, by the same rules, and has to
come out the same. Every signal and PAPER trade has to be among the issued ones. The exit code is 1 when
something does not add up, so it can be used in a script. It asks Binance nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select

from valtrixo.core.config import Settings, get_settings
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db.models import MarketRegime, ModeTrade, Opportunity, OpportunityEvent
from valtrixo.db.session import create_engine
from valtrixo.decision import modes as mo
from valtrixo.decision import records as rec
from valtrixo.decision import rules as dr
from valtrixo.decision.records import MIN_TRADES
from valtrixo.forecast.history import BTC
from valtrixo.opportunity import detect, follow, regime
from valtrixo.opportunity.service import WORKER, OpportunityTracker, _ms

SAMPLE = 300  # closes that are searched again for setups nobody wrote down
SAME = 1e-9
LONGEST_HOURS = max(dr.plan_for(k).max_hold_hours for k in detect.tracked("futures"))
LONGEST_MS = follow.ENTRY_MS + int(LONGEST_HOURS * HOUR_MS)
KEEP_M15_DAYS = 50  # the main worker keeps 60, and a close needs six days of them before it


@dataclass(slots=True)
class Check:
    name: str
    looked: int = 0
    wrong: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.wrong


def _near(a: float | None, b: float | None, tolerance: float = SAME) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tolerance * max(1.0, abs(a), abs(b))


def _label(r: Opportunity) -> str:
    return f"#{r.id} {r.market} {r.symbol} {r.side} {r.strategy} {r.signal_at:%d %b %H:%M} UTC"


async def check_regimes(t: OpportunityTracker, since: int) -> Check:
    c = Check("Regime harian sama kalau dihitung ulang dari candle")
    async with t.reading() as s:
        for market in t._markets():
            rows = await orepo.regimes(s, market, ms_to_datetime(since))
            last = await orepo.last_regime(s, market)
            if last is None:
                c.wrong.append(f"{market}: belum ada satu pun")
                continue
            if t.clock() - _ms(last) > 2 * DAY_MS:
                c.wrong.append(f"{market}: yang terbaru {last:%d %b}, sudah lebih dari 2 hari")
            size = regime.WINDOW + (t.clock() - since) // DAY_MS + 5
            btc = await t._bars(s, market, BTC, Timeframe.D1, int(size), None, t.clock())
            for r in rows:
                c.looked += 1
                again = regime.classify(btc.until(_ms(r.closes_at) - 1))
                if again is None or not _same_regime(r, again):
                    c.wrong.append(f"{market} {r.closes_at:%d %b %Y}")
    return c


def _same_regime(r: MarketRegime, again: regime.Regime) -> bool:
    words = (r.trend, r.volatility, r.unstable) == (again.trend, again.volatility, again.unstable)
    return words and _near(r.close, again.close) and _near(r.ema50, again.ema50, 1e-6)


class _Book:
    """Candles of one pair at a time, next to those of BTC, for any close since ``since``."""

    def __init__(self, t: OpportunityTracker, since: int) -> None:
        self.t, self.since = t, since
        self.btc: dict[str, detect.Frames] = {}
        self.pair: tuple[str, str] = ("", "")
        self.frames: detect.Frames = {}

    async def _load(self, market: str, symbol: str) -> detect.Frames:
        async with self.t.reading() as s:
            return await self.t._frames(s, market, symbol, self.since, self.t.clock())

    async def setups(self, market: str, symbol: str, at: int) -> list[detect.Found] | None:
        """What the strategies say at that close. None when its candles are not complete."""
        if market not in self.btc:
            self.btc[market] = await self._load(market, BTC)
        if self.pair != (market, symbol):
            self.pair, self.frames = (market, symbol), await self._load(market, symbol)
        own, btc = detect.frames_at(self.frames, at), detect.frames_at(self.btc[market], at)
        if detect.missing_at(own, at) or detect.missing_at(btc, at):
            return None
        return self.t._setups(own, btc, market, symbol, at)


async def check_found(book: _Book, rows: Sequence[Opportunity]) -> Check:
    """Each opportunity is a setup by the strategy's own rules on the candles of its moment."""
    c = Check("Tiap peluang ketemu lagi di candle yang sama, dengan harga dan ATR yang sama")
    for r in sorted(rows, key=lambda r: (r.market, r.symbol, r.signal_at)):
        found = await book.setups(r.market, r.symbol, _ms(r.signal_at))
        if found is None:
            c.note = "sebagian candlenya sudah tidak lengkap di server"
            continue
        c.looked += 1
        f = next((f for f in found if (f.strategy, mo.SIDE_WORD[f.side]) == (r.strategy, r.side)), None)
        same = f is not None and f.complete == r.complete and _near(f.price, r.price)
        if not same or f is None or not _near(f.atr, r.atr, 1e-6):
            c.wrong.append(_label(r))
    return c


async def check_missed(
    t: OpportunityTracker, book: _Book, rows: Sequence[Opportunity], since: int, size: int
) -> Check:
    """Random hours searched again: every setup there has a row, or was counted on one that ran."""
    c = Check("Tidak ada setup yang terlewat (jam dipilih acak)")
    async with t.reading() as s:
        states = {k: x for k, x in (await orepo.states(s)).items() if k != WORKER}
    hours: list[tuple[str, str, int]] = []
    for key, x in states.items():
        market, symbol = key.split(":", 1)
        start = max(since, int(x.details.get("since", 2**62)))
        end = _ms(x.at) if x.at is not None else 0
        hours += [
            (market, symbol, at) for at in range(start // HOUR_MS * HOUR_MS + HOUR_MS, end + 1, HOUR_MS)
        ]
    mine: dict[tuple[str, str, str, str], list[Opportunity]] = {}
    for r in rows:
        mine.setdefault((r.market, r.symbol, r.strategy, r.side), []).append(r)
    for market, symbol, at in sorted(random.Random(1).sample(hours, min(size, len(hours)))):
        found = await book.setups(market, symbol, at)
        if found is None:
            continue
        c.looked += 1
        for f in found:
            side = mo.SIDE_WORD[f.side]
            if not any(
                _ms(r.signal_at) == at
                or (_ms(r.signal_at) < at and (r.ended_at is None or _ms(r.ended_at) > at))
                for r in mine.get((market, symbol, f.strategy, side), [])
            ):
                c.wrong.append(f"{market} {symbol} {side} {f.strategy} {ms_to_datetime(at):%d %b %H:%M} UTC")
    return c


async def check_followed(t: OpportunityTracker, rows: Sequence[Opportunity]) -> Check:
    """Finished short-term opportunities followed again on the stored candles."""
    c = Check("Hasil sama kalau diikuti ulang dari candle, dengan aturan uji histori")
    away = 0
    for r in rows:
        if r.kind != "plan" and r.entry_at is not None:  # decided on daily candles: entered at the next open
            async with t.reading() as s:
                d1 = await t._bars(s, r.market, r.symbol, Timeframe.D1, 1, None, _ms(r.signal_at) + DAY_MS)
            if len(d1) and int(d1.open_time[0]) == _ms(r.signal_at):
                c.looked += 1
                if r.entry_at != r.signal_at or not _near(r.entry_ref, float(d1.open[0])):
                    c.wrong.append(_label(r))
        if r.kind != "plan" or r.ended_at is None or r.exit_reason == "gone":
            continue
        signal, end = _ms(r.signal_at), _ms(r.ended_at)
        size = (end - signal) // rec.M15
        async with t.reading() as s:
            b = await t._bars(s, r.market, r.symbol, Timeframe.M15, int(size) + 2, signal, end)
        if len(b) != size:
            away += 1  # its coin left the universe: those candles came from Binance and were not kept
            continue
        side, costs = 1 if r.side == "long" else -1, follow.costs_from(r.costs)
        p = follow.follow_plan(b, r.strategy, side, signal, r.price, r.atr, r.structure_stop, costs)
        c.looked += 1
        before_funding = None if r.result is None else r.result + (r.funding or 0.0)
        same = (p.state, p.reason, p.end_ms) == (r.state, r.exit_reason, end)
        if not same or not _near(p.entry, r.entry_price) or not _near(p.result, before_funding):
            c.wrong.append(_label(r))
    if away:
        c.note = f"{away} tidak bisa diulang: candlenya tidak disimpan di server"
    return c


async def check_issued(t: OpportunityTracker, rows: Sequence[Opportunity], since: int) -> list[Check]:
    """The engines' own tables against the issued opportunities."""
    there, results = (
        Check("Semua sinyal dan trade PAPER tercatat"),
        Check("Hasil sama dengan trade PAPER-nya"),
    )
    known: dict[tuple[str, int], Opportunity] = {}
    for r in rows:
        known |= {(x["kind"], int(x["id"])): r for x in r.refs}
    async with t.reading() as s:
        states = await orepo.states(s)
        looked = {k: _ms(x.at) for k, x in states.items() if x.at is not None}
        starts = {k: int(x.details.get("since", 2**62)) for k, x in states.items()}
        signals = [
            ("signal", x.id, m, symbol, _ms(x.data_as_of))
            for m in t._markets()
            for x, symbol in await orepo.signals_since(s, m, ms_to_datetime(since))
        ]
        q = select(ModeTrade).where(ModeTrade.signal_at >= ms_to_datetime(since), ModeTrade.taken)
        trades = list((await s.execute(q)).scalars())
    waiting = 0
    decided = [
        ("mode_trade", x.id, x.market, x.symbol, _ms(x.signal_at)) for x in trades if x.order_until is None
    ]
    for kind, i, market, symbol, at in [*signals, *decided]:
        key = f"{market}:{symbol}"
        if at < since or at <= starts.get(key, 2**62):
            continue  # from before the tracker looked at this pair
        if at > looked.get(key, 0):
            waiting += 1
            continue
        there.looked += 1
        if (kind, i) not in known:
            there.wrong.append(f"{kind} {i} {market} {symbol} {ms_to_datetime(at):%d %b %H:%M} UTC")
    if waiting:
        there.note = f"{waiting} masih menunggu siklus berikutnya"
    for x in trades:
        o = known.get(("mode_trade", x.id))
        if o is None or x.order_until is not None or x.first_at != x.signal_at:
            continue  # an order pays another price, and one that was sent late entered later
        if x.state != "closed" or o.state != "closed":
            continue
        results.looked += 1
        if o.ended_at != x.exit_at or not _near(o.result, x.result, 1e-6):
            results.wrong.append(f"{_label(o)}: {o.result} dan PAPER {x.result}")
    return [there, results]


async def check_unfinished(t: OpportunityTracker, rows: Sequence[Opportunity]) -> Check:
    c = Check("Tidak ada yang menggantung melebihi batas waktunya")
    for r in rows:
        if r.kind == "plan" and r.state in orepo.RUNNING:
            c.looked += 1
            if t.clock() - _ms(r.signal_at) > LONGEST_MS + 6 * HOUR_MS:
                c.wrong.append(f"{_label(r)}, menunggu {r.waits_for or 'pelacak'}")
    async with t.reading() as s:
        q = select(OpportunityEvent.opportunity_id, OpportunityEvent.stage)
        stages: dict[int, set[str]] = {}
        for i, stage in (
            await s.execute(q.where(OpportunityEvent.opportunity_id.in_([r.id for r in rows])))
        ).all():
            stages.setdefault(i, set()).add(stage)
    for r in rows:
        want = {"found"} | ({r.state} if r.ended_at is not None else set())
        if not want <= stages.get(r.id, set()):
            c.wrong.append(f"{_label(r)}: catatan tahapnya tidak lengkap")
    return c


def funnel(rows: Sequence[Opportunity]) -> list[str]:
    issued = [r for r in rows if r.verdict == "issued"]
    out = [f"Peluang ditemukan : {len(rows)} ({len(issued)} jadi sinyal, {len(rows) - len(issued)} ditolak)"]
    states = Counter(r.state for r in rows)
    out.append(
        f"Keadaan sekarang  : {states['closed']} selesai, {states['missed']} tidak jadi entry, "
        f"{states['open'] + states['waiting']} masih jalan"
    )
    why = Counter((x["by"], x["code"]) for r in rows for x in r.reasons if r.verdict == "rejected")
    out.append(
        "Alasan ditolak    : " + (", ".join(f"{b}/{c} {n}" for (b, c), n in why.most_common(8)) or "-")
    )
    done = [r.result_r for r in rows if r.state == "closed" and r.result_r is not None]
    if done:
        mean = sum(done) / len(done)
        out.append(f"Rata-rata selesai : {mean:+.2f}R dari {len(done)} peluang, setelah semua biaya")
    if len(done) < MIN_TRADES:
        out.append(f"                    (di bawah {MIN_TRADES}, belum bisa disimpulkan apa-apa)")
    return out


async def verify(t: OpportunityTracker, days: int = 7, sample: int = SAMPLE) -> tuple[list[str], list[Check]]:
    since = t.clock() - min(days, KEEP_M15_DAYS) * DAY_MS
    async with t.reading() as s:
        worker = (await orepo.states(s)).get(WORKER)
        rows = await orepo.page(s, since=ms_to_datetime(since), limit=100_000)
        older = [r for r in await orepo.unfinished(s, ms_to_datetime(since)) if _ms(r.signal_at) < since]
    if worker is None or worker.at is None:
        return ["Pelacak belum pernah jalan."], []
    head = [f"Terakhir jalan    : jam {worker.at + timedelta(hours=7):%d %b %Y %H:%M} WIB"]
    if t.clock() - _ms(worker.at) > 3 * HOUR_MS:
        head[0] += " (sudah lebih dari 3 jam)"
    book = _Book(t, since)
    checks = [
        await check_regimes(t, since),
        await check_found(book, rows),
        await check_missed(t, book, [*older, *rows], since, sample),
        await check_followed(t, rows),
        *await check_issued(t, rows, since),
        await check_unfinished(t, [*older, *rows]),
    ]
    return head + funnel(rows), checks


def report(head: Sequence[str], checks: Sequence[Check]) -> str:
    out = [*head, ""]
    for c in checks:
        sign = "OK   " if c.ok else "BEDA "
        out.append(f"{sign}{c.name}: {c.looked} dicek" + (f", {len(c.wrong)} beda" if c.wrong else ""))
        if c.note:
            out.append(f"     {c.note}")
        out += [f"     - {x}" for x in c.wrong[:10]]
        if len(c.wrong) > 10:
            out.append(f"     ... dan {len(c.wrong) - 10} lagi")
    return "\n".join(out)


async def _main(days: int) -> int:
    settings: Settings = get_settings()
    t = OpportunityTracker(settings, create_engine(settings), clock=now_ms)
    try:
        head, checks = await verify(t, days)
    finally:
        await t.source.aclose()
        await t.db.dispose()
    print(report(head, checks))
    return 0 if checks and all(c.ok for c in checks) else 1


def main() -> None:
    p = argparse.ArgumentParser(description="Cek catatan Opportunity Tracking dari candle yang tersimpan")
    p.add_argument(
        "--days", type=int, default=7, help=f"berapa hari ke belakang, paling lama {KEEP_M15_DAYS}"
    )
    raise SystemExit(asyncio.run(_main(max(1, p.parse_args().days))))


if __name__ == "__main__":
    main()
