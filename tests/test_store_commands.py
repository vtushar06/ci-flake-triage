"""The store command: migrate, export, vacuum, and check."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from flaketriage import cli
from flaketriage.paths import corpus_path
from flaketriage.profile import active, clear_cache
from flaketriage.storage.errors import StoreError
from flaketriage.storage.ops import export_text, migrate_corpus
from flaketriage.store import corpus_text, save_state

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus.json"
MINI = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "corpus" / "mini.json"


def _write_json(workspace: Path, text: str) -> Path:
    path = workspace / "data" / "corpus.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_store_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["store", "-h"]) == 0
    assert "migrate" in capsys.readouterr().out
    assert cli.main(["store"]) == 2


def test_migrate_rewrites_json_in_place(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_json(
        workspace,
        json.dumps(
            {
                "repo": "o/r",
                "workflow": "ci.yml",
                "runs": {},
                "flakes": [
                    {"run_id": "1", "job_id": 5, "job": "sys", "date": "2026-08-01"},
                ],
            }
        ),
    )
    assert cli.main(["store", "migrate"]) == 0
    out = capsys.readouterr().out
    assert "backend: json" in out
    assert "rewritten: yes" in out
    text = path.read_text(encoding="utf-8")
    assert '"schema": 2' in text
    assert '"job_id": "5"' in text
    assert cli.main(["store", "migrate"]) == 0
    assert "rewritten: no" in capsys.readouterr().out
    assert cli.main(["store", "check"]) == 0
    checked = capsys.readouterr().out
    assert "canonical: yes" in checked
    assert checked.endswith("ok\n")


def test_migrate_needs_both_directions(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["store", "migrate", "--from", "json"]) == 2
    assert "--from and --to" in capsys.readouterr().err


def test_sqlite_import_export_and_the_daily_commands(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_json(workspace, CORPUS.read_text(encoding="utf-8"))
    monkeypatch.setenv("FLAKETRIAGE_STORE", "sqlite")
    assert cli.main(["store", "migrate"]) == 0
    migrated = capsys.readouterr().out
    assert "backend: sqlite" in migrated
    assert "storage_schema: 2" in migrated
    assert "flakes: 1257" in migrated
    assert "imported:" in migrated
    assert corpus_path().is_file()
    exported = workspace / "exported.json"
    assert cli.main(["store", "export", "-o", str(exported)]) == 0
    assert exported.read_text(encoding="utf-8") == corpus_text(json.loads(CORPUS.read_text()))
    assert cli.main(["store", "check", "--plans"]) == 0
    checked = capsys.readouterr().out
    assert "flakes_quarantine" in checked
    assert checked.endswith("ok\n")
    assert cli.main(["store", "vacuum"]) == 0
    assert "bytes:" in capsys.readouterr().out

    mini = json.loads(MINI.read_text(encoding="utf-8"))
    save_state(mini)
    assert cli.main(["report", "--no-issues"]) == 0
    assert (workspace / "reports" / "known-flakes.md").is_file()
    assert cli.main(["weekly"]) == 0
    assert cli.main(["trend", "--today", "2026-11-30"]) == 0
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-11-30", "-o", "-"]) in (0, 1)


def test_replace_is_required_to_overwrite(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_json(workspace, CORPUS.read_text(encoding="utf-8"))
    monkeypatch.setenv("FLAKETRIAGE_STORE", "sqlite")
    assert cli.main(["store", "migrate", "--from", "json", "--to", "sqlite"]) == 0
    capsys.readouterr()
    assert cli.main(["store", "migrate", "--from", "json", "--to", "sqlite"]) == 1
    assert "--replace" in capsys.readouterr().err
    assert cli.main(["store", "migrate", "--from", "json", "--to", "sqlite", "--replace"]) == 0
    assert cli.main(["store", "migrate", "--from", "sqlite", "--to", "json"]) == 1
    assert "already exists" in capsys.readouterr().err
    assert cli.main(["store", "migrate", "--from", "sqlite", "--to", "json", "--replace"]) == 0
    assert corpus_text(json.loads(corpus_path().read_text(encoding="utf-8"))) == corpus_text(
        json.loads(CORPUS.read_text(encoding="utf-8"))
    )


def test_export_to_stdout_is_the_corpus_only(capsys: pytest.CaptureFixture[str]) -> None:
    save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": []})
    assert cli.main(["store", "export"]) == 0
    text = capsys.readouterr().out
    assert json.loads(text)["schema"] == 2
    assert "selected:" not in text


def test_export_refuses_a_missing_corpus_and_a_bad_directory(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["store", "export"]) == 1
    assert "no corpus" in capsys.readouterr().err
    missing = workspace / "missing" / "out.json"
    save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": []})
    assert cli.main(["store", "export", "-o", str(missing)]) == 1
    assert "directory does not exist" in capsys.readouterr().err
    directory = workspace / "dir"
    directory.mkdir()
    assert cli.main(["store", "export", "-o", str(directory)]) == 1
    assert "directory" in capsys.readouterr().err


def test_check_fails_on_a_garbage_database(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLAKETRIAGE_STORE", "sqlite")
    path = workspace / "data" / "corpus.sqlite"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database")
    assert cli.main(["store", "check"]) == 1
    captured = capsys.readouterr()
    assert captured.out.endswith("failed\n")
    assert "store check:" in captured.err


def test_check_notices_a_json_corpus_the_sqlite_file_has_not_imported(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_json(workspace, CORPUS.read_text(encoding="utf-8"))
    monkeypatch.setenv("FLAKETRIAGE_STORE", "sqlite")
    assert cli.main(["store", "check"]) == 1
    assert "store migrate" in capsys.readouterr().err


def test_vacuum_skips_a_missing_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["store", "vacuum"]) == 0
    assert "skipped: no corpus file" in capsys.readouterr().out


def test_a_bad_store_toml_fails_the_command(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / "store.toml").write_text("backend = 'nope'\n", encoding="utf-8")
    assert cli.main(["store", "check"]) == 1
    assert "unknown" in capsys.readouterr().err


def test_store_toml_does_not_disturb_the_profile(workspace: Path) -> None:
    (workspace / "flaketriage.toml").write_text('profile = "generic"\n', encoding="utf-8")
    (workspace / "store.toml").write_text('backend = "json"\n', encoding="utf-8")
    clear_cache()
    assert active().name == "generic"
    clear_cache()


def test_library_migrate_rejects_a_one_sided_copy() -> None:
    with pytest.raises(StoreError, match="both"):
        migrate_corpus("json", None)


def test_benchmark_script_matches_the_real_corpus() -> None:
    script = Path(__file__).resolve().parents[1] / "tools" / "bench_store.py"
    env = os.environ.copy()
    env["FLAKETRIAGE_BENCH_REPEATS"] = "1"
    completed = subprocess.run(
        [sys.executable, str(script)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    assert "signature groups" in completed.stdout
    assert "json/sqlite" in completed.stdout


def test_export_text_requires_a_file() -> None:
    with pytest.raises(StoreError, match="no corpus"):
        export_text()
