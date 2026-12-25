"""deploy/vps/regime-tests.sh against stand-ins for the server: what ``status`` says."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "deploy" / "vps" / "regime-tests.sh"


@pytest.fixture
def server(tmp_path: Path) -> Path:
    engine, units, programs = tmp_path / "engine", tmp_path / "units", tmp_path / "bin"
    (engine / "valtrixo" / "decision").mkdir(parents=True)
    (engine / "valtrixo" / "decision" / "regimes.py").touch()
    units.mkdir()
    (units / "valtrixo-regimes.service").touch()
    programs.mkdir()
    for name, body in {
        "id": "echo 0",
        "systemctl": "echo activating; exit 3",
        "runuser": 'case "$*" in *to_regclass*) echo t ;; *) cat >/dev/null; echo "Hasil      : -" ;; esac',
    }.items():
        (programs / name).write_text(f"#!/bin/bash\n{body}\n")
        (programs / name).chmod(0o755)
    text = SCRIPT.read_text().replace("ENGINE=/opt/valtrixo/services/engine", f"ENGINE={engine}")
    (tmp_path / "script.sh").write_text(text.replace("/etc/systemd/system/", f"{units}/"))
    return tmp_path


@pytest.mark.parametrize("setting", ["{root}/kept", "kept", None])
def test_status_reads_the_progress_where_the_engine_writes_it(server: Path, setting: str | None) -> None:
    lines = ["REGIME_TESTS_ENABLED=true"]
    if setting is not None:
        lines.append("VALTRIXO_DATA_DIR=" + setting.format(root=server))
    (server / "engine" / ".env").write_text("\n".join(lines) + "\n")
    folder = {None: "engine/data", "kept": "engine/kept"}.get(setting, "kept")
    path = server / folder / "forecast" / "regimes.json"
    path.parent.mkdir(parents=True)
    progress = {
        "state": "running",
        "stage": "spot 2020-2023: candle 3/9",
        "error": None,
        "updated_at": "2026-12-25T04:00:00+00:00",
    }
    path.write_text(json.dumps(progress))
    env = os.environ | {"PATH": f"{server / 'bin'}:{os.environ['PATH']}"}
    command = ["/bin/bash", str(server / "script.sh"), "status"]
    done = subprocess.run(command, capture_output=True, text=True, env=env, check=True)  # noqa: S603
    assert "Saklar     : true" in done.stdout
    assert "Proses     : sedang menghitung" in done.stdout
    assert "Terakhir   : sedang dihitung, spot 2020-2023: candle 3/9 (25 Dec 2026 11:00 WIB)" in done.stdout
