"""Which corpus backend this process uses.

``flaketriage.toml`` names the profile and, optionally, the CI provider.
A store setting there is rejected as an unknown key, so the backend lives
in ``store.toml`` at
the workspace root (next to that file) and in two environment variables
that override the file:

- ``FLAKETRIAGE_STORE`` is ``json`` (the default) or ``sqlite``.
- ``FLAKETRIAGE_STORE_PATH`` is the sqlite file. A relative path is
  resolved from the workspace. The default is ``data/corpus.sqlite``.

The JSON corpus stays ``data/corpus.json`` either way. Selecting sqlite
does not move that file; ``store migrate`` copies it.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..paths import data_dir
from .errors import StoreError

CONFIG_NAME = "store.toml"
ENV_BACKEND = "FLAKETRIAGE_STORE"
ENV_PATH = "FLAKETRIAGE_STORE_PATH"

_BACKENDS = frozenset({"json", "sqlite"})
_ALLOWED = frozenset({"backend", "path"})


@dataclass(frozen=True, slots=True)
class StoreConfig:
    """The backend to open, and the sqlite path even when JSON is active.

    ``source`` is ``default``, ``store.toml``, or ``FLAKETRIAGE_STORE``:
    whichever supplied the backend name. The path may still have come
    from the other one.
    """

    backend: str
    path: Path
    source: str


def default_sqlite_path() -> Path:
    """``data/corpus.sqlite`` under the workspace."""
    return (data_dir() / "data" / "corpus.sqlite").resolve()


def load_config() -> StoreConfig:
    """Read the file and the environment. A bad value raises :class:`StoreError`."""
    path = data_dir() / CONFIG_NAME
    file_backend: str | None = None
    file_path: str | None = None
    if path.is_file():
        file_backend, file_path = _read_file(path)
    env_backend = _blank_as_missing(os.environ.get(ENV_BACKEND))
    env_path = _blank_as_missing(os.environ.get(ENV_PATH))
    if env_backend is not None:
        backend = _backend_name(env_backend, ENV_BACKEND)
        source = ENV_BACKEND
    elif file_backend is not None:
        backend = file_backend
        source = CONFIG_NAME
    else:
        backend = "json"
        source = "default"
    chosen = env_path if env_path is not None else file_path
    resolved = _resolve_path(chosen) if chosen is not None else default_sqlite_path()
    return StoreConfig(backend=backend, path=resolved, source=source)


def _blank_as_missing(value: str | None) -> str | None:
    if value is None or value.strip() == "":
        return None
    return value


def _backend_name(value: str, where: str) -> str:
    if value not in _BACKENDS:
        raise StoreError(f"{where}: backend {value!r} is unknown; expected 'json' or 'sqlite'")
    return value


def _resolve_path(value: str) -> Path:
    raw = Path(value).expanduser()
    if raw.is_absolute():
        return raw.resolve()
    return (data_dir() / raw).resolve()


def _read_file(path: Path) -> tuple[str, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StoreError(f"{path}: could not be read: {exc.strerror or exc}") from exc
    except UnicodeError as exc:
        raise StoreError(f"{path}: is not utf-8: {exc}") from exc
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise StoreError(f"{path}: invalid TOML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise StoreError(f"{path}: the document must be a table")
    for key in parsed:
        if key not in _ALLOWED:
            raise StoreError(f"{path}: unknown key {key!r}")
    if "backend" not in parsed:
        raise StoreError(f"{path}: missing key 'backend'")
    backend = parsed["backend"]
    if not isinstance(backend, str):
        raise StoreError(f"{path}: key 'backend' must be a string")
    stored_path = parsed.get("path")
    if "path" in parsed:
        if not isinstance(stored_path, str):
            raise StoreError(f"{path}: key 'path' must be a string")
        if stored_path.strip() == "":
            raise StoreError(f"{path}: key 'path' is empty")
    return _backend_name(backend, str(path)), stored_path if isinstance(stored_path, str) else None
