"""Weekly training: collect history, validate, register, and switch a model on only if it earned it.

    python -m valtrixo.forecast.train                    # both markets, all horizons
    python -m valtrixo.forecast.train --market spot --horizons 1H,4H
    python -m valtrixo.forecast.train --dry-run          # print the results, register nothing

Runs as its own low-priority process (deploy/vps/valtrixo-train.service), never inside the worker. Nothing is
trained unless FORECAST_MODEL_ENABLED is on; ``--dry-run`` works without it.

The newest verdict decides. A model that passes becomes ``active``; one that fails is kept as ``candidate``:
the worker records its forecasts for comparison, but the baseline stays in charge. Either way the previous
model of that market and horizon is retired.

Next to it a second model is trained that only says higher or lower (``forecast.side``). It never takes a
horizon over, so it is always ``candidate``; whether its direction was proven is in its validation results.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import fcntl
import gc
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.core.timeframes import DAY_MS, HOUR_MS, Timeframe, ms_to_datetime, now_ms
from valtrixo.db import forecast_repo as fcrepo
from valtrixo.db.session import create_engine, session_factory
from valtrixo.forecast import features as ft
from valtrixo.forecast import model as fm
from valtrixo.forecast import side as sd
from valtrixo.forecast.baseline import SIDE, TRAINED, Horizon
from valtrixo.forecast.history import BTC, Collected, History, HistoryError, in_spans
from valtrixo.forecast.store import ModelStore, status_path

log = logging.getLogger("valtrixo.forecast.train")

MARKETS = ("spot", "futures")
# Reference times used for training and testing. 1H and 4H forecasts are issued every hour; every fifth hour
# is plenty to learn from and passes through all hours of the day.
STEP_HOURS = {Horizon.H1: 5, Horizon.H4: 5, Horizon.H24: 4, Horizon.D3: 12, Horizon.D7: 24}
HOURLY_WARMUP_DAYS = 45  # the 1000 hours a row looks back
DAILY_WARMUP_DAYS = 260  # the 200-day average, and the age and volume that decide membership
FUNDING_WARMUP_DAYS = 9
MIN_COINS = 10
LIVE_DAYS = 60  # how far back the live record of a model is checked
LIVE_MIN_TIMES = 30


@dataclass(frozen=True, slots=True)
class Coin:
    rows: ft.Rows
    outcome: dict[Horizon, ft.F64]


def reference_times(start: int, end: int, horizons: Sequence[Horizon]) -> ft.I64:
    hours = np.arange(-(-start // HOUR_MS), end // HOUR_MS, dtype=np.int64)
    wanted = np.zeros(len(hours), dtype=bool)
    for step in {STEP_HOURS[h] for h in horizons}:
        wanted |= hours % step == 0
    return hours[wanted] * HOUR_MS


def assemble(coins: Sequence[Coin], horizon: Horizon) -> fm.Samples:
    """All coins' rows for one horizon whose outcome is known."""
    x, y, sigma, ref = [], [], [], []
    for c in coins:
        keep = (c.rows.refs // HOUR_MS % STEP_HOURS[horizon] == 0) & np.isfinite(c.outcome[horizon])
        x.append(c.rows.x[keep])
        y.append(c.outcome[horizon][keep])
        sigma.append(c.rows.sigma[horizon][keep])
        ref.append(c.rows.refs[keep])
    return fm.Samples(np.concatenate(x), np.concatenate(y), np.concatenate(sigma), np.concatenate(ref))


async def load_coins(history: History, found: Collected, horizons: Sequence[Horizon]) -> list[Coin]:
    """Features and outcomes of every coin, for the months it belonged to the universe."""
    market, start, end = found.market, found.start, found.end
    hourly_from, daily_from = start - HOURLY_WARMUP_DAYS * DAY_MS, start - DAILY_WARMUP_DAYS * DAY_MS
    dead = set(found.delisted)
    refs = reference_times(start, end, horizons)
    btc_h1 = await history.bars(market, BTC, Timeframe.H1, hourly_from, end, False)
    btc_d1 = await history.bars(market, BTC, Timeframe.D1, daily_from, end, False)
    coins: dict[str, Coin] = {}

    async def load(symbol: str) -> None:
        gone = symbol in dead
        h1 = await history.bars(market, symbol, Timeframe.H1, hourly_from, end, gone)
        d1 = await history.bars(market, symbol, Timeframe.D1, daily_from, end, gone)
        funding = None
        if market == "futures":
            funding = await history.funding(symbol, start - FUNDING_WARMUP_DAYS * DAY_MS, end, gone)
        mine = refs[in_spans(refs, found.spans[symbol])]
        rows = await asyncio.to_thread(ft.build, market, h1, d1, btc_h1, btc_d1, mine, funding=funding)
        if len(rows.refs):
            coins[symbol] = Coin(rows, {h: ft.outcomes(h1, rows.refs, h) for h in horizons})

    symbols = sorted(found.spans)
    failed = await history.each("candle per jam", symbols, load, 3)
    found.skipped.update(failed)
    if len(failed) > 0.1 * len(symbols):
        raise HistoryError(
            f"{len(failed)} dari {len(symbols)} koin gagal diunduh: {next(iter(failed.values()))}"
        )
    return [coins[s] for s in sorted(coins)]


@dataclass(frozen=True, slots=True)
class Result:
    market: str
    horizon: Horizon
    verdict: fm.Verdict
    model: fm.QuantileModel
    data_from: int
    data_to: int
    rows: int


def train_horizon(
    coins: Sequence[Coin],
    market: str,
    horizon: Horizon,
    end: int,
    *,
    threads: int = 0,
    progress: Callable[[str], None] = lambda _t: None,
) -> Result:
    samples = assemble(coins, horizon)
    names = ft.names(market)
    oos = fm.walk_forward(samples, horizon, names, end, threads=threads, progress=progress)
    verdict = fm.judge(oos, horizon, market)
    progress("model akhir")
    model, data_from, data_to = fm.final_fit(samples, horizon, names, end, threads=threads)
    return Result(market, horizon, verdict, model, data_from, data_to, len(samples))


@dataclass(frozen=True, slots=True)
class SideResult:
    market: str
    horizon: Horizon
    verdict: sd.SideVerdict
    model: sd.SideModel
    data_from: int
    data_to: int
    rows: int


def train_side(
    coins: Sequence[Coin],
    market: str,
    horizon: Horizon,
    end: int,
    *,
    threads: int = 0,
    progress: Callable[[str], None] = lambda _t: None,
) -> SideResult:
    samples = assemble(coins, horizon)
    names = ft.names(market)
    oos = sd.walk_forward(samples, horizon, names, end, threads=threads, progress=progress)
    verdict = sd.judge(oos, horizon, market)
    progress("model arah akhir")
    model, data_from, data_to = sd.final_fit(samples, horizon, names, end, threads=threads)
    return SideResult(market, horizon, verdict, model, data_from, data_to, len(samples))


def side_with_live_record(verdict: sd.SideVerdict, live: fcrepo.LiveRecord | None) -> sd.SideVerdict:
    """A direction that was proven on history counts as unproven again when the predictions issued since
    are not right more often than half the time and than the commoner side."""
    if live is None or live.directional_times < LIVE_MIN_TIMES or live.direction_accuracy is None:
        return verdict
    if live.direction_accuracy > max(0.5, live.always_one_way or 0.5):
        return verdict
    return replace(verdict, passed=False, reasons=[*verdict.reasons, "live_not_right"])


def with_live_record(verdict: fm.Verdict, live: fcrepo.LiveRecord | None) -> fm.Verdict:
    """A model that does worse than the baseline on real, already issued forecasts is not used, whatever the
    history says."""
    if live is None or live.times < LIVE_MIN_TIMES:
        return verdict
    reasons = list(verdict.reasons)
    if live.skill_pct <= 0:
        reasons.append("live_not_better")
    if (
        verdict.direction_passed
        and live.direction_accuracy is not None
        and live.always_one_way is not None
        and live.directional_times >= LIVE_MIN_TIMES
        and live.direction_accuracy <= max(0.5, live.always_one_way)
    ):
        reasons.append("live_claims_not_better")
    passed = not reasons
    return replace(
        verdict, passed=passed, direction_passed=passed and verdict.direction_passed, reasons=reasons
    )


async def register(
    sessions: async_sessionmaker[AsyncSession], store: ModelStore, r: Result, found: Collected, version: str
) -> fm.Verdict:
    """Save the model file and put the model in the registry, active or candidate."""
    async with sessions() as session, session.begin():
        since = ms_to_datetime(now_ms() - LIVE_DAYS * DAY_MS)
        live = await fcrepo.live_record(session, r.market, r.horizon.value, TRAINED, since)
        verdict = with_live_record(r.verdict, live)
        saved = store.save(
            f"{r.market}-{r.horizon.value}-{version}", r.model, {"features": list(ft.names(r.market))}
        )
        await fcrepo.add_trained_model(
            session,
            {
                "key": TRAINED,
                "version": version,
                "market": r.market,
                "horizon": r.horizon.value,
                "status": "active" if verdict.passed else "candidate",
                "params": saved
                | {
                    "spec": fm.SPEC_VERSION,
                    "rounds": fm.ROUNDS,
                    "leaves": fm.PARAMS["num_leaves"],
                    "learning_rate": fm.PARAMS["learning_rate"],
                    "calibration_days": fm.CALIBRATION_DAYS,
                    "scale": round(
                        r.model.scale_centered if verdict.direction_passed else r.model.scale_flat, 4
                    ),
                    "rows": r.rows,
                    "coins": len(found.spans),
                    "delisted_coins": len(found.delisted),
                    "delisted_known": found.delisted_known,
                },
                "features": list(ft.names(r.market)),
                "data_from": ms_to_datetime(r.data_from),
                "data_to": ms_to_datetime(r.data_to),
                "validation": verdict.to_dict(),
                "activated_at": datetime.now(UTC) if verdict.passed else None,
            },
        )
    return verdict


async def register_side(
    sessions: async_sessionmaker[AsyncSession], store: ModelStore, r: SideResult, found: Collected, run: str
) -> sd.SideVerdict:
    version = f"{sd.SPEC_VERSION}-{run}"
    names = list(ft.names(r.market))
    async with sessions() as session, session.begin():
        since = ms_to_datetime(now_ms() - LIVE_DAYS * DAY_MS)
        live = await fcrepo.live_record(session, r.market, r.horizon.value, SIDE, since)
        verdict = side_with_live_record(r.verdict, live)
        saved = store.save(f"{r.market}-{r.horizon.value}-side-{version}", r.model, {"features": names})
        await fcrepo.add_trained_model(
            session,
            {
                "key": SIDE,
                "version": version,
                "market": r.market,
                "horizon": r.horizon.value,
                "status": "candidate",  # the one active place per horizon is for the range
                "params": saved
                | {
                    "spec": sd.SPEC_VERSION,
                    "rounds": sd.ROUNDS,
                    "leaves": sd.PARAMS["num_leaves"],
                    "learning_rate": sd.PARAMS["learning_rate"],
                    "ridge": sd.RIDGE,
                    "rows": r.rows,
                    "coins": len(found.spans),
                    "delisted_coins": len(found.delisted),
                    "delisted_known": found.delisted_known,
                },
                "features": names,
                "data_from": ms_to_datetime(r.data_from),
                "data_to": ms_to_datetime(r.data_to),
                "validation": verdict.to_dict(),
                "activated_at": None,
            },
        )
    return verdict


# ------------------------------------------------------------------------------------------------- run
class Status:
    """Progress for the dashboard and the journal, in a small file next to the models."""

    def __init__(self, data_dir: str | Path, *, write: bool = True, name: str = "training") -> None:
        self.path = status_path(data_dir, name)
        self.write = write
        self.data: dict[str, Any] = {
            "state": "running",
            "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "stage": "mulai",
            "error": None,
        }

    def stage(self, text: str) -> None:
        self.data["stage"] = text
        self._save()
        log.info("train.stage", extra=ctx(stage=text))

    def finish(self, error: str | None) -> None:
        self.data |= {
            "state": "failed" if error else "done",
            "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "error": error,
        }
        self._save()

    def _save(self) -> None:
        if not self.write:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        tmp = self.path.with_suffix(".part")
        tmp.write_text(json.dumps(self.data))
        tmp.replace(self.path)


def describe(r: Result, verdict: fm.Verdict) -> str:
    v = verdict
    accuracy = f"{v.direction_accuracy * 100:.1f}%" if v.direction_accuracy is not None else "-"
    return (
        f"{r.market:<7} {r.horizon.value:<3} skill {v.skill_pct:+.2f}% (batas bawah {v.skill_low_pct:+.2f}%) "
        f"cakupan {v.coverage * 100:.1f}% dari {v.forecasts} forecast, {v.times} waktu | "
        f"arah: median {v.median_skill_pct:+.2f}% akurasi {accuracy} | "
        f"{'AKTIF' if v.passed else 'tidak lolos: ' + ', '.join(v.reasons)}"
        f"{', arah lolos' if v.direction_passed else ', arah tidak lolos: ' + ', '.join(v.direction_reasons)}"
    )


def describe_side(r: SideResult, v: sd.SideVerdict) -> str:
    bands = ", ".join(f"{b.low * 100:.0f}%+ benar {b.right * 100:.1f}%" for b in v.bands)
    return (
        f"{r.market:<7} {r.horizon.value:<3} naik/turun benar {v.right * 100:.1f}% (batas bawah "
        f"{v.right_low * 100:.1f}%, satu arah terus {v.always_one_way * 100:.1f}%) dari {v.cases} tebakan, "
        f"{v.times} waktu | {bands} | gerak rata-rata {v.gain_pct:+.3f}%, biaya {v.cost_pct:.2f}% | "
        f"{'TERBUKTI' if v.passed else 'belum terbukti: ' + ', '.join(v.reasons)}"
    )


async def train(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession] | None,
    *,
    markets: Sequence[str] = MARKETS,
    horizons: Sequence[Horizon] = tuple(Horizon),
    end: int | None = None,
    history: History | None = None,
    threads: int = 0,
    status: Status | None = None,
) -> list[tuple[Result, fm.Verdict]]:
    """Train and validate; with ``sessions`` also register. Returns the results of the
    range models with their final verdicts."""
    end = end if end is not None else now_ms() // DAY_MS * DAY_MS
    start = end - settings.forecast_train_days * DAY_MS
    run = f"{datetime.now(UTC):%Y%m%d%H%M%S}"
    version = f"{fm.SPEC_VERSION}-{run}"
    status = status or Status(settings.data_dir, write=False)
    store = ModelStore(settings.data_dir)
    own = history is None
    history = history or History(settings)
    out: list[tuple[Result, fm.Verdict]] = []
    try:
        for market in markets:
            if market == "futures" and not settings.futures_enabled:
                continue
            history.progress = lambda text, m=market: status.stage(f"{m}: {text}")  # type: ignore[misc]
            found = await history.collect(market, start, end, start - DAILY_WARMUP_DAYS * DAY_MS)
            if len(found.spans) < MIN_COINS:
                raise HistoryError(f"hanya {len(found.spans)} koin {market} yang punya histori cukup")
            release_memory()
            coins = await load_coins(history, found, horizons)
            for h in horizons:
                label = f"{market} {h.value}"
                release_memory()

                def report(text: str, at: str = label) -> None:
                    status.stage(f"{at}: {text}")

                try:
                    r = await asyncio.to_thread(
                        train_horizon,
                        coins,
                        market,
                        h,
                        end,
                        threads=threads,
                        progress=report,
                    )
                except fm.TooFewRowsError as exc:
                    log.warning("train.too_little_history", extra=ctx(slot=label, error=str(exc)))
                    continue
                verdict = r.verdict
                if sessions is not None:
                    verdict = await register(sessions, store, r, found, version)
                out.append((r, verdict))
                print(describe(r, verdict), flush=True)
                release_memory()
                try:
                    side = await asyncio.to_thread(
                        train_side, coins, market, h, end, threads=threads, progress=report
                    )
                except fm.TooFewRowsError as exc:
                    log.warning("train.too_little_history", extra=ctx(slot=f"{label} side", error=str(exc)))
                    continue
                checked = side.verdict
                if sessions is not None:
                    checked = await register_side(sessions, store, side, found, run)
                print(describe_side(side, checked), flush=True)
            del coins
    finally:
        if own:
            await history.aclose()
    return out


def release_memory() -> None:
    """Give freed memory back to the system. Without this the process keeps several times what it needs, on a
    server it shares with the scanner."""
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):  # not glibc
        ctypes.CDLL(None).malloc_trim(0)


def lock_history(data_dir: str) -> IO[str] | None:
    """Training and the decision engine's evaluation share the downloaded history: one of them at a time."""
    path = Path(data_dir) / "forecast" / "train.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    db = None if args.dry_run else create_engine(settings)
    status = Status(settings.data_dir, write=not args.dry_run)
    try:
        markets = MARKETS if args.market == "all" else (args.market,)
        await train(
            settings,
            session_factory(db) if db is not None else None,
            markets=markets,
            horizons=args.horizons,
            threads=args.threads,
            status=status,
        )
        status.finish(None)
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, HistoryError) else f"{type(exc).__name__}: {exc}"
        status.finish(message)
        log.exception("train.failed")
        return 1
    finally:
        if db is not None:
            await db.dispose()


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    p = argparse.ArgumentParser(prog="python -m valtrixo.forecast.train")
    p.add_argument("--market", choices=("all", *MARKETS), default="all")
    p.add_argument(
        "--horizons",
        type=lambda s: tuple(Horizon(x.strip().upper()) for x in s.split(",") if x.strip()),
        default=tuple(Horizon),
    )
    p.add_argument("--threads", type=int, default=0, help="0 = all cores")
    p.add_argument("--dry-run", action="store_true", help="print the results and register nothing")
    args = p.parse_args(argv)
    if not settings.forecast_model_enabled and not args.dry_run:
        print("FORECAST_MODEL_ENABLED belum true di .env, jadi tidak ada yang dilatih.")
        return 0
    lock = lock_history(settings.data_dir)
    if lock is None:
        print("Training lain masih berjalan.")
        return 0
    with lock:
        return asyncio.run(_run(settings, args))


if __name__ == "__main__":
    sys.exit(main())
