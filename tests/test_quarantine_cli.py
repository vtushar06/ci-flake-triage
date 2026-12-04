"""The quarantine command reads the corpus and does not touch a workflow."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from flaketriage import cli, gh, match

from tests.test_quarantine import HEALTH, corpus, repeat, runs_on


def install(
    workspace: Path,
    flakes: list[dict[str, object]],
    runs: dict[str, dict[str, object]],
    repo: str | None = "acme/widgets",
) -> None:
    data = workspace / "data"
    data.mkdir(parents=True, exist_ok=True)
    payload = corpus(flakes, runs, repo=repo)
    # Schema 2 folds records that share a job id. The helpers reuse one id,
    # which would turn five flakes into one and miss the rate threshold.
    for index, flake in enumerate(payload["flakes"]):
        flake["run_id"] = str(index)
        flake["job_id"] = str(index)
    (data / "corpus.json").write_text(json.dumps(payload), encoding="utf-8")


def test_help_lists_quarantine(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-h"]) == 0
    assert "quarantine" in capsys.readouterr().out
    assert cli.main(["quarantine", "-h"]) == 0
    text = capsys.readouterr().out
    assert "never edits a workflow" in text
    assert cli.main(["quarantine", "check", "-h"]) == 0
    assert "FILE" in capsys.readouterr().out.upper() or "file" in capsys.readouterr().out


def test_suggest_then_check_round_trip(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 0
    assert "wrote 1 entry" in capsys.readouterr().out
    text = out.read_text(encoding="utf-8")
    assert "does not change any workflow" in text
    assert list(out.parent.glob(".list.toml.*")) == []
    assert cli.main(["quarantine", "check", str(out), "--today", "2026-08-27"]) == 0
    ok_report = capsys.readouterr().out
    assert "0 stale" in ok_report
    assert "OK" in ok_report
    before = out.read_bytes()
    assert cli.main(["quarantine", "check", str(out), "--today", "2026-09-11"]) == 1
    report = capsys.readouterr().out
    assert "EXPIRED" in report
    assert out.read_bytes() == before


def test_refuses_to_overwrite_without_force(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 0
    first = out.read_text(encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == first
    assert (
        cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out), "--force"])
        == 0
    )


def test_stdout_is_only_the_toml(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", "-"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("# Quarantine list")
    assert "wrote 1 entry" in captured.err
    assert not (workspace / "quarantine.toml").exists()


def test_default_output_is_quarantine_toml_in_cwd(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    monkeypatch.chdir(workspace)
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27"]) == 0
    assert (workspace / "quarantine.toml").is_file()


def test_data_dir_selects_the_corpus(workspace: Path) -> None:
    chosen = workspace / "chosen"
    install(chosen, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    out = workspace / "from-data-dir.toml"
    code = cli.main(
        [
            "--data-dir",
            str(chosen),
            "quarantine",
            "--no-issues",
            "--today",
            "2026-08-27",
            "-o",
            str(out),
        ]
    )
    assert code == 0
    assert HEALTH in out.read_text(encoding="utf-8")


def test_no_issues_does_not_fetch(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))

    def boom(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("fetch_issues should not be called")

    monkeypatch.setattr(match, "fetch_issues", boom)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 0


def test_missing_repo_does_not_fetch(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100), repo=None)

    def boom(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("fetch_issues should not be called")

    monkeypatch.setattr(match, "fetch_issues", boom)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--today", "2026-08-27", "-o", str(out)]) == 0


def test_issue_fetch_is_linked_into_the_file(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    calls: list[tuple[str, str]] = []

    def fake(repo: str, label: str = "flakes") -> list[dict[str, object]]:
        calls.append((repo, label))
        return [
            {
                "number": 23871,
                "title": "podman healthcheck flakes",
                "body": "seen in ci: not ok |N| podman healthcheck on the mac builder",
            }
        ]

    monkeypatch.setattr(match, "fetch_issues", fake)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--today", "2026-08-27", "-o", str(out)]) == 0
    assert calls == [("acme/widgets", "flakes")]
    text = out.read_text(encoding="utf-8")
    assert "issue = 23871" in text
    assert "issue_needs_check = false" in text


def test_api_error_exits_1_without_a_file(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))

    def fake(_repo: str, _label: str = "flakes") -> list[dict[str, object]]:
        raise gh.ApiError("gh api repos/acme/widgets/issues failed: HTTP 403")

    monkeypatch.setattr(match, "fetch_issues", fake)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "403" in capsys.readouterr().out
    assert not out.exists()


def test_bad_flag_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["quarantine", "--today", "yesterday"]) == 2
    assert cli.main(["quarantine", "--buckets", "nope"]) == 2
    assert "unknown bucket" in capsys.readouterr().err
    assert cli.main(["quarantine", "check"]) == 2


def test_bad_corpus_and_empty_window(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = workspace / "data"
    data.mkdir()
    (data / "corpus.json").write_text("{", encoding="utf-8")
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "JSON" in capsys.readouterr().err
    install(workspace, [], {})
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "no runs" in capsys.readouterr().err
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    code = cli.main(
        [
            "quarantine",
            "--no-issues",
            "--today",
            "2026-08-27",
            "--since",
            "2026-08-27",
            "--until",
            "2026-08-01",
            "-o",
            str(out),
        ]
    )
    assert code == 1
    assert "after --until" in capsys.readouterr().err


def test_check_reports_quiet_and_rejects_a_bad_file(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flakes = repeat(HEALTH, "2026-08-27", 1) + repeat("not ok |N| old", "2026-06-01", 1)
    install(workspace, flakes, runs_on("2026-08-27", 1))
    listed = workspace / "hand.toml"
    listed.write_text(
        'version = 1\nquiet_days = 21\n\n[[entry]]\nsignature = "not ok |N| old"\n'
        "expires = 2026-12-18\n",
        encoding="utf-8",
    )
    assert cli.main(["quarantine", "check", str(listed), "--today", "2026-12-04"]) == 1
    assert "QUIET" in capsys.readouterr().out
    bad = workspace / "bad.toml"
    bad.write_text("version = [\n", encoding="utf-8")
    assert cli.main(["quarantine", "check", str(bad)]) == 1
    assert "not valid TOML" in capsys.readouterr().err
    binary = workspace / "binary.toml"
    binary.write_bytes(b"\xff")
    assert cli.main(["quarantine", "check", str(binary)]) == 1
    assert "UTF-8" in capsys.readouterr().err
    assert cli.main(["quarantine", "check", str(workspace / "missing.toml")]) == 1
    assert "no such file" in capsys.readouterr().err


def test_output_directory_and_nested_path(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    assert (
        cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(workspace)]) == 1
    )
    assert "directory" in capsys.readouterr().err
    nested = workspace / "sub" / "dir" / "q.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(nested)]) == 0
    assert nested.is_file()


@pytest.mark.parametrize(
    "argv",
    [
        ["quarantine", "--min-count", "0"],
        ["quarantine", "--limit", "-1"],
        ["quarantine", "--limit", "nope"],
        ["quarantine", "--min-rate", "nope"],
        ["quarantine", "--min-rate", "2"],
        ["quarantine", "--window", "0"],
        ["quarantine", "--buckets", ","],
        ["quarantine", "--quiet-days", "0"],
    ],
)
def test_bad_flag_values_exit_2(argv: list[str]) -> None:
    assert cli.main(argv) == 2


def test_explicit_flags_are_accepted(workspace: Path) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    out = workspace / "flags.toml"
    code = cli.main(
        [
            "quarantine",
            "--no-issues",
            "--today",
            "2026-08-27",
            "--min-count",
            "5",
            "--min-rate",
            "0.005",
            "--ttl",
            "14",
            "--limit",
            "0",
            "--window",
            "28",
            "--quiet-days",
            "21",
            "--buckets",
            "test,unknown",
            "-o",
            str(out),
        ]
    )
    assert code == 0
    assert out.is_file()


def test_failed_cleanup_still_reports_the_write_error(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))

    def bad_replace(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    def bad_unlink(*_args: object, **_kwargs: object) -> None:
        raise OSError("cannot unlink")

    monkeypatch.setattr(os, "replace", bad_replace)
    monkeypatch.setattr(os, "unlink", bad_unlink)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "disk full" in capsys.readouterr().err
    assert not out.exists()


def test_check_oserror_is_a_message(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = workspace / "hand.toml"
    listed.write_text("version = 1\n", encoding="utf-8")

    def boom(*_args: object, **_kwargs: object) -> str:
        raise OSError("denied")

    monkeypatch.setattr(Path, "read_text", boom)
    assert cli.main(["quarantine", "check", str(listed)]) == 1
    assert "denied" in capsys.readouterr().err


def test_failed_write_removes_the_temporary_file(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))

    def bad_replace(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", bad_replace)
    out = workspace / "list.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 1
    assert "disk full" in capsys.readouterr().err
    assert not out.exists()
    assert list(out.parent.glob(".list.toml.*")) == []


def test_check_reports_a_corrupt_corpus(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = workspace / "hand.toml"
    listed.write_text("version = 1\n", encoding="utf-8")
    data = workspace / "data"
    data.mkdir()
    (data / "corpus.json").write_text("{", encoding="utf-8")
    assert cli.main(["quarantine", "check", str(listed)]) == 1
    assert "JSON" in capsys.readouterr().err


def test_empty_suggestion_is_a_valid_file(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install(workspace, [], runs_on("2026-08-27", 10))
    out = workspace / "empty.toml"
    assert cli.main(["quarantine", "--no-issues", "--today", "2026-08-27", "-o", str(out)]) == 0
    assert "wrote 0 entries" in capsys.readouterr().out
    assert "[[entry]]" not in out.read_text(encoding="utf-8")
    assert cli.main(["quarantine", "check", str(out), "--today", "2026-08-27"]) == 0
