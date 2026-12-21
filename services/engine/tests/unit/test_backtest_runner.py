"""Grid, out-of-sample and walk-forward modes, end to end through the archive loader and the CLI."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import numpy as np
import pytest

from tests.synthetic import trending_15m
from tests.unit.test_archive import FakeArchive
from valtrixo.backtest import cli
from valtrixo.backtest.archive import ArchiveFile, BinanceArchive
from valtrixo.backtest.optimize import GridSpec, summarize_plan
from valtrixo.backtest.runner import BacktestRequest, execute
from valtrixo.signals.bars import Bars
from valtrixo.signals.exits import PRESETS

START = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1000)
SMALL_GRID = {
    "stop_pcts": [0.03, 0.05],
    "tp1_pcts": [0.03, 0.05],
    "trail_pcts": [None],
    "max_hold_hours": [48],
}


def publish(srv: FakeArchive, symbol: str, bars: Bars, market: str = "spot") -> None:
    months: dict[str, list[str]] = {}
    for i in range(len(bars)):
        ot = int(bars.open_time[i])
        key = datetime.fromtimestamp(ot / 1000, UTC).strftime("%Y-%m")
        months.setdefault(key, []).append(
            f"{ot},{bars.open[i]:.8f},{bars.high[i]:.8f},{bars.low[i]:.8f},{bars.close[i]:.8f},"
            f"{bars.volume[i]:.4f},{ot + 899_999},0,0,0,0,0"
        )
    header = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,"
    header += "taker_buy_quote_volume,ignore\n"
    for month, lines in months.items():
        text = "\n".join(lines) + "\n"
        srv.add(
            ArchiveFile(symbol, "15m", "monthly", month, market),
            header + text if market == "futures" else text,
        )


def publish_funding(srv: FakeArchive, symbol: str, bars: Bars, rate: float) -> None:
    """A settlement every 8 hours at a fixed rate, in the archive's fundingRate format."""
    months: dict[str, list[str]] = {}
    for ot in bars.open_time[::32].tolist():  # 32 x 15m = 8 h
        key = datetime.fromtimestamp(ot / 1000, UTC).strftime("%Y-%m")
        months.setdefault(key, []).append(f"{ot},8,{rate}")
    for month, lines in months.items():
        text = "calc_time,funding_interval_hours,last_funding_rate\n" + "\n".join(lines) + "\n"
        srv.add(ArchiveFile(symbol, "fundingRate", "monthly", month, "futures"), text)


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> BinanceArchive:
    srv = FakeArchive()
    n = 96 * 240  # 2024-01-01 to 2024-08-27
    publish(srv, "BTCUSDT", trending_15m(n, seed=11, start=START))
    publish(srv, "ETHUSDT", trending_15m(n, seed=12, start=START))
    publish(srv, "SOLUSDT", trending_15m(n, seed=13, start=START))
    client = httpx.Client(transport=httpx.MockTransport(srv.handler))
    return BinanceArchive("https://data.binance.vision", tmp_path_factory.mktemp("data"), client=client)


def req(**kw: object) -> BacktestRequest:
    base: dict[str, object] = dict(
        strategy="pullback",
        symbols=["ETHUSDT", "SOLUSDT"],
        start=date(2024, 3, 15),
        end=date(2024, 8, 20),
        grid=SMALL_GRID,
    )
    base.update(kw)
    return BacktestRequest(**base)  # type: ignore[arg-type]


def test_historical_run(archive: BinanceArchive) -> None:
    out = execute(req(), archive, today=date(2025, 1, 1))
    m = out["metrics"]
    assert m["trades"] > 0 and out["symbols_tested"] == ["ETHUSDT", "SOLUSDT"]
    assert set(out["data_quality"]) == {"ETHUSDT", "SOLUSDT", "BTCUSDT"}
    assert len(out["data_fingerprint"]) == 64
    res = out["result"]
    assert all(t.entry_time >= int(datetime(2024, 3, 15, tzinfo=UTC).timestamp() * 1000) for t in res.trades)
    assert np.all(np.diff(res.equity_time) > 0)


def test_grid_ranks_and_warns(archive: BinanceArchive) -> None:
    out = execute(req(mode="grid"), archive, today=date(2025, 1, 1))
    assert len(out["grid"]) == 4
    scores = [r["score"] for r in out["grid"]]
    assert scores == sorted(scores, reverse=True)
    assert out["chosen_label"] == out["grid"][0]["label"]
    assert any("terlalu optimis" in n for n in out["notes"])


def test_out_of_sample_and_walk_forward(archive: BinanceArchive) -> None:
    oos = execute(
        req(mode="out_of_sample", options={"in_sample_fraction": 0.6}), archive, today=date(2025, 1, 1)
    )
    assert oos["split_ms"] > int(datetime(2024, 3, 15, tzinfo=UTC).timestamp() * 1000)
    assert all(t.entry_time >= oos["split_ms"] for t in oos["result"].trades)
    wf = execute(
        req(mode="walk_forward", options={"folds": 3, "train_folds": 2}), archive, today=date(2025, 1, 1)
    )
    assert len(wf["folds"]) == 3
    for f in wf["folds"]:
        assert f["train_start_ms"] < f["test_start_ms"] < f["test_end_ms"]
    first_test = wf["folds"][0]["test_start_ms"]
    assert all(t.entry_time >= first_test for t in wf["result"].trades)


def test_request_validation() -> None:
    for bad in (
        dict(mode="yolo"),
        dict(symbols=[]),
        dict(symbols=["btc-usd"]),
        dict(end=date(2024, 1, 1)),
        dict(preset="moon", exit_plan=None),
        dict(risk={"leverage": 10}),
        dict(strategy="nope"),
    ):
        with pytest.raises(ValueError):
            req(**bad).validate()
    r = BacktestRequest.from_dict(req(preset="patient").to_dict())
    assert r.plan() == PRESETS["patient"] and r.config().exit_plan.max_hold_hours == 168
    with pytest.raises(ValueError, match="kombinasi"):
        GridSpec(
            stop_pcts=tuple(x / 100 for x in range(1, 21)), tp1_pcts=tuple(x / 100 for x in range(1, 21))
        ).plans()
    assert (
        summarize_plan(PRESETS["standard"])
        == "stop -5%, +5% tutup 50%, +10% tutup 30%, trail 4%, maks 48 jam"
    )


def test_cli_run_writes_json(
    archive: BinanceArchive,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("VALTRIXO_DATA_DIR", str(archive.root.parent))
    from valtrixo.core.config import get_settings

    get_settings.cache_clear()
    out_file = tmp_path / "r.json"
    code = cli.main(
        [
            "run",
            "--strategy",
            "breakout",
            "--symbols",
            "ETHUSDT",
            "--start",
            "2024-03-15",
            "--end",
            "2024-08-20",
            "--offline",
            "--json",
            str(out_file),
        ]
    )
    get_settings.cache_clear()
    assert code == 0
    data = json.loads(out_file.read_text())
    assert "metrics" in data and "trades" in data
    assert "Win rate" in capsys.readouterr().out


def test_new_strategies_holdout_and_pattern_report(archive: BinanceArchive) -> None:
    for key in ("pullback_1h", "mean_reversion", "candle_trend"):
        out = execute(req(strategy=key, preset="default"), archive, today=date(2025, 1, 1))
        assert out["metrics"]["expectancy_r_gross"] is not None or out["metrics"]["trades"] == 0, key
        assert out["result"].config.exit_plan.stop_mode in ("atr", "structure")
    grid_atr = {
        "stop_mode": "atr",
        "atr_mults": [1.5, 2.5],
        "tp1_rs": [1.0, 2.0],
        "trail_pcts": [None],
        "max_hold_hours": [48],
    }
    wf = execute(
        req(
            strategy="pullback_1h",
            preset="default",
            mode="walk_forward",
            grid=grid_atr,
            options={"folds": 2, "train_folds": 1, "holdout_days": 30},
        ),
        archive,
        today=date(2025, 1, 1),
    )
    hold = wf["holdout"]
    assert hold["end_ms"] - hold["start_ms"] == 30 * 86_400_000
    assert all(t.entry_time < hold["start_ms"] for t in wf["result"].trades)
    assert "ATR" in hold["plan_label"] and any("tidak dipakai untuk memilih" in n for n in wf["notes"])
    rep = execute(
        req(strategy="candle", mode="pattern_report", options={"barrier_pct": 2, "horizon_hours": 24}),
        archive,
        today=date(2025, 1, 1),
    )
    rows = rep["pattern_report"]["rows"]
    assert rows[0]["pattern"] == "setiap jam (pembanding)" and rows[0]["count"] > 1000
    assert any(r["pattern"] == "bullish engulfing" for r in rows)
    assert (
        rep["result"].trades == []
        and rep["metrics"]["patterns_found"] == rep["pattern_report"]["patterns_found"]
    )
    with pytest.raises(ValueError, match="60 hari"):
        execute(
            req(mode="grid", grid=SMALL_GRID, options={"holdout_days": 150}), archive, today=date(2025, 1, 1)
        )


def test_futures_shorts_with_funding(tmp_path: Path) -> None:
    srv = FakeArchive()
    n = 96 * 240
    for sym, seed in (("BTCUSDT", 21), ("ETHUSDT", 22), ("SOLUSDT", 23)):
        bars = trending_15m(n, seed=seed, start=START, drift=-0.0002, period=288, wave=0.05, noise=0.006)
        publish(srv, sym, bars, "futures")
        publish_funding(srv, sym, bars, 0.0001)
    client = httpx.Client(transport=httpx.MockTransport(srv.handler))
    fut = BinanceArchive("https://data.binance.vision", tmp_path, client=client)
    with pytest.raises(ValueError, match="hanya untuk market spot"):
        BacktestRequest(
            "golden_cross", ["ETHUSDT"], date(2024, 1, 1), date(2024, 6, 1), market="futures"
        ).validate()
    with pytest.raises(ValueError, match="strategi short"):
        execute(req(strategy="pullback_1h_short"), fut, today=date(2025, 1, 1))
    out = execute(
        req(strategy="pullback_1h_short", preset="default", market="futures"), fut, today=date(2025, 1, 1)
    )
    trades = out["result"].trades
    assert trades and all(t.side == -1 for t in trades)
    assert out["metrics"]["market"] == "futures" and out["result"].config.fee_rate_pct == 0.05
    assert out["result"].config.maker_fee_pct == 0.02
    assert out["metrics"]["total_funding"] < 0  # shorts receive a positive funding rate
    assert any("Futures" in note for note in out["notes"])
    assert any("/data/futures/um/monthly/fundingRate/ETHUSDT/" in r for r in srv.requests)
    longs = execute(
        req(strategy="pullback_1h", preset="default", market="futures"), fut, today=date(2025, 1, 1)
    )
    assert longs["result"].trades == []  # no longs in a falling market
