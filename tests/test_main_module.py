"""``python -m flaketriage`` runs the same entry point as the console script."""

from __future__ import annotations

import runpy
import subprocess
import sys

import flaketriage
import pytest


def test_module_prints_the_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["flaketriage", "--version"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("flaketriage", run_name="__main__")
    assert stopped.value.code == 0
    assert flaketriage.__version__ in capsys.readouterr().out


def test_module_passes_the_exit_code_through(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["flaketriage", "diff", "123"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("flaketriage", run_name="__main__")
    assert stopped.value.code == 1
    assert "not in the corpus" in capsys.readouterr().out


def test_module_runs_as_a_separate_process() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "flaketriage", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert flaketriage.__version__ in done.stdout


def test_module_rejects_an_unknown_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "flaketriage", "no-such-command"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2
    assert "usage:" in done.stderr
