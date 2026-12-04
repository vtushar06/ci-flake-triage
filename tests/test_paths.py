import json
from pathlib import Path

import pytest
from flaketriage import paths


def test_environment_is_the_workspace(workspace: Path) -> None:
    assert paths.data_dir() == workspace.resolve()
    assert paths.corpus_path() == workspace.resolve() / "data" / "corpus.json"
    assert paths.reports_dir() == workspace.resolve() / "reports"
    assert paths.journals_dir() == workspace.resolve() / "data" / "journals"
    assert paths.labels_path() == workspace.resolve() / "data" / "labels.json"


def test_cwd_when_nothing_else_is_set(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("FLAKETRIAGE_HOME")
    paths.set_data_dir(None)
    monkeypatch.chdir(tmp_path)
    assert paths.data_dir() == tmp_path.resolve()


def test_flag_beats_the_environment(tmp_path: Path, workspace: Path) -> None:
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    paths.set_data_dir(chosen)
    assert paths.data_dir() == chosen.resolve()
    assert paths.data_dir() != workspace.resolve()


def test_bundled_causes_ship_with_the_package() -> None:
    bundled = paths.resource("causes.json")
    causes = json.loads(bundled.read_text(encoding="utf-8"))["causes"]
    assert "race" in causes
    assert paths.resource("classify.txt").read_text(encoding="utf-8")


def test_workspace_file_overrides_the_bundled_resource(workspace: Path) -> None:
    override = workspace / "causes.json"
    override.write_text('{"causes": {"custom": "x"}}', encoding="utf-8")
    assert paths.resource("causes.json").resolve() == override.resolve()
    assert json.loads(paths.resource("causes.json").read_text(encoding="utf-8"))["causes"] == {
        "custom": "x"
    }
