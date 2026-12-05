"""Migrate, export, and the checks the ``store`` command prints.

The command module parses flags. The decisions live here so a caller that
is not the CLI (a test, a later import) gets the same rules: do not
overwrite a corpus that already has rows unless asked, and do import the
JSON file into an empty sqlite database when that is the active backend.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..paths import corpus_path
from ..store import SCHEMA, _atomic_write, corpus_text, migrate
from . import open_store
from .config import load_config
from .errors import StoreError
from .json_store import JsonStore
from .protocol import CheckResult, Store, VacuumResult
from .sqlite_store import SqliteStore

_BACKENDS = frozenset({"json", "sqlite"})


@dataclass(frozen=True, slots=True)
class MigrateResult:
    """What a migrate did. ``applied`` is empty for the JSON file."""

    backend: str
    path: str
    corpus_schema: int
    storage_schema: int | None
    runs: int
    flakes: int
    applied: tuple[int, ...]
    imported_from: str | None
    rewritten: bool


def migrate_corpus(
    source: str | None = None, target: str | None = None, *, replace: bool = False
) -> MigrateResult:
    """Migrate one backend, or copy ``source`` onto ``target``.

    With neither argument, the active backend is migrated. A sqlite
    database with no rows imports ``data/corpus.json`` when that file
    exists. Copying onto a destination that already has a corpus requires
    ``replace``.
    """
    if (source is None) != (target is None):
        raise StoreError("pass both source and target, or neither")
    if source is None or target is None:
        chosen = load_config().backend
        return _migrate_in_place(chosen)
    _known(source)
    _known(target)
    if source == target:
        return _migrate_in_place(source)
    return _copy(source, target, replace=replace)


def export_text() -> str:
    """Canonical JSON for the active corpus. A missing file is an error."""
    store = open_store()
    _require_corpus(store)
    return corpus_text(store.load())


def export_to(path: Path) -> None:
    """Write :func:`export_text` to ``path`` atomically. The parent must exist."""
    if path.exists() and path.is_dir():
        raise StoreError(f"output path is a directory: {path}")
    if not path.parent.is_dir():
        raise StoreError(f"directory does not exist: {path.parent}")
    _atomic_write(path, export_text())


def check_corpus() -> CheckResult:
    """Check the active backend."""
    return open_store().check()


def vacuum_corpus() -> VacuumResult:
    """Compact the active backend."""
    return open_store().vacuum()


def _migrate_in_place(backend: str) -> MigrateResult:
    _known(backend)
    if backend == "json":
        return _migrate_json()
    return _migrate_sqlite(import_json=True)


def _migrate_json() -> MigrateResult:
    path = corpus_path()
    if not path.is_file():
        return _result(
            JsonStore(), applied=(), imported_from=None, rewritten=False, runs=0, flakes=0
        )
    try:
        current = path.read_text(encoding="utf-8")
        canonical = corpus_text(json.loads(current))
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        AttributeError,
        TypeError,
        ValueError,
    ) as exc:
        raise StoreError(f"corpus cannot be migrated: {exc}") from exc
    rewritten = False
    if current != canonical:
        _atomic_write(path, canonical)
        rewritten = True
    store = JsonStore()
    runs, flakes = store.row_counts()
    return _result(
        store, applied=(), imported_from=None, rewritten=rewritten, runs=runs, flakes=flakes
    )


def _migrate_sqlite(*, import_json: bool) -> MigrateResult:
    store = SqliteStore(load_config().path)
    applied = store.migrate_schema()
    imported: str | None = None
    runs, flakes = store.row_counts()
    json_path = corpus_path()
    if import_json and runs == 0 and flakes == 0 and json_path.is_file():
        _save_json_file(store, json_path)
        imported = str(json_path)
        runs, flakes = store.row_counts()
    return _result(
        store, applied=applied, imported_from=imported, rewritten=False, runs=runs, flakes=flakes
    )


def _copy(source: str, target: str, *, replace: bool) -> MigrateResult:
    if target == "sqlite":
        return _copy_into_sqlite(source, replace=replace)
    return _copy_into_json(source, replace=replace)


def _copy_into_sqlite(source: str, *, replace: bool) -> MigrateResult:
    if source != "json":
        raise StoreError(f"cannot copy {source} to sqlite")
    json_path = corpus_path()
    if not json_path.is_file():
        raise StoreError(f"no corpus to migrate at {json_path}")
    store = SqliteStore(load_config().path)
    applied = store.migrate_schema()
    runs, flakes = store.row_counts()
    if (runs or flakes) and not replace:
        raise StoreError(
            f"{store.path} already has {runs} runs and {flakes} flakes; "
            "pass --replace to overwrite it"
        )
    _save_json_file(store, json_path)
    runs, flakes = store.row_counts()
    return _result(
        store,
        applied=applied,
        imported_from=str(json_path),
        rewritten=False,
        runs=runs,
        flakes=flakes,
    )


def _copy_into_json(source: str, *, replace: bool) -> MigrateResult:
    if source != "sqlite":
        raise StoreError(f"cannot copy {source} to json")
    store = SqliteStore(load_config().path)
    _require_corpus(store)
    applied = store.migrate_schema()
    destination = corpus_path()
    if destination.is_file() and not replace:
        raise StoreError(f"{destination} already exists; pass --replace to overwrite it")
    if not destination.parent.is_dir():
        destination.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(destination, corpus_text(store.load()))
    copied = JsonStore()
    runs, flakes = copied.row_counts()
    return _result(
        copied,
        applied=applied,
        imported_from=str(store.path),
        rewritten=True,
        runs=runs,
        flakes=flakes,
    )


def _save_json_file(store: SqliteStore, path: Path) -> None:
    try:
        text = path.read_text(encoding="utf-8")
        state = migrate(json.loads(text))
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        AttributeError,
        TypeError,
        ValueError,
    ) as exc:
        raise StoreError(f"{path} cannot be imported: {exc}") from exc
    store.save(state)


def _require_corpus(store: Store) -> None:
    if store.exists():
        return
    raise StoreError(f"no corpus to read at {store.path}")


def _known(backend: str) -> None:
    if backend not in _BACKENDS:
        raise StoreError(f"unknown corpus backend {backend!r}; expected 'json' or 'sqlite'")


def _result(
    store: Store,
    *,
    applied: tuple[int, ...],
    imported_from: str | None,
    rewritten: bool,
    runs: int,
    flakes: int,
) -> MigrateResult:
    storage: int | None = None
    if isinstance(store, SqliteStore):
        from .schema import LATEST

        storage = LATEST
    return MigrateResult(
        backend=store.backend,
        path=str(store.path),
        corpus_schema=SCHEMA,
        storage_schema=storage,
        runs=runs,
        flakes=flakes,
        applied=applied,
        imported_from=imported_from,
        rewritten=rewritten,
    )
