"""The weekly evaluation (strategy records and the engine's own test) and the migration with data in place."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.conftest import ENGINE_ROOT, TEST_DATABASE_URL
from tests.integration.test_forecast_models import DAYS, StubHistory, settings
from tests.integration.test_forecasts import MIDNIGHT
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe
from valtrixo.db import decision_repo as drepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db.models import RiskSettings, SetupRecord
from valtrixo.db.session import create_engine
from valtrixo.decision import evaluate as ev
from valtrixo.decision import modes as mo
from valtrixo.decision import rules as dr
from valtrixo.forecast.features import Funding
from valtrixo.forecast.history import HistoryError
from valtrixo.forecast.store import read_status
from valtrixo.forecast.train import Status
from valtrixo.signals.bars import Bars

pytestmark = pytest.mark.integration


class History(StubHistory):
    async def bars(self, m: str, symbol: str, tf: Timeframe, start: int, end: int, dead: bool) -> Bars:
        # the mode for BTC and ETH asks for them by name; the other tests count twelve coins
        return await super().bars(m, "C01USDT" if symbol == "ETHUSDT" else symbol, tf, start, end, dead)

    async def funding(self, _symbol: str, start: int, end: int, _dead: bool) -> Funding:
        t = np.arange(start, end, 8 * 3_600_000, dtype=np.int64)
        return Funding(t, np.full(len(t), 0.0001))


async def test_records_and_the_engine_test_are_stored_per_market(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mo, "UNSEEN_FROM", MIDNIGHT - 100 * 86_400_000)
    s = settings(tmp_path)
    async with sessions() as session:
        a = await ev.assumptions_from(session, s)
        risk = (await session.execute(select(RiskSettings).where(RiskSettings.is_active))).scalar_one()
    # each market pays its own fees
    assert a.spot_fee_pct == float(risk.fee_rate_pct) and a.futures_fee_pct == float(
        risk.futures_fee_rate_pct
    )
    assert a.futures_maker_fee_pct == float(risk.futures_maker_fee_pct) and a.min_score == 65

    status = Status(tmp_path, name="evaluation")
    history: Any = History(0.5, MIDNIGHT)
    (spot, futures), modes = await ev.evaluate(
        s, sessions, assumptions=a, end=MIDNIGHT, history=history, status=status
    )
    assert set(spot.records) == set(dr.sources("spot")) and set(futures.records) == set(dr.sources("futures"))
    assert sum(r.trades for r in spot.records.values()) > 200
    json.dumps(spot.report, allow_nan=False)
    assert spot.report["coins"] == 12 and spot.report["delisted_coins"] == 1
    assert spot.report["hold_btc"] and spot.report["hold_basket"]
    assert spot.report["from"] == MIDNIGHT - 540 * 86_400_000 and spot.report["to"] == MIDNIGHT

    async with sessions() as session:
        stored = await drepo.newest_records(session, "futures", dr.ENGINE_VERSION)
        assert set(stored) == {*dr.sources("futures"), "engine"}
        engine = stored["engine"]
        assert engine.tier == "report" and engine.details["engine"]["trades"] == engine.trades
        assert await drepo.newest_records(session, "futures", "another") == {}
        # the modes' test is stored apart, under its own version
        weekly = [m for m in mo.MODES if not m.apart]
        assert [r["mode"] for r in modes if r["mode"].startswith("futures_weak_short")] == []
        assert len(modes) == len(weekly)
        by_mode = {r["mode"]: r for r in modes}
        # only the largest coins of the month are bought, and only candidates are compared with random entries
        assert [by_mode[k]["coins"] for k in ("spot_hours_10", "spot_hours", "spot_hours_all")] == [
            10,
            12,
            12,
        ]
        assert [by_mode[k]["delisted_coins"] for k in ("spot_hours_10", "spot_hours")] == [0, 1]
        assert by_mode["spot_hours_10"]["trades"] < by_mode["spot_hours_all"]["trades"]
        full = {m.key for m in weekly if m.full}
        assert len(full) == 7
        placed = by_mode["spot_orders"]["orders"]
        assert placed["placed"] > placed["hit"] > 0 and by_mode["spot_hours"]["orders"] is None
        assert by_mode["spot_orders_only"]["orders"]["signals"] == 0 < placed["signals"]
        for r in modes:
            compared = r["mode"] in {*full, "futures_trend"}
            assert (r["random"] is not None) == compared
            assert ("better_than_random" in {c["code"] for c in r["checks"]}) == compared
            assert (r["unseen"] is not None) == (r["compare_with"] is None)
        kept = await drepo.newest_records(session, "spot", mo.MODES_VERSION)
        assert set(kept) == {mo.row_key(m) for m in mo.MODES if m.market == "spot"}
        weeks = kept["mode:spot_weeks"].details
        json.dumps(weeks, allow_nan=False)
        assert weeks["from"] == mo.WEEKS_START and weeks["coins"] == 12 and len(weeks["checks"]) == 5
        assert kept["mode:spot_days"].details["from"] == MIDNIGHT - DAYS * 86_400_000
        count = len(list((await session.execute(select(SetupRecord))).scalars()))
    reported = read_status(tmp_path, "evaluation")
    assert reported is not None and reported["state"] == "running" and "jangka panjang" in reported["stage"]
    assert read_status(tmp_path) is None  # the training's own status is another file

    await ev.evaluate(s, None, assumptions=a, end=MIDNIGHT, markets=("spot",), history=history)  # a dry run
    async with sessions() as session:
        assert len(list((await session.execute(select(SetupRecord))).scalars())) == count


async def test_the_older_years_are_measured_once_and_kept_apart(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    middle = MIDNIGHT - 400 * 86_400_000
    monkeypatch.setattr(mo, "OLDER_FROM", middle - 300 * 86_400_000)
    monkeypatch.setattr(mo, "OLDER_TO", middle)
    s = settings(tmp_path, FORECAST_TRAIN_DAYS=800, FUTURES_ENABLED=False)
    async with sessions() as session:
        a = await ev.assumptions_from(session, s)
    history: Any = History(0.5, MIDNIGHT)
    older: Any = History(0.5, MIDNIGHT)
    options: dict[str, Any] = {"assumptions": a, "end": MIDNIGHT, "only": "modes"}
    options |= {"history": history, "older_history": older}
    _none, modes = await ev.evaluate(s, sessions, **options)
    days = {m.key for m in mo.MODES if (m.market, m.term) == ("spot", "days")}
    for r in modes:
        assert (r.get("older") is not None) == (r["mode"] in days)
        if r["mode"] in days:
            assert (r["older"]["from"], r["older"]["to"]) == (mo.OLDER_FROM, mo.OLDER_TO)
    codes = {c["code"] for r in modes if r["mode"] == "spot_hours" for c in r["checks"]}
    assert "older_years" in codes and len(codes) == 7
    assert "2020-2023" in "".join(ev.describe_mode(r) for r in modes)

    async with sessions() as session:
        stored = await drepo.newest_records(session, "spot", mo.MODES_VERSION)
        assert {f"mode:{k}@2020" for k in days} <= set(stored)
        json.dumps(stored["mode:spot_hours"].details, allow_nan=False)
        passed = await mrepo.passed_reports(session, mo.MODES_VERSION)
        assert not any("@" in k for k in passed)

    older.fail = "must not be asked again"
    _none, again = await ev.evaluate(s, sessions, **options)
    assert [r.get("older") for r in again] == [r.get("older") for r in modes]

    # a rule that is added later is measured on its own; the others keep what they have
    async with sessions() as session, session.begin():
        one = text("DELETE FROM setup_records WHERE strategy_key = 'mode:spot_hours_weak@2020'")
        await session.execute(one)
    older.fail = None
    measured: list[Any] = []
    whole = ev.evaluate_modes

    async def spy(*args: Any) -> Any:
        measured.append(args[6] if len(args) > 6 else None)
        return await whole(*args)

    monkeypatch.setattr(ev, "evaluate_modes", spy)
    _none, added = await ev.evaluate(s, sessions, **options)
    assert {"spot_hours_weak"} in measured
    assert [r.get("older") for r in added] == [r.get("older") for r in modes]
    older.fail = "must not be asked again"

    # without it the weekly test goes on
    async with sessions() as session, session.begin():
        await session.execute(text("DELETE FROM setup_records WHERE strategy_key LIKE '%@2020'"))
    _none, alone = await ev.evaluate(s, sessions, **options)
    assert len(alone) == len(modes) and all(r.get("older") is None for r in alone)


async def test_too_few_coins_are_no_record(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    history: Any = History(0.0, MIDNIGHT)
    history.h1 = dict(list(history.h1.items())[:5])
    async with sessions() as session:
        a = await ev.assumptions_from(session, settings(tmp_path))
    with pytest.raises(HistoryError):
        await ev.evaluate(
            settings(tmp_path), sessions, assumptions=a, markets=("spot",), end=MIDNIGHT, history=history
        )
    async with sessions() as session:
        assert await drepo.newest_records(session, "spot") == {}


def test_nothing_runs_while_the_engine_is_switched_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(ev, "get_settings", lambda: Settings(VALTRIXO_DATA_DIR=str(tmp_path)))
    assert ev.main([]) == 0
    assert "DECISION_ENGINE_ENABLED" in capsys.readouterr().out


INSERT = """
INSERT INTO signals (asset_id, strategy_id, setup_key, direction, market, side, state, score, score_breakdown,
                     current_price, timeframe_confirmation, indicator_snapshot, explanation, invalidation,
                     data_as_of, expires_at, exit_plan, source)
SELECT a.id, s.id, 'k' || x.state, 'BUY', 'spot', 'long', x.state, 80, '{}', 1, '{}', '{}', 'test', '{}',
       now(), now() + interval '1 day', '{}', 'engine'
FROM assets a, strategies s, (VALUES ('PENDING_ENTRY'), ('INVALIDATED'), ('TRIGGERED')) AS x(state)
WHERE s.name = 'migration_test'
"""


def test_the_migration_can_be_undone_and_redone_with_signals_in_place(migrated_db: str) -> None:
    async def run(*statements: str) -> list[Any]:
        engine = create_engine(Settings(DATABASE_URL=TEST_DATABASE_URL))
        try:
            async with engine.begin() as c:
                for q in statements:
                    result = await c.execute(text(q))
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    clean = (
        "ALTER TABLE signal_events DISABLE TRIGGER USER",
        "DELETE FROM signal_events",
        "ALTER TABLE signal_events ENABLE TRIGGER USER",
        "DELETE FROM trading_journal",
        "DELETE FROM signals",
        "TRUNCATE market_candles",
        "DELETE FROM assets",
        "DELETE FROM strategies WHERE name = 'migration_test'",
    )
    asyncio.run(run(*clean))
    asyncio.run(
        run(
            "INSERT INTO assets (symbol, base_asset, quote_asset, exchange_status, is_spot_trading_allowed, "
            "base_asset_precision, quote_asset_precision) VALUES ('AAAUSDT','AAA','USDT','TRADING',true,8,8)",
            "INSERT INTO strategies (name, version) VALUES ('migration_test', '1')",
            INSERT,
        )
    )
    cfg = Config(str(ENGINE_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    states = "SELECT setup_key, state FROM signals ORDER BY setup_key"
    try:
        command.downgrade(cfg, "0009")
        assert [tuple(r) for r in asyncio.run(run(states))] == [
            ("kINVALIDATED", "EXPIRED"),
            ("kPENDING_ENTRY", "EXPIRED"),
            ("kTRIGGERED", "TRIGGERED"),
        ]
    finally:
        command.upgrade(cfg, "head")
    rows = asyncio.run(run("SELECT count(*), count(*) FILTER (WHERE source = 'strategy') FROM signals"))
    assert tuple(rows[0]) == (3, 3)
    asyncio.run(run(*clean))
