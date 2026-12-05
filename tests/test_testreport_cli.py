"""The tests subcommand: usage errors, local ingest, and the report files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from flaketriage import cli


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["tests", "-h"]) == 0
    assert "ingest" in capsys.readouterr().out
    assert cli.main(["tests", "parse", "-h"]) == 0


def test_history_without_a_selector_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["tests", "history"]) == 2
    assert "pass --key" in capsys.readouterr().err


def test_parse_and_ingest_and_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / "junit.xml"
    report.write_text(
        """<testsuite name="pytest">
          <testcase classname="tests.test_widget" name="test_race" file="tests/test_widget.py">
            <failure message="AssertionError: port closed">AssertionError: port closed</failure>
          </testcase>
        </testsuite>
        """,
        encoding="utf-8",
    )
    assert cli.main(["tests", "parse", str(report)]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["reports"][0]["results"][0]["status"] == "failed"

    assert (
        cli.main(
            [
                "tests",
                "ingest",
                "--path",
                str(report),
                "--run",
                "9",
                "--attempt",
                "1",
                "--date",
                "2026-08-01",
                "--job",
                "unit",
                "--sha",
                "abc",
            ]
        )
        == 0
    )
    passed = tmp_path / "pass.xml"
    passed.write_text(
        """<testsuite name="pytest">
          <testcase classname="tests.test_widget" name="test_race" file="tests/test_widget.py"/>
        </testsuite>
        """,
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "tests",
                "ingest",
                "--path",
                str(passed),
                "--run",
                "9",
                "--attempt",
                "2",
                "--date",
                "2026-08-01",
                "--job",
                "unit",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["tests", "report"]) == 0
    text = (tmp_path / "reports" / "flaky-tests.md").read_text(encoding="utf-8")
    assert "test_race" in text
    assert "port closed" in text
    payload = json.loads((tmp_path / "reports" / "flaky-tests.json").read_text(encoding="utf-8"))
    assert payload["confirmed"][0]["flake_runs"] == 1
    assert cli.main(["tests", "history", "--contains", "port closed"]) == 0
    assert "failed" in capsys.readouterr().out
    assert cli.main(["tests", "report", "--since", "not-a-date"]) == 2
    assert cli.main(["tests", "ingest", "--path", str(report)]) == 2


def test_parse_missing_file_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["tests", "parse", "missing.xml"]) == 2
    assert capsys.readouterr().err


def test_report_names_a_file_used_as_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert cli.main(["tests", "report", "-o", str(blocker / "out.md")]) == 1
    err = capsys.readouterr().err
    assert err.strip() == f"tests report: {blocker} is not a directory"
    assert "Traceback" not in err


def test_report_names_a_directory_given_as_the_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "out.md"
    folder.mkdir()
    assert cli.main(["tests", "report", "-o", str(folder)]) == 1
    err = capsys.readouterr().err
    assert err.strip() == f"tests report: {folder} is a directory"
    assert "Traceback" not in err
    assert [item.name for item in tmp_path.iterdir() if item.name.endswith(".tmp")] == []


def test_report_still_writes_both_files_into_a_new_directory(tmp_path: Path) -> None:
    target = tmp_path / "fresh" / "flaky.md"
    assert cli.main(["tests", "report", "-o", str(target)]) == 0
    assert target.is_file()
    assert target.with_suffix(".json").is_file()


def test_parse_names_a_file_used_as_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "junit.xml"
    source.write_text('<testsuite name="s"><testcase classname="a" name="t"/></testsuite>')
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert cli.main(["tests", "parse", str(source), "-o", str(blocker / "out.json")]) == 1
    err = capsys.readouterr().err
    assert err.strip() == f"tests parse: {blocker} is not a directory"
