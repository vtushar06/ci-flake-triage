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


def test_write_error_names_a_directory_in_the_way(tmp_path: Path) -> None:
    exc = IsADirectoryError(21, "Is a directory")
    assert paths.write_error_message(exc, tmp_path) == f"{tmp_path} is a directory"


def test_write_error_names_a_file_used_as_a_directory(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    exc = FileExistsError(17, "File exists")
    message = paths.write_error_message(exc, blocker / "deeper" / "out.html")
    assert message == f"{blocker} is not a directory"


def test_write_error_checks_every_destination(tmp_path: Path) -> None:
    folder = tmp_path / "in-the-way.json"
    folder.mkdir()
    exc = IsADirectoryError(21, "Is a directory")
    message = paths.write_error_message(exc, tmp_path / "ok.md", folder)
    assert message == f"{folder} is a directory"


def test_write_error_falls_back_to_the_system_reason(tmp_path: Path) -> None:
    exc = PermissionError(13, "Permission denied")
    message = paths.write_error_message(exc, tmp_path / "out.html")
    assert message == f"cannot write {tmp_path / 'out.html'}: Permission denied"
