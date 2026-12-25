"""The regime tests on PostgreSQL: measured apart from the weekly evaluation, stored, judged and shown
(docs/REGIMES.md)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.conftest import ENGINE_ROOT
from tests.integration.test_ai_api import READ
from tests.integration.test_decision_evaluation import History
from tests.integration.test_forecast_models import settings as base_settings
from tests.integration.test_forecasts import MIDNIGHT
from tests.integration.test_opportunities import SCHEMA
from valtrixo.api.main import create_app
from valtrixo.core.config import Settings
from valtrixo.core.timeframes import DAY_MS, ms_to_datetime
from valtrixo.db import decision_repo as drepo
from valtrixo.db import mode_repo as mrepo
from valtrixo.db import opportunity_repo as orepo
from valtrixo.db.models import SetupRecord, StrategyPermit
from valtrixo.db.session import create_engine
from valtrixo.decision import evaluate as ev
from valtrixo.decision import modes as mo
from valtrixo.decision import permits as pm
from valtrixo.decision import regimes as rg
from valtrixo.decision import rules as dr
from valtrixo.decision.paper_service import PAPER_MODES, usable_reports
from valtrixo.forecast.history import HistoryError
from valtrixo.forecast.store import status_path

pytestmark = pytest.mark.integration
DAYS = 420  # enough for every strategy to trade, and a third of the time of three years


def settings(tmp_path: Path, **over: Any) -> Settings:
    return base_settings(tmp_path, **over).model_copy(update={"forecast_train_days": DAYS})


@pytest.fixture(autouse=True)
def _short_older_years(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test's coins have no candles of 2020: the 150 days before the others instead."""
    monkeypatch.setattr(mo, "OLDER_FROM", MIDNIGHT - (DAYS + 150) * DAY_MS)
    monkeypatch.setattr(mo, "OLDER_TO", MIDNIGHT - DAYS * DAY_MS)


async def assumptions(sessions: async_sessionmaker[AsyncSession], s: Settings) -> ev.Assumptions:
    async with sessions() as session:
        return await ev.assumptions_from(session, s)


async def count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as session:
        return len(list((await session.execute(select(model.id))).scalars()))


async def test_what_is_measured_is_the_engine_and_what_paper_may_run(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    s = settings(tmp_path)
    a = await assumptions(sessions, s)
    history: Any = History(0.5, MIDNIGHT)
    before: Any = History(0.5, MIDNIGHT)
    kwargs: dict[str, Any] = {"assumptions": a, "end": MIDNIGHT}
    rows, reports = await rg.run(s, sessions, history=history, older_history=before, **kwargs)

    names = {m: rg.measured(m) for m in ("spot", "futures")}
    for m, expected in names.items():
        assert set(dr.sources(m)) < set(expected)
        assert {r["strategy_key"] for r in rows if r["market"] == m} == set(expected)
    assert {mo.row_key(x) for x in mo.MODES if x.key in PAPER_MODES} < {*names["spot"], *names["futures"]}
    assert len(rows) == 6 * (len(names["spot"]) + len(names["futures"]))
    json.dumps(rows, allow_nan=False)
    for r in rows:
        assert r["verdict"] in ("passed", "candidate", "failed", "few") and set(r["checks"]) >= {"enough"}
        assert (r["from_ms"], r["to_ms"]) == (MIDNIGHT - DAYS * DAY_MS, MIDNIGHT)
        assert r["details"]["older"] is not None
        if r["strategy_key"] in ("mode:spot_weeks", "mode:futures_trend"):
            assert r["checks"]["better_than_random"] is None and r["verdict"] != "passed"
    busy = [r for r in rows if r["trades"] >= 60]
    assert len(busy) > 20 and any(r["random_r"] is not None for r in busy)

    # the short mode has its report next to those of the others, by the same conditions
    (short, *_), by_mode = reports, {r["mode"]: r for r in reports}
    assert set(by_mode) == {m.key for m in mo.MODES if m.apart} and short["mode"] == "futures_weak_short"
    assert {c["code"] for c in short["checks"]} == {
        "enough",
        "double_cost",
        "better_than_btc",
        "both_halves",
        "potential_right",
        "better_than_random",
    }
    assert short["older"]["from"] == mo.OLDER_FROM and short["trades"] < 60 and short["verdict"] == "failed"
    async with sessions() as session:
        stored = await drepo.newest_permits(session, pm.VERSION, rg.RECENT)
        assert len(stored) == len(rows)
        older = await drepo.newest_permits(session, pm.VERSION, rg.OLDER, "futures")
        assert len(older) == 6 * len(names["futures"])
        assert {o.data_to for o in older} == {ms_to_datetime(mo.OLDER_TO)}
        records = await drepo.newest_records(session, "futures", mo.MODES_VERSION)
        assert {"mode:futures_weak_short", "mode:futures_weak_short@2020"} <= set(records)
        # the modes of the weekly evaluation are measured for their cells only: no report of theirs changes
        assert not {mo.row_key(m) for m in mo.MODES if not m.apart} & set(records)

    # the second week: the older years are not asked for again, and a new set of rows is added
    first, reports_before = await count(sessions, StrategyPermit), await count(sessions, SetupRecord)
    before.fail = "must not be asked again"
    kwargs["markets"] = ("futures",)
    again, _reports = await rg.run(s, sessions, history=history, older_history=before, **kwargs)
    same = [r for r in rows if r["market"] == "futures"]
    assert [r["verdict"] for r in again] == [r["verdict"] for r in same]
    assert [r["checks"] for r in again] == [r["checks"] for r in same]
    assert await count(sessions, StrategyPermit) == first + len(same)
    assert await count(sessions, SetupRecord) == reports_before + len(by_mode)


async def test_without_the_older_years_nothing_is_more_than_a_candidate(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    s = settings(tmp_path, FUTURES_ENABLED=False)
    a = await assumptions(sessions, s)
    history: Any = History(0.5, MIDNIGHT)
    before: Any = History(0.5, MIDNIGHT)
    before.fail = "arsip tidak bisa dibuka"
    rows, reports = await rg.run(
        s, sessions, assumptions=a, end=MIDNIGHT, history=history, older_history=before
    )
    assert reports == [] and {r["market"] for r in rows} == {"spot"}
    assert all(r["checks"]["older_years"] is None and r["verdict"] != "passed" for r in rows)
    assert all(r["details"]["older"] is None for r in rows)


async def test_new_strategies_have_the_older_years_measured_once_more(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """As after an update that adds detectors: their older years are not there yet. While those cannot be
    had, the others keep what was measured before."""
    s = settings(tmp_path, FUTURES_ENABLED=False)
    a = await assumptions(sessions, s)
    before: Any = History(0.5, MIDNIGHT)
    kwargs: dict[str, Any] = {"assumptions": a, "end": MIDNIGHT, "older_history": before}
    rows, _ = await rg.run(s, sessions, history=History(0.5, MIDNIGHT), **kwargs)  # type: ignore[arg-type]
    new = dr.detectors("spot")
    assert len(new) == 2 and set(new) < {r["strategy_key"] for r in rows}
    async with sessions() as session, session.begin():
        await session.execute(delete(StrategyPermit).where(StrategyPermit.strategy_key.in_(new)))

    def older(found: list[dict[str, Any]]) -> dict[tuple[str, str], Any]:
        return {(r["strategy_key"], r["regime"]): r["details"]["older"] for r in found}

    before.fail = "arsip tidak bisa dibuka"
    without, _ = await rg.run(s, sessions, history=History(0.5, MIDNIGHT), **kwargs)  # type: ignore[arg-type]
    for (key, regime), found in older(without).items():
        assert (found is None) if key in new else (found == older(rows)[key, regime])
    before.fail = None
    again, _ = await rg.run(s, sessions, history=History(0.5, MIDNIGHT), **kwargs)  # type: ignore[arg-type]
    assert older(again) == older(rows)


async def test_too_few_coins_store_nothing(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    s = settings(tmp_path)
    a = await assumptions(sessions, s)
    history: Any = History(0.0, MIDNIGHT)
    history.h1 = dict(list(history.h1.items())[:5])
    with pytest.raises(HistoryError):
        await rg.run(s, sessions, assumptions=a, end=MIDNIGHT, history=history, markets=("spot",))
    assert await count(sessions, StrategyPermit) == 0


async def test_the_test_of_the_other_modes_is_the_same_with_and_without_it(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """The weekly evaluation after a run of the regime tests gives what it gave before, figure by figure, and
    PAPER still takes its modes from there only."""
    s = settings(tmp_path)
    a = await assumptions(sessions, s)
    options: dict[str, Any] = {"assumptions": a, "end": MIDNIGHT, "markets": ("futures",)}
    engine, modes = await ev.evaluate(s, None, history=History(0.5, MIDNIGHT), **options)  # type: ignore[arg-type]
    both: dict[str, Any] = {"history": History(0.5, MIDNIGHT), "older_history": History(0.5, MIDNIGHT)}
    await rg.run(s, sessions, **both, **options)
    async with sessions() as session, session.begin():  # as if it had passed
        await session.execute(
            text(
                """UPDATE setup_records SET details = details || '{"verdict": "proven", "checks": []}'::jsonb
                   WHERE strategy_key = 'mode:futures_weak_short'"""
            )
        )
    async with sessions() as session:
        passed = await mrepo.passed_reports(session, mo.MODES_VERSION)
        usable, _unproven = await usable_reports(session)
        assert "mode:futures_weak_short" in passed
        assert not {mo.row_key(m) for m in mo.MODES if m.key in PAPER_MODES} & set(usable)
    engine2, modes2 = await ev.evaluate(s, None, history=History(0.5, MIDNIGHT), **options)  # type: ignore[arg-type]
    assert modes == modes2 and [e.report for e in engine] == [e.report for e in engine2]
    assert [e.records for e in engine] == [e.records for e in engine2]


def test_nothing_runs_while_it_is_switched_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    off = Settings(VALTRIXO_DATA_DIR=str(tmp_path), DECISION_ENGINE_ENABLED=True)
    assert off.regime_tests_enabled is False
    monkeypatch.setattr(rg, "get_settings", lambda: off)
    assert rg.main([]) == 0 and "REGIME_TESTS_ENABLED" in capsys.readouterr().out
    assert not (tmp_path / "forecast").exists()


# ----------------------------------------------------------------------------------------------- the API
def cell(key: str, regime: str, verdict: str, **kw: Any) -> dict[str, Any]:
    kind = "trend" if regime in ("bullish", "bearish", "sideways") else "volatility"
    base = {
        "version": pm.VERSION,
        "period": rg.RECENT,
        "market": "futures",
        "strategy_key": key,
        "side": "short",
        "kind": kind,
        "regime": regime,
        "verdict": verdict,
        "trades": 100,
        "weeks": 40,
        "mean_r": 0.1,
        "low_r": 0.01,
        "win_rate": 0.4,
        "profit_factor": 1.2,
        "random_r": 0.0,
        "checks": {"enough": True, "better_than_random": None},
        "details": {"double_cost_r": 0.05},
        "from_ms": MIDNIGHT - DAYS * DAY_MS,
        "to_ms": MIDNIGHT,
    }
    return base | kw


async def shown(sessions: async_sessionmaker[AsyncSession], **options: Any) -> dict[str, Any]:
    app = create_app(Settings(API_READ_TOKEN=READ, API_WS_TICKET_SECRET="s" * 32, **options), sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        assert (await api.get("/api/regime/permits")).status_code == 401
        r = await api.get("/api/regime/permits", headers={"Authorization": f"Bearer {READ}"})
    assert r.status_code == 200, r.text
    got: dict[str, Any] = r.json()
    return got


async def test_the_page_shows_the_newest_verdict_of_every_cell(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    empty = await shown(sessions)
    assert empty["enabled"] is False and empty["permits"] == [] and empty["measured_at"] is None
    async with sessions() as session, session.begin():
        await drepo.add_permits(session, [cell("trend_1d_short", "bearish", "failed")])
        await drepo.add_permits(
            session,
            [
                cell("trend_1d_short", "high", "few"),
                cell("trend_1d_short", "bearish", "candidate"),
                cell("mode:futures_weak_short", "bearish", "failed"),
                cell("mode:futures_trend", "bearish", "candidate", side="both"),
                cell("trend_1d_short", "bearish", "passed", period=rg.OLDER),
                cell("trend_1d_short", "bearish", "passed", version="0"),
            ],
        )
        now = {"version": "1", "close": 1.0, "ema20": 1.0, "ema50": 1.0, "volatility_14d": 0.01}
        now |= {"volatility_ratio": 1.4, "trend": "bearish", "volatility": "high", "unstable": False}
        closes = ms_to_datetime(int(time.time() * 1000) // DAY_MS * DAY_MS)
        await orepo.add_regimes(session, [now | {"market": "futures", "closes_at": closes}])
    got = await shown(sessions, REGIME_TESTS_ENABLED=True)
    assert got["enabled"] is True and got["older_measured"] == ["futures"] and got["measured_at"]
    assert [(p["strategy_key"], p["regime"], p["verdict"]) for p in got["permits"]] == [
        ("mode:futures_trend", "bearish", "candidate"),
        ("mode:futures_weak_short", "bearish", "failed"),
        ("trend_1d_short", "bearish", "candidate"),
        ("trend_1d_short", "high", "few"),
    ]
    assert got["permits"][0]["strategy_name"].startswith("BTC dan ETH Futures")
    assert got["permits"][1]["strategy_name"] == "Futures SHORT saat BTC lemah"
    assert [(n["market"], n["trend"], n["volatility"]) for n in got["now"]] == [
        ("futures", "bearish", "high")
    ]


@pytest.mark.parametrize(
    ("said", "shown_as"),
    [
        ({"state": "running", "stage": "spot: 3/9", "error": None, "age_h": 0}, "running"),
        ({"state": "running", "stage": "spot: 3/9", "error": None, "age_h": 5}, None),  # it was cut off
        ({"state": "failed", "stage": "spot: 3/9", "error": "histori", "age_h": 5}, "failed"),
        ({"state": "done", "stage": "spot: 9/9", "error": None, "age_h": 0}, None),
        (None, None),
    ],
)
async def test_the_page_says_that_a_run_is_going_on(
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    said: dict[str, Any] | None,
    shown_as: str | None,
) -> None:
    if said is not None:
        at = datetime.now(UTC) - timedelta(hours=said["age_h"])
        path = status_path(tmp_path, "regimes")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(said | {"updated_at": at.isoformat(timespec="seconds")}))
    run = (await shown(sessions, VALTRIXO_DATA_DIR=str(tmp_path)))["run"]
    assert (run and run["state"]) == shown_as
    if run:
        assert (run["stage"], run["error"]) == ("spot: 3/9", said and said["error"])


# ---------------------------------------------------------------------------------------- the migration
def test_the_migration_adds_one_table_and_leaves_the_rest_alone(migrated_db: str) -> None:
    config = Config(str(ENGINE_ROOT / "alembic.ini"))
    config.attributes["database_url"] = migrated_db

    async def schema() -> set[tuple[str, ...]]:
        db = create_engine(Settings(DATABASE_URL=migrated_db))
        async with db.connect() as c:
            rows = (await c.execute(text(SCHEMA))).all()
        await db.dispose()
        return {tuple(str(x) for x in r) for r in rows}

    command.downgrade(config, "0020")  # without what came later
    whole = asyncio.run(schema())
    ours = {x for x in whole if x[1] == "strategy_permits" or "strategy_permits" in x[2]}
    assert len(ours) > 20
    command.stamp(config, "0019")  # as if it had stopped halfway: the table is there already
    command.upgrade(config, "0020")
    assert asyncio.run(schema()) == whole
    command.downgrade(config, "0019")
    assert asyncio.run(schema()) == whole - ours
    command.upgrade(config, "0020")
    assert asyncio.run(schema()) == whole
    command.upgrade(config, "head")
