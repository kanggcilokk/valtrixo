"""How far each mode's PAPER trades have come, next to what its history test said: for the page and the weekly
recap, which have to show the same figures."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe
from valtrixo.db import futures_repo as frepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import repositories as repo
from valtrixo.db.models import ModeState, ModeTrade, SetupRecord
from valtrixo.decision import modes as mo
from valtrixo.decision import paper as pp
from valtrixo.decision import ready as rd
from valtrixo.decision.paper_service import PAPER_MODES, active, selected, siblings, usable_reports
from valtrixo.decision.paper_service import trials as paper_trials
from valtrixo.forecast.history import BTC
from valtrixo.signals.bars import Bars


@dataclass(frozen=True, slots=True)
class Results:
    """Finished trades after costs, and the PAPER account they are part of."""

    closed: int
    win_rate: float | None
    average_pct: float | None
    return_pct: float
    max_drawdown_pct: float


@dataclass(frozen=True, slots=True)
class Progress:
    mode: mo.Mode
    active: bool  # may open trades; not for a version that another one replaced
    passed: (
        bool  # its history test; without it only a mode in ``modes.UNPROVEN`` runs, and never for real money
    )
    report: SetupRecord | None  # that test
    state: ModeState | None
    trades: list[ModeTrade]
    results: Results
    expected: dict[str, float]  # what the history test says about the same figures
    needs: list[rd.Need]

    @property
    def ready(self) -> bool:
        return bool(self.needs) and rd.ready(self.needs)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


async def _open_days(session: AsyncSession, market: str, start: datetime, now: datetime) -> int:
    """Daily closes since ``start`` with BTC above its 200-day average: days on which a mode could trade."""
    load = frepo.closed_candles if market == "futures" else repo.get_closed_candles
    limit = (now - start).days + mo.MARKET_DAYS + 5
    m = mo.Market.of(Bars.from_candles(Timeframe.D1, await load(session, BTC, Timeframe.D1, limit=limit)))
    return int(m.strong[m.ends > _ms(start)].sum())


def results(rows: Sequence[ModeTrade], start: datetime | None, now: datetime) -> Results:
    done = [t.result for t in rows if t.state == "closed" and t.result is not None]
    counted = [
        pp.Counted(
            t.value,
            _ms(t.entry_at),
            _ms(t.exit_at) if t.state == "closed" and t.exit_at is not None else None,
            t.result or 0.0,
            [(int(ms), float(x)) for ms, x in t.marks],
        )
        for t in rows
        if t.taken and t.entry_at is not None
    ]
    path = np.array([1.0, *pp.account_days(counted, _ms(start), _ms(now))]) if start else np.array([1.0])
    path = np.append(path, 1 + sum(c.value * c.result for c in counted))
    return Results(
        closed=len(done),
        win_rate=float(np.mean([r > 0 for r in done])) if done else None,
        average_pct=float(np.mean(done)) * 100 if done else None,
        return_pct=float(path[-1] - 1) * 100,
        max_drawdown_pct=float((1 - path / np.maximum.accumulate(path)).max()) * 100,
    )


def _expected(report: SetupRecord | None) -> dict[str, float]:
    said = report.details if report is not None else {}
    account = said.get("account") or {}
    found = {
        "win_rate": said.get("win_rate"),
        "average_pct": said.get("average_pct"),
        "max_drawdown_pct": account.get("max_drawdown_pct"),
        "yearly_pct": account.get("yearly_pct"),
    }
    return {k: float(v) for k, v in found.items() if v is not None}


async def progress(session: AsyncSession, settings: Settings, now: datetime) -> list[Progress]:
    """Every mode that trades on PAPER, did so before, or still has to pass its test."""
    reports, unproven = await usable_reports(session)
    states = await _states(session)
    rows = await mrepo.trades(session, mo.MODES_VERSION, PAPER_MODES)
    chosen = active(reports)
    open_days: dict[tuple[str, datetime], int] = {}
    out = []
    for m in selected():
        if m.market == "futures" and not settings.futures_enabled:
            continue
        group = siblings(m.key)
        mine = [t for t in rows if t.mode == m.key]
        if not mine and m.key not in chosen and (m.key != group[0] or any(k in chosen for k in group)):
            continue  # another version of it runs, and this one never did
        state = states.get(m.key)
        report = reports.get(mo.row_key(m))
        start = state.started_at if state else None
        days = 0
        if start is not None and not m.market_filter:
            days = (now - start).days  # it may trade on any day
        elif start is not None:
            if (m.market, start) not in open_days:
                open_days[m.market, start] = await _open_days(session, m.market, start, now)
            days = open_days[m.market, start]
        got, expected = results(mine, start, now), _expected(report)
        done = [t.result * 100 for t in mine if t.state == "closed" and t.result is not None]
        passed = report is not None and mo.row_key(m) not in unproven
        needs = rd.needs(passed and m.key in chosen, days, done, got.max_drawdown_pct, expected)
        out.append(Progress(m, m.key in chosen, passed, report, state, mine, got, expected, needs))
    return out


async def trials(session: AsyncSession, settings: Settings, now: datetime) -> list[Progress]:
    """The buys that the market filter holds back. No conditions are kept for them: they never lead to real
    money, so ``needs`` is empty and they are never ready."""
    if not settings.trial_modes_enabled:
        return []
    found = paper_trials()
    tested = await mrepo.tests(session, mo.MODES_VERSION, [mo.row_key(m) for m in found])
    states = await _states(session)
    rows = await mrepo.trades(session, mo.MODES_VERSION, mo.TRIALS)
    out = []
    for m in found:
        if m.market == "futures" and not settings.futures_enabled:
            continue
        mine, state, report = (
            [t for t in rows if t.mode == m.key],
            states.get(m.key),
            tested.get(mo.row_key(m)),
        )
        got = results(mine, state.started_at if state else None, now)
        known = report is not None
        out.append(Progress(m, known, known, report, state, mine, got, _expected(report), []))
    return out


async def _states(session: AsyncSession) -> dict[str, ModeState]:
    return {k: s for k, s in (await mrepo.states(session)).items() if s.version == mo.MODES_VERSION}
