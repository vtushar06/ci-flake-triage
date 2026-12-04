"""A failed API call is a message and an exit code, never a traceback."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

import pytest
from flaketriage import cli, extract, gh
from flaketriage.store import load_state, save_state

from tests import fakegh


class TestApiErrorReporting(unittest.TestCase):
    def setUp(self) -> None:
        real_argv = sys.argv
        self.addCleanup(setattr, sys, "argv", real_argv)
        sys.argv = ["flaketriage", "extract"]
        real = extract.extract_all
        self.addCleanup(setattr, extract, "extract_all", real)

        def boom(*_args: object, **_kwargs: object) -> None:
            raise gh.ApiError("gh api repos/o/r/actions/jobs/1/logs failed: HTTP 403")

        extract.extract_all = boom  # type: ignore[assignment]

    def test_exits_nonzero(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(), 1)

    def test_says_what_failed(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main()
        self.assertIn("403", out.getvalue())


def test_version_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "flaketriage 0.1.0"


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-h"]) == 0
    assert "usage:" in capsys.readouterr().out


def test_subcommand_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan", "-h"]) == 0
    assert "usage:" in capsys.readouterr().out


def test_missing_command_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert "usage:" in capsys.readouterr().err


def test_unknown_command_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nope"]) == 2
    assert capsys.readouterr().err


def test_bad_limit_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan", "o/r", "ci.yml", "--limit", "nope"]) == 2
    assert capsys.readouterr().err


def test_commands_that_need_no_network() -> None:
    assert cli.main(["weekly"]) == 0
    assert cli.main(["analyze"]) == 0
    assert cli.main(["eval"]) == 0
    assert cli.main(["extract"]) == 0
    assert cli.main(["journal", "999"]) == 1
    assert cli.main(["diff", "999"]) == 1


def test_corroborate_without_a_corpus_exits() -> None:
    with pytest.raises(SystemExit, match="no corpus"):
        cli.main(["corroborate"])


def test_data_dir_flag_selects_the_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chosen = tmp_path / "chosen"
    data = chosen / "data"
    data.mkdir(parents=True)
    corpus = {
        "repo": "o/r",
        "workflow": "ci.yml",
        "runs": {"1": {"attempts": 1, "created": "2026-08-01"}},
        "flakes": [],
    }
    (data / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
    assert cli.main(["--data-dir", str(chosen), "report", "--no-issues"]) == 0
    text = (chosen / "reports" / "known-flakes.md").read_text(encoding="utf-8")
    assert "o/r" in text
    assert "wrote" in capsys.readouterr().out


def test_check_without_a_name_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"]) == 2
    assert capsys.readouterr().err


def test_retry_no_log_fetches_again(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 2,
                    "sig": None,
                    "no_log": True,
                    "job": "sys",
                    "date": "2026-08-01",
                }
            ],
        }
    )
    body = ("noise\n" * 200) + "not ok 212 |220| podman healthcheck in 9ms\n"
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/2/logs": body})
    assert cli.main(["extract", "--retry-no-log"]) == 0
    flake = load_state()["flakes"][0]
    assert flake["sig"] == "not ok |N| podman healthcheck"
    assert "no_log" not in flake
