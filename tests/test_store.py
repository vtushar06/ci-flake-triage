import json
import os
from pathlib import Path

import pytest
from flaketriage import store
from flaketriage.paths import corpus_path
from flaketriage.store import empty_state, load_state, save_state

ROOT = Path(__file__).resolve().parents[1] / "data" / "corpus.json"


def test_missing_corpus_is_empty_and_creates_nothing() -> None:
    assert load_state() == empty_state()
    assert empty_state()["schema"] == 2
    assert not corpus_path().exists()


def test_v1_shape_becomes_schema_2_and_saving_twice_matches() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-08-01"}},
            "flakes": [{"run_id": "1", "job_id": 5, "job": "sys", "date": "2026-08-01"}],
        }
    )
    assert not any(path.suffix == ".tmp" for path in corpus_path().parent.iterdir())
    loaded = load_state()
    assert loaded["schema"] == 2
    assert loaded["flakes"][0]["job_id"] == "5"
    assert loaded["flakes"][0]["oracle"] == "rerun"
    first = corpus_path().read_bytes()
    save_state(load_state())
    assert corpus_path().read_bytes() == first


def test_duplicate_jobs_collapse_to_the_rerun_record() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "9",
                    "job_id": "4",
                    "job": "sys",
                    "date": "2026-08-01",
                    "oracle": "corroborated",
                    "sig": "not ok |N| podman healthcheck",
                    "raw": "not ok 1 podman healthcheck",
                    "confirmed_in_runs": 3,
                },
                {
                    "run_id": "9",
                    "job_id": 4,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": None,
                    "no_log": True,
                },
            ],
        }
    )
    flakes = load_state()["flakes"]
    assert len(flakes) == 1
    assert flakes[0]["job_id"] == "4"
    assert flakes[0]["oracle"] == "rerun"
    assert flakes[0]["sig"] == "not ok |N| podman healthcheck"
    assert "no_log" not in flakes[0]
    assert "confirmed_in_runs" not in flakes[0]


def test_committed_v1_corpus_migrates() -> None:
    raw = json.loads(ROOT.read_text(encoding="utf-8"))
    assert "schema" not in raw
    destination = corpus_path()
    destination.parent.mkdir(parents=True)
    destination.write_text(ROOT.read_text(encoding="utf-8"), encoding="utf-8")

    state = load_state()
    flakes = state["flakes"]
    assert state["schema"] == 2
    assert len(flakes) == 1257
    assert all(isinstance(flake["job_id"], str) for flake in flakes)
    assert all(isinstance(flake["run_id"], str) for flake in flakes)
    assert {flake["oracle"] for flake in flakes} <= {"rerun", "corroborated"}
    assert sum(flake["oracle"] == "rerun" for flake in flakes) == 1196
    assert sum(flake["oracle"] == "corroborated" for flake in flakes) == 61
    assert sum(1 for flake in flakes if flake.get("no_log")) == 580
    assert sum(1 for flake in flakes if flake.get("context")) == 79
    # the four jobs that v1 stored twice, once corroborated and once as no-log
    for job_id in ("98264135878", "98197170457", "97996913695", "96693408631"):
        matches = [flake for flake in flakes if flake["job_id"] == job_id]
        assert len(matches) == 1
        assert matches[0]["oracle"] == "rerun"
        assert matches[0]["sig"]
        assert "no_log" not in matches[0]

    save_state(state)
    first = destination.read_bytes()
    save_state(load_state())
    assert destination.read_bytes() == first


def test_the_signature_wins_whichever_duplicate_came_first() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "note": "kept",
            "flakes": [
                {
                    "run_id": "9",
                    "job_id": 4,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": None,
                    "no_log": True,
                    "note": "from the rerun pass",
                },
                {
                    "run_id": "9",
                    "job_id": "4",
                    "job": "sys",
                    "date": "2026-08-01",
                    "oracle": "corroborated",
                    "sig": "not ok |N| podman healthcheck",
                    "raw": "not ok 1 podman healthcheck",
                },
                {
                    "run_id": "8",
                    "job_id": 1,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": None,
                    "no_log": True,
                },
                {
                    "run_id": "8",
                    "job_id": "1",
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": None,
                    "no_log": True,
                },
            ],
        }
    )
    state = load_state()
    assert state["note"] == "kept"
    upgraded = next(flake for flake in state["flakes"] if flake["job_id"] == "4")
    assert upgraded["oracle"] == "rerun"
    assert upgraded["sig"] == "not ok |N| podman healthcheck"
    assert upgraded["note"] == "from the rerun pass"
    assert "no_log" not in upgraded
    kept_missing = next(flake for flake in state["flakes"] if flake["job_id"] == "1")
    assert kept_missing["no_log"] is True
    assert kept_missing["sig"] is None


def test_fsync_failure_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(empty_state())
    before = corpus_path().read_bytes()

    def boom(_fd: int) -> None:
        raise OSError("disk")

    monkeypatch.setattr(store.os, "fsync", boom)
    with pytest.raises(OSError, match="disk"):
        save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": []})
    assert corpus_path().read_bytes() == before
    assert list(corpus_path().parent.iterdir()) == [corpus_path()]


def test_a_durable_write_fsyncs_the_file_and_the_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    real = os.fsync

    def spy(fd: int) -> None:
        calls.append(fd)
        real(fd)

    monkeypatch.setattr(store.os, "fsync", spy)
    save_state(empty_state())
    assert len(calls) >= 2
