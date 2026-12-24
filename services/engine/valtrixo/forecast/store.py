"""Model files and the training status file. The registry row in the database holds a model file's name and
fingerprint; a file that is missing or was changed is refused.

LightGBM is imported only when a model is saved or loaded, so the worker and the API run without it."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from valtrixo.forecast.model import QuantileModel
    from valtrixo.forecast.side import SideModel


class ModelFileError(RuntimeError):
    pass


class ModelStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "forecast" / "models"

    def save(self, name: str, model: QuantileModel | SideModel, extra: dict[str, Any]) -> dict[str, str]:
        """Write the model; returns what the registry needs to find and check it."""
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
            raise ValueError(f"bad model name {name!r}")
        body = gzip.compress(json.dumps(model.dump() | extra).encode(), mtime=0)
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{name}.json.gz"
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        tmp.replace(path)
        return {"file": path.name, "sha256": hashlib.sha256(body).hexdigest()}

    def load(self, file: str, sha256: str) -> tuple[QuantileModel, dict[str, Any]]:
        data = self._read(file, sha256)
        from valtrixo.forecast.model import QuantileModel

        return QuantileModel.restore(data), data

    def load_side(self, file: str, sha256: str) -> SideModel:
        data = self._read(file, sha256)
        from valtrixo.forecast.side import SideModel

        return SideModel.restore(data)

    def _read(self, file: str, sha256: str) -> dict[str, Any]:
        try:
            import lightgbm  # noqa: F401
        except (ImportError, OSError) as exc:  # OSError: the OpenMP library it needs is not installed
            raise ModelFileError(f"LightGBM tidak bisa dimuat: {exc}") from exc
        path = self.root / Path(file).name
        try:
            body = path.read_bytes()
        except OSError as exc:
            raise ModelFileError(f"file model {path.name} tidak ada") from exc
        if hashlib.sha256(body).hexdigest() != sha256:
            raise ModelFileError(f"file model {path.name} berubah sejak disimpan")
        data: dict[str, Any] = json.loads(gzip.decompress(body))
        return data


def status_path(data_dir: str | Path, name: str = "training") -> Path:
    return Path(data_dir) / "forecast" / f"{name}.json"


def read_status(data_dir: str | Path, name: str = "training") -> dict[str, Any] | None:
    """What the last or running training (or ``evaluation`` of the decision engine) reported; None when there
    never was one."""
    try:
        data = json.loads(status_path(data_dir, name).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
