"""Corpus backends.

:func:`flaketriage.store.load_state` and :func:`flaketriage.store.save_state`
stay the functions the rest of the tool calls. They open whatever backend
:func:`load_config` selected, which is the JSON file unless ``store.toml``
or ``FLAKETRIAGE_STORE`` says sqlite.

Code that wants a window, a signature group, or one signature without
parsing every document should call :func:`open_store` and use those
methods. The JSON backend scans the file. The sqlite backend reads the
indexes named in :mod:`flaketriage.storage.schema`.
"""

from __future__ import annotations

from pathlib import Path

from .config import StoreConfig, load_config
from .errors import StoreError
from .protocol import (
    CheckResult,
    QuarantineHit,
    RunDay,
    SignatureGroup,
    Store,
    TrendPoint,
    VacuumResult,
)

__all__ = [
    "CheckResult",
    "QuarantineHit",
    "RunDay",
    "SignatureGroup",
    "Store",
    "StoreConfig",
    "StoreError",
    "TrendPoint",
    "VacuumResult",
    "load_config",
    "open_store",
]


def open_store(backend: str | None = None, path: Path | None = None) -> Store:
    """The configured store, or one backend when ``backend`` is passed.

    ``path`` overrides the sqlite file. It is ignored for JSON, which
    always uses ``data/corpus.json``.
    """
    # Imported lazily so ``flaketriage.store`` can call this without a cycle.
    from .json_store import JsonStore
    from .sqlite_store import SqliteStore

    config = load_config()
    name = config.backend if backend is None else backend
    if name == "json":
        return JsonStore()
    if name == "sqlite":
        return SqliteStore(config.path if path is None else path)
    raise StoreError(f"unknown corpus backend {name!r}; expected 'json' or 'sqlite'")
