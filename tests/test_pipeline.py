"""scan, extract and corroborate against one recorded mini-history.

The history has a 502 that clears, a 404 for an attempt that is gone, a 403
on a log, an aggregate Total job, a storage-error page, and a short log.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from flaketriage import cli
from flaketriage.corroborate import CORROBORATED, corroborate
from flaketriage.extract import extract_all
from flaketriage.ingest import scan
from flaketriage.store import load_state

from tests import fakegh

FIX = Path(__file__).resolve().parent / "fixtures" / "api" / "runs"
REPO = "repos/o/r"


def _load(name: str) -> Any:
    path = FIX / name
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    return text


def _page(path: str) -> int:
    query = path.split("?", 1)[1] if "?" in path else ""
    for part in query.split("&"):
        if part.startswith("page="):
            return int(part.split("=", 1)[1])
    return 1


def _flaky_then(body: Any) -> Any:
    """First page-1 request is a 502. The next is ``body``. Later pages are empty."""
    seen = {"n": 0}

    def respond(path: str) -> Any:
        if _page(path) > 1:
            return {}
        seen["n"] += 1
        if seen["n"] == 1:
            return 502
        return body

    return respond


def _routes(
    *, jobs_501: Any | None = None, jobs_504: Any | None = None, log_505: Any | None = None
) -> dict[str, Any]:
    attempt1 = _load("run-501-attempt-1-jobs.json")
    routes: dict[str, Any] = {
        f"{REPO}/actions/workflows": _load("workflows.json"),
        f"{REPO}/actions/workflows/7/runs": _load("workflow_runs.json"),
        f"{REPO}/actions/runs/501/attempts/1/jobs": jobs_501
        if jobs_501 is not None
        else _flaky_then(attempt1),
        f"{REPO}/actions/runs/501/attempts/2/jobs": _load("run-501-attempt-2-jobs.json"),
        f"{REPO}/actions/runs/503/attempts/1/jobs": None,
        f"{REPO}/actions/runs/504/attempts/1/jobs": jobs_504
        if jobs_504 is not None
        else _load("run-504-attempt-1-jobs.json"),
        f"{REPO}/actions/runs/504/attempts/2/jobs": _load("run-504-attempt-2-jobs.json"),
        f"{REPO}/actions/runs/505/attempts/1/jobs": _load("run-505-attempt-1-jobs.json"),
        f"{REPO}/actions/runs/505/attempts/2/jobs": _load("run-505-attempt-2-jobs.json"),
        f"{REPO}/actions/runs/502/jobs": _load("run-502-jobs.json"),
        f"{REPO}/actions/jobs/5011/logs": _load("job-5011.log"),
        f"{REPO}/actions/jobs/5021/logs": _load("job-5021.log"),
        f"{REPO}/actions/jobs/5041/logs": _load("job-5041.xml"),
        f"{REPO}/actions/jobs/5051/logs": log_505 if log_505 is not None else _load("job-5051.log"),
    }
    return routes


def test_recorded_faults_match_the_history() -> None:
    faults = _load("faults.json")
    assert faults["502-then-ok"].endswith("/runs/501/attempts/1/jobs")
    assert faults["404"].endswith("/runs/503/attempts/1/jobs")
    assert faults["403"].endswith("/jobs/5051/logs")


def test_scan_retries_a_502_skips_the_total_job_and_a_second_scan_lists_no_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = fakegh.install(monkeypatch, _routes())
    scan("o/r", "ci.yml", log=lambda *_args: None)
    flakes = load_state()["flakes"]
    by_job = {flake["job_id"]: flake for flake in flakes}
    assert set(by_job) == {"5011", "5041", "5051"}
    assert by_job["5011"]["job"] == "sys local"
    assert by_job["5011"]["oracle"] == "rerun"
    assert "Total" not in " ".join(flake["job"] for flake in flakes)
    assert load_state()["runs"]["503"]["attempts"] == 2
    assert "502" not in by_job
    assert fake.slept == [5]
    fake.paths.clear()
    scan("o/r", "ci.yml", log=lambda *_args: None)
    assert not any("/jobs" in path for path in fake.paths)
    assert len(load_state()["flakes"]) == 3


def test_extract_and_corroborate_against_the_history(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(monkeypatch, _routes())
    scan("o/r", "ci.yml", log=lambda *_args: None)
    extract_all(log=lambda *_args: None)
    flakes = {flake["job_id"]: flake for flake in load_state()["flakes"]}
    assert flakes["5011"]["sig"] == "not ok |N| podman healthcheck"
    assert len(_load("job-5011.log")) < 1000
    assert flakes["5041"]["no_log"] is True
    assert flakes["5041"]["sig"] is None
    assert flakes["5051"]["sig"].startswith("[FAIL] Podman rmi")
    corroborate(log=lambda *_args: None)
    added = [flake for flake in load_state()["flakes"] if flake.get("oracle") == CORROBORATED]
    assert len(added) == 1
    assert added[0]["job_id"] == "5021"
    assert added[0]["sig"] == "not ok |N| podman healthcheck"
    assert load_state()["runs"]["502"]["corr"] is True


def test_a_403_exits_with_a_token_hint_and_keeps_finished_logs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakegh.install(monkeypatch, _routes(log_505=403))
    assert cli.main(["scan", "o/r", "ci.yml"]) == 0
    assert cli.main(["extract"]) == 1
    assert "PODMAN_READ_TOKEN" in capsys.readouterr().out
    flakes = {flake["job_id"]: flake for flake in load_state()["flakes"]}
    assert flakes["5011"]["sig"] == "not ok |N| podman healthcheck"
    assert flakes["5041"]["no_log"] is True
    assert "sig" not in flakes["5051"]
    assert "no_log" not in flakes["5051"]


def test_exhausted_retries_save_finished_runs_and_exit_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakegh.install(monkeypatch, _routes(jobs_504=502))
    assert cli.main(["scan", "o/r", "ci.yml"]) == 1
    message = capsys.readouterr().out
    assert "502" in message
    assert "after 3 tries" in message
    runs = load_state()["runs"]
    assert runs["501"]["attempts"] == 2
    assert runs["503"]["attempts"] == 2
    assert "504" not in runs
    assert [flake["job_id"] for flake in load_state()["flakes"]] == ["5011"]
