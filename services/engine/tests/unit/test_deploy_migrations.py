"""deploy/vps/migrations.py: reads the migrations without a database, for install.sh and migrate.sh."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

ENGINE = Path(__file__).resolve().parents[2]
HELPER = ENGINE.parents[1] / "deploy" / "vps" / "migrations.py"
MIGRATIONS = str(ENGINE / "valtrixo" / "db" / "migrations")


@pytest.fixture(scope="module")
def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("deploy_migrations", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _revisions() -> list[str]:
    files = (Path(MIGRATIONS) / "versions").glob("*.py")
    return sorted(m.group(1) for f in files if (m := re.match(r"(\d{4})_", f.name)))


def test_head_is_the_newest_file(helper: ModuleType) -> None:
    assert helper.head(MIGRATIONS) == _revisions()[-1]


def test_pending_lists_what_the_database_has_not_run_oldest_first(helper: ModuleType) -> None:
    revs = _revisions()
    lines = helper.pending(MIGRATIONS, revs[-3])
    assert [line.split()[0] for line in lines] == revs[-2:]
    assert all(len(line.split(maxsplit=1)) == 2 for line in lines)  # every line carries a description
    assert helper.pending(MIGRATIONS, revs[-1]) == []
    assert [line.split()[0] for line in helper.pending(MIGRATIONS, "")] == revs


def test_undo_lists_newest_first_and_only_backwards(helper: ModuleType) -> None:
    revs = _revisions()
    lines = helper.undo(MIGRATIONS, revs[-1], revs[-3])
    assert [line.split()[0] for line in lines] == [revs[-1], revs[-2]]
    assert helper.undo(MIGRATIONS, revs[-1], revs[-1]) == []
    with pytest.raises(helper.Problem) as err:
        helper.undo(MIGRATIONS, revs[-3], revs[-1])
    assert err.value.code == helper.UNKNOWN_REVISION


def test_unknown_database_revision_is_refused(helper: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert helper.main(["pending", MIGRATIONS, "9999"]) == helper.UNKNOWN_REVISION
    assert "9999" in capsys.readouterr().err


def test_missing_folder_and_bad_arguments(helper: ModuleType, tmp_path: Path) -> None:
    assert helper.main(["head", str(tmp_path)]) == helper.UNREADABLE
    assert helper.main(["pending", MIGRATIONS]) == helper.USAGE


def test_sql_preview_needs_no_database(helper: ModuleType) -> None:
    revs = _revisions()
    text = helper.sql(MIGRATIONS, revs[-2])
    assert f"Running upgrade {revs[-2]} -> {revs[-1]}" in text
    assert f"version_num='{revs[-1]}'" in text
    assert f"Running upgrade {revs[-3]}" not in text
