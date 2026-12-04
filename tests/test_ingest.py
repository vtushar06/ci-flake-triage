import pytest
from flaketriage.ingest import scan
from flaketriage.store import load_state, save_state

from tests import fakegh


def _routes(
    attempt1: list[dict[str, object]], attempt2: list[dict[str, object]] | None = None
) -> dict:
    routes: dict[str, object] = {
        "repos/o/r/actions/workflows": {
            "workflows": [{"path": ".github/workflows/ci.yml", "id": 7}]
        },
        "repos/o/r/actions/workflows/7/runs": {
            "workflow_runs": [
                {
                    "id": 10,
                    "run_attempt": 2,
                    "created_at": "2026-08-01T00:00:00Z",
                    "conclusion": "success",
                }
            ]
        },
        "repos/o/r/actions/runs/10/attempts/1/jobs": {"jobs": attempt1},
    }
    if attempt2 is not None:
        routes["repos/o/r/actions/runs/10/attempts/2/jobs"] = {"jobs": attempt2}
    return routes


def test_scan_keeps_a_failed_then_passed_job_and_skips_the_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakegh.install(
        monkeypatch,
        _routes(
            [
                {"name": "sys local", "id": 5, "conclusion": "failure"},
                {"name": "Total Success", "id": 8, "conclusion": "failure"},
            ],
            [
                {"name": "sys local", "id": 6, "conclusion": "success"},
                {"name": "Total Success", "id": 9, "conclusion": "success"},
            ],
        ),
    )
    scan("o/r", "ci.yml", log=lambda *_args: None)
    flakes = load_state()["flakes"]
    assert len(flakes) == 1
    assert flakes[0]["job"] == "sys local"
    assert flakes[0]["job_id"] == "5"
    assert flakes[0]["oracle"] == "rerun"
    assert flakes[0]["date"] == "2026-08-01"
    assert load_state()["runs"]["10"]["attempts"] == 2


def test_second_scan_does_not_refetch_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = fakegh.install(
        monkeypatch,
        _routes(
            [{"name": "sys local", "id": 5, "conclusion": "failure"}],
            [{"name": "sys local", "id": 6, "conclusion": "success"}],
        ),
    )
    scan("o/r", "ci.yml", log=lambda *_args: None)
    fake.paths.clear()
    scan("o/r", "ci.yml", log=lambda *_args: None)
    assert not any("/jobs" in path for path in fake.paths)
    assert len(load_state()["flakes"]) == 1


def test_a_missing_attempt_records_the_run_without_a_flake(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = _routes([])
    routes["repos/o/r/actions/runs/10/attempts/1/jobs"] = None
    fakegh.install(monkeypatch, routes)
    scan("o/r", "ci.yml", log=lambda *_args: None)
    state = load_state()
    assert state["flakes"] == []
    assert state["runs"]["10"]["attempts"] == 2


def test_missing_workflow_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(monkeypatch, {"repos/o/r/actions/workflows": {"workflows": []}})
    with pytest.raises(SystemExit, match="not found"):
        scan("o/r", "ci.yml", log=lambda *_args: None)


def test_a_later_rerun_upgrades_the_corroborated_record(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"10": {"attempts": 1, "created": "2026-08-01", "corr": True}},
            "flakes": [
                {
                    "run_id": "10",
                    "job_id": 5,
                    "job": "sys local",
                    "date": "2026-08-01",
                    "oracle": "corroborated",
                    "sig": "not ok |N| podman healthcheck",
                    "raw": "not ok 12 |220| podman healthcheck",
                    "confirmed_in_runs": 2,
                }
            ],
        }
    )
    fakegh.install(
        monkeypatch,
        _routes(
            [{"name": "sys local", "id": 5, "conclusion": "failure"}],
            [{"name": "sys local", "id": 6, "conclusion": "success"}],
        ),
    )
    scan("o/r", "ci.yml", log=lambda *_args: None)
    flakes = load_state()["flakes"]
    assert len(flakes) == 1
    assert flakes[0]["job_id"] == "5"
    assert flakes[0]["oracle"] == "rerun"
    assert flakes[0]["sig"] == "not ok |N| podman healthcheck"
    assert "confirmed_in_runs" not in flakes[0]
    assert "no_log" not in flakes[0]
    assert load_state()["runs"]["10"]["attempts"] == 2


def test_state_for_another_repo_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state({"repo": "other/repo", "workflow": "ci.yml", "runs": {}, "flakes": []})
    fakegh.install(monkeypatch, {})
    with pytest.raises(SystemExit, match="other/repo"):
        scan("o/r", "ci.yml", log=lambda *_args: None)
