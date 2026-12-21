"""Read Valtrixo's Alembic migrations without touching the database (used by install.sh and migrate.sh).

Run with the installed virtualenv's Python, isolated (-I). The migration files import only alembic and
sqlalchemy, so a newer folder's migrations can be read with the older installed packages.

    python -I migrations.py head    <migrations dir>
    python -I migrations.py pending <migrations dir> <database revision, or "" for an empty database>
    python -I migrations.py undo    <migrations dir> <database revision> <target revision>
    python -I migrations.py sql     <migrations dir> <database revision, or "">

head prints the newest revision. pending prints the revisions the database has not run, oldest first, one
"<revision>  <description>" per line (nothing when it is up to date). undo prints the revisions a downgrade to
the target removes, newest first. sql prints the SQL an upgrade would run, without connecting.

Exit codes: 0 done, 2 bad arguments, 3 a revision this folder does not know (for example a database that is
newer than the code), 4 the migrations could not be read.
"""

from __future__ import annotations

import io
import sys
from collections.abc import Iterable
from pathlib import Path

from alembic.script import Script, ScriptDirectory
from alembic.util.exc import CommandError

USAGE = 2
UNKNOWN_REVISION = 3
UNREADABLE = 4


class Problem(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def _directory(path: str) -> ScriptDirectory:
    if not (Path(path) / "versions").is_dir():
        raise Problem(f"no migrations in {path}", UNREADABLE)
    try:
        return ScriptDirectory(path)
    except Exception as exc:  # a broken migration file
        raise Problem(f"cannot read the migrations in {path}: {exc}", UNREADABLE) from exc


def _known(script: ScriptDirectory, revision: str, what: str) -> None:
    try:
        found = script.get_revision(revision)
    except CommandError:
        found = None
    if found is None:
        raise Problem(
            f"{what} {revision} is not among these migrations: the code is older than the database "
            "or from another project",
            UNKNOWN_REVISION,
        )


def head(path: str) -> str:
    heads = _directory(path).get_heads()
    if len(heads) != 1:
        raise Problem(f"expected one newest migration in {path}, found {len(heads)}: {heads}", UNREADABLE)
    return heads[0]


def _describe(revisions: Iterable[Script]) -> list[str]:
    lines = []
    for rev in revisions:
        doc = (rev.doc or "").strip().splitlines()
        lines.append(f"{rev.revision}  {doc[0] if doc else ''}".rstrip())
    return lines


def pending(path: str, current: str) -> list[str]:
    """Revisions after ``current`` up to the newest, oldest first."""
    script = _directory(path)
    newest = head(path)
    if current:
        _known(script, current, "database revision")
        if current == newest:
            return []
    lower = current or "base"
    newest_first = list(script.iterate_revisions(newest, lower))
    return _describe(reversed([r for r in newest_first if r.revision != current]))


def undo(path: str, current: str, target: str) -> list[str]:
    """Revisions a downgrade from ``current`` to ``target`` removes, newest first."""
    script = _directory(path)
    _known(script, current, "database revision")
    _known(script, target, "target revision")
    if current == target:
        return []
    chain = [r.revision for r in script.iterate_revisions(current, "base")]
    if target not in chain:
        raise Problem(f"{target} is not an earlier revision than {current}", UNKNOWN_REVISION)
    newest_first = list(script.iterate_revisions(current, target))
    return _describe(r for r in newest_first if r.revision != target)


def sql(path: str, current: str) -> str:
    """The SQL ``alembic upgrade`` would run from ``current`` to the newest, generated offline."""
    from alembic import command
    from alembic.config import Config

    script = _directory(path)
    if current:
        _known(script, current, "database revision")
    out = io.StringIO()
    cfg = Config(output_buffer=out)
    cfg.set_main_option("script_location", path)
    # Offline mode needs only the dialect; nothing connects to this address.
    cfg.attributes["database_url"] = "postgresql+asyncpg://offline:offline@localhost/offline"
    step = f"{current}:head" if current else "head"
    command.upgrade(cfg, step, sql=True)
    return out.getvalue()


def _print_lines(lines: list[str]) -> None:
    for line in lines:
        print(line)


def main(argv: list[str]) -> int:
    try:
        match argv:
            case ["head", path]:
                print(head(path))
            case ["pending", path, current]:
                _print_lines(pending(path, current.strip()))
            case ["undo", path, current, target]:
                _print_lines(undo(path, current.strip(), target.strip()))
            case ["sql", path, current]:
                print(sql(path, current.strip()), end="")
            case _:
                print(__doc__, file=sys.stderr)
                return USAGE
    except Problem as exc:
        print(f"migrations: {exc}", file=sys.stderr)
        return exc.code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
