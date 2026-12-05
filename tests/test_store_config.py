"""Backend selection. JSON stays the default; sqlite is opt-in."""

from pathlib import Path

import pytest
from flaketriage.storage import open_store
from flaketriage.storage.config import ENV_BACKEND, ENV_PATH, load_config
from flaketriage.storage.errors import StoreError
from flaketriage.storage.json_store import JsonStore
from flaketriage.storage.sqlite_store import SqliteStore


def test_the_default_backend_is_json(workspace: Path) -> None:
    config = load_config()
    assert config.backend == "json"
    assert config.source == "default"
    assert config.path == (workspace / "data" / "corpus.sqlite").resolve()
    assert isinstance(open_store(), JsonStore)


def test_store_toml_selects_sqlite_and_a_relative_path(workspace: Path) -> None:
    (workspace / "store.toml").write_text(
        'backend = "sqlite"\npath = "var/corpus.sqlite"\n',
        encoding="utf-8",
    )
    config = load_config()
    assert config.backend == "sqlite"
    assert config.source == "store.toml"
    assert config.path == (workspace / "var" / "corpus.sqlite").resolve()
    assert isinstance(open_store(), SqliteStore)


def test_environment_overrides_the_file(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (workspace / "store.toml").write_text(
        'backend = "sqlite"\npath = "var/corpus.sqlite"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_BACKEND, "json")
    monkeypatch.setenv(ENV_PATH, "/tmp/flaketriage-corpus.sqlite")
    config = load_config()
    assert config.backend == "json"
    assert config.source == ENV_BACKEND
    assert config.path == Path("/tmp/flaketriage-corpus.sqlite").resolve()


def test_a_blank_environment_variable_does_not_override_the_file(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "store.toml").write_text('backend = "sqlite"\n', encoding="utf-8")
    monkeypatch.setenv(ENV_BACKEND, "  ")
    monkeypatch.setenv(ENV_PATH, "")
    config = load_config()
    assert config.backend == "sqlite"
    assert config.source == "store.toml"


def test_store_toml_rejects_a_bad_file(workspace: Path) -> None:
    path = workspace / "store.toml"
    samples = {
        "backend = 'JSON'\n": "unknown",
        "backend = 1\n": "must be a string",
        "backend = 'sqlite'\npath = 1\n": "must be a string",
        "backend = 'sqlite'\npath = ''\n": "empty",
        "extra = 1\nbackend = 'json'\n": "unknown key",
        "": "missing key 'backend'",
        "# only a comment\n": "missing key 'backend'",
        "backend = [\n": "invalid TOML",
    }
    for text, expected in samples.items():
        path.write_text(text, encoding="utf-8")
        with pytest.raises(StoreError, match=expected):
            load_config()
    path.write_bytes(b"\xff")
    with pytest.raises(StoreError, match="utf-8"):
        load_config()


def test_an_unknown_backend_name_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_BACKEND, "postgres")
    with pytest.raises(StoreError, match="postgres"):
        load_config()
    monkeypatch.delenv(ENV_BACKEND)
    with pytest.raises(StoreError, match="postgres"):
        open_store(backend="postgres")
