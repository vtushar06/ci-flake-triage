"""Ledger, local ingest, and artifact-to-attempt pairing."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from flaketriage.testreport.assign import ArtifactRef, JobSpan, assign_artifacts
from flaketriage.testreport.errors import ReportError
from flaketriage.testreport.ingest import LocalRequest, ingest_corpus, ingest_path, ingest_run
from flaketriage.testreport.ledger import Ledger
from flaketriage.testreport.model import Observation

from tests import fakegh

PYTEST_FAIL = b"""<testsuite name="pytest">
  <testcase classname="tests.test_widget" name="test_race" file="tests/test_widget.py" time="0.02">
    <failure message="AssertionError: port closed">AssertionError: port closed</failure>
  </testcase>
</testsuite>
"""
PYTEST_PASS = b"""<testsuite name="pytest">
  <testcase classname="tests.test_widget" name="test_race" file="tests/test_widget.py" time="0.01"/>
</testsuite>
"""


def _zip(*members: tuple[str, bytes]) -> bytes:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        for name, body in members:
            archive.writestr(name, body)
    return payload.getvalue()


def _when(text: str) -> datetime:
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(UTC)


def test_window_field_name_and_solo_assignment() -> None:
    jobs = [
        JobSpan(1, "unit", "11", _when("2026-08-01T00:00:00Z"), _when("2026-08-01T00:05:00Z")),
        JobSpan(2, "unit", "12", _when("2026-08-01T01:00:00Z"), _when("2026-08-01T01:05:00Z")),
    ]
    early = ArtifactRef("1", "junit", _when("2026-08-01T00:05:10Z"), False, 10, None)
    late = ArtifactRef("2", "junit", _when("2026-08-01T01:05:10Z"), False, 10, None)
    named = ArtifactRef("3", "junit-attempt-2", None, False, 10, None)
    field = ArtifactRef("4", "junit", _when("2026-08-01T00:05:10Z"), False, 10, 2)
    assigned = assign_artifacts(
        [early, late, named, field], jobs, attempt_count=2, grace=timedelta(seconds=600)
    )
    by_id = {item.artifact.artifact_id: item for item in assigned}
    assert (by_id["1"].attempt, by_id["1"].basis, by_id["1"].scope) == (1, "window", "job:unit")
    assert (by_id["2"].attempt, by_id["2"].basis) == (2, "window")
    assert (by_id["3"].attempt, by_id["3"].basis) == (2, "name")
    assert by_id["3"].scope == "job:unit"
    # The explicit attempt wins even when the timestamp sits in attempt 1.
    assert (by_id["4"].attempt, by_id["4"].basis) == (2, "field")
    solo = assign_artifacts(
        [ArtifactRef("9", "junit", None, False, 1, None)],
        [],
        attempt_count=1,
        grace=timedelta(0),
    )
    assert solo[0].basis == "solo"
    assert solo[0].attempt == 1


def test_duplicate_artifact_names_get_separate_scopes() -> None:
    jobs = [
        JobSpan(1, "unit", "11", _when("2026-08-01T00:00:00Z"), _when("2026-08-01T00:10:00Z")),
        JobSpan(1, "lint", "12", _when("2026-08-01T00:00:00Z"), _when("2026-08-01T00:10:00Z")),
    ]
    first = ArtifactRef("1", "junit", _when("2026-08-01T00:01:00Z"), False, 1, None)
    second = ArtifactRef("2", "junit", _when("2026-08-01T00:02:00Z"), False, 1, None)
    assigned = assign_artifacts([second, first], jobs, attempt_count=1, grace=timedelta(seconds=60))
    scopes = {item.artifact.artifact_id: item.scope for item in assigned}
    assert scopes["1"] == "artifact:junit#0"
    assert scopes["2"] == "artifact:junit#1"


def test_artifact_named_like_a_job_uses_the_job_scope() -> None:
    jobs = [
        JobSpan(
            1, "unit / linux", "11", _when("2026-08-01T00:00:00Z"), _when("2026-08-01T00:05:00Z")
        ),
        JobSpan(1, "lint", "12", _when("2026-08-01T00:00:00Z"), _when("2026-08-01T00:05:00Z")),
    ]
    artifact = ArtifactRef("1", "unit", _when("2026-08-01T00:01:00Z"), False, 1, None)
    assigned = assign_artifacts([artifact], jobs, attempt_count=1, grace=timedelta(seconds=30))
    assert assigned[0].scope == "job:unit / linux"
    assert assigned[0].job_id == "11"


def test_ledger_round_trip_skip_and_corrupt_line(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger")
    observation = Observation.from_json(
        {
            "v": 1,
            "run_id": "9",
            "attempt": 1,
            "test_key": "pytest:t.py::test_a",
            "status": "failed",
            "date": "2026-08-01",
            "message": "no",
        }
    )
    assert observation is not None
    ledger.remember("src", {"format": "junit"}, [observation])
    loaded, problems = ledger.load()
    assert problems == []
    assert loaded[0].test_key == "pytest:t.py::test_a"
    assert loaded[0].message == "no"
    assert ledger.get("src") is not None
    shard = next((tmp_path / "ledger" / "shards").iterdir())
    shard.write_text(shard.read_text(encoding="utf-8") + "{not json}\n" + "{}\n", encoding="utf-8")
    _loaded, problems = ledger.load()
    assert len(problems) == 2
    assert ledger.forget("src") is True
    assert ledger.forget("src") is False
    assert ledger.load() == ([], [])


def test_ledger_rejects_a_bad_index(tmp_path: Path) -> None:
    root = tmp_path / "ledger"
    root.mkdir()
    (root / "sources.json").write_text("{", encoding="utf-8")
    with pytest.raises(ReportError, match="not valid JSON"):
        Ledger(root).load()
    (root / "sources.json").write_text(json.dumps({"schema": 99, "sources": {}}), encoding="utf-8")
    with pytest.raises(ReportError, match="schema"):
        Ledger(root).load()


def test_local_attempts_pair_and_a_zip_member_is_selected(tmp_path: Path) -> None:
    first = tmp_path / "a.xml"
    second = tmp_path / "b.xml"
    first.write_bytes(PYTEST_FAIL)
    second.write_bytes(PYTEST_PASS)
    ledger = Ledger(tmp_path / "ledger")
    common = {"run_id": "9", "repo": "o/r", "head_sha": "abc", "job": "unit", "date": "2026-08-01"}
    ingest_path(LocalRequest(path=first, attempt=1, **common), ledger=ledger)  # type: ignore[arg-type]
    again = ingest_path(LocalRequest(path=first, attempt=1, **common), ledger=ledger)  # type: ignore[arg-type]
    assert again.skipped == 1
    assert again.sources == 0
    ingest_path(LocalRequest(path=second, attempt=2, **common), ledger=ledger)  # type: ignore[arg-type]
    from flaketriage.testreport.flakes import build_report

    report = build_report(ledger.load()[0])
    assert report.confirmed[0].test_key == "pytest:tests/test_widget.py::test_race"
    forced = ingest_path(
        LocalRequest(path=first, attempt=1, **common),  # type: ignore[arg-type]
        ledger=ledger,
        force=True,
    )
    assert forced.sources == 1

    archive = tmp_path / "reports.zip"
    archive.write_bytes(
        _zip(("dir/", b""), ("dir/../junit.xml", PYTEST_FAIL), ("notes.txt", b"hi"))
    )
    summary = ingest_path(
        LocalRequest(path=archive, attempt=3, artifact_name="junit", **common),  # type: ignore[arg-type]
        ledger=ledger,
    )
    assert summary.sources == 1
    stored = ledger.load()[0]
    assert any(item.member == "junit.xml" for item in stored)
    assert not (tmp_path / "junit.xml").exists()


def test_directory_ingest_skips_unrelated_files(tmp_path: Path) -> None:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "README.md").write_text("nope", encoding="utf-8")
    (tmp_path / "reports" / "junit.xml").write_bytes(PYTEST_PASS)
    outside = tmp_path / "real.xml"
    outside.write_bytes(PYTEST_FAIL)
    link = tmp_path / "reports" / "link.xml"
    link.symlink_to(outside)
    summary = ingest_path(
        LocalRequest(
            path=tmp_path / "reports",
            run_id="9",
            attempt=1,
            date="2026-08-01",
            job="unit",
        )
    )
    assert summary.sources == 1
    assert summary.observations == 1


def test_bad_local_arguments(tmp_path: Path) -> None:
    path = tmp_path / "t.xml"
    path.write_bytes(PYTEST_PASS)
    with pytest.raises(ReportError, match="YYYY-MM-DD"):
        ingest_path(LocalRequest(path=path, run_id="1", attempt=1, date="yesterday"))
    with pytest.raises(ReportError, match="attempt"):
        ingest_path(LocalRequest(path=path, run_id="1", attempt=0, date="2026-08-01"))


def test_github_rerun_ingests_each_attempt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from flaketriage.store import save_state

    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"9": {"attempts": 2, "created": "2026-08-01"}},
            "flakes": [],
        }
    )
    fake = fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9": {
                "id": 9,
                "run_attempt": 2,
                "created_at": "2026-08-01T00:00:00Z",
                "head_sha": "abc123",
            },
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "id": 1,
                        "name": "junit",
                        "created_at": "2026-08-01T00:05:10Z",
                        "expired": False,
                        "size_in_bytes": 100,
                    },
                    {
                        "id": 2,
                        "name": "junit",
                        "created_at": "2026-08-01T01:05:10Z",
                        "expired": False,
                        "size_in_bytes": 100,
                    },
                    {
                        "id": 3,
                        "name": "journal-unit.log",
                        "created_at": "2026-08-01T00:05:10Z",
                        "expired": False,
                        "size_in_bytes": 100,
                    },
                    {
                        "id": 4,
                        "name": "junit",
                        "created_at": "2026-08-01T00:05:10Z",
                        "expired": True,
                        "size_in_bytes": 100,
                    },
                ]
            },
            "repos/o/r/actions/runs/9/attempts/1/jobs": {
                "jobs": [
                    {
                        "id": 11,
                        "name": "unit",
                        "conclusion": "failure",
                        "started_at": "2026-08-01T00:00:00Z",
                        "completed_at": "2026-08-01T00:05:00Z",
                    }
                ]
            },
            "repos/o/r/actions/runs/9/attempts/2/jobs": {
                "jobs": [
                    {
                        "id": 12,
                        "name": "unit",
                        "conclusion": "success",
                        "started_at": "2026-08-01T01:00:00Z",
                        "completed_at": "2026-08-01T01:05:00Z",
                    }
                ]
            },
            "repos/o/r/actions/artifacts/1/zip": _zip(("dir/junit.xml", PYTEST_FAIL)),
            "repos/o/r/actions/artifacts/2/zip": _zip(("dir/junit.xml", PYTEST_PASS)),
        },
    )
    summary = ingest_corpus()
    assert summary.errors == []
    assert summary.sources == 2
    assert any("expired" in note for note in summary.notes)
    from flaketriage.testreport.flakes import build_report
    from flaketriage.testreport.ledger import Ledger

    report = build_report(Ledger().load()[0])
    assert report.confirmed[0].flake_runs == 1
    assert report.confirmed[0].patterns[0].head_sha == "abc123"
    # The journal artifact is not downloaded.
    assert "repos/o/r/actions/artifacts/3/zip" not in fake.paths


def test_unknown_attempt_is_stored_but_not_paired(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/4": {
                "run_attempt": 2,
                "created_at": "2026-08-02T00:00:00Z",
                "head_sha": "def",
            },
            "repos/o/r/actions/runs/4/artifacts": {
                "artifacts": [
                    {"id": 8, "name": "junit", "expired": False, "size_in_bytes": 20},
                ]
            },
            "repos/o/r/actions/runs/4/attempts/1/jobs": {"jobs": []},
            "repos/o/r/actions/runs/4/attempts/2/jobs": {"jobs": []},
            "repos/o/r/actions/artifacts/8/zip": _zip(("junit.xml", PYTEST_FAIL)),
        },
    )
    summary = ingest_run("o/r", "4")
    assert summary.sources == 1
    from flaketriage.testreport.flakes import build_report
    from flaketriage.testreport.ledger import Ledger

    report = build_report(Ledger().load()[0])
    assert report.confirmed == ()
    assert report.unpaired == 1


def test_corpus_without_reruns_is_a_quiet_success() -> None:
    from flaketriage.store import save_state

    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 1, "created": "2026-08-01"}},
            "flakes": [],
        }
    )
    summary = ingest_corpus()
    assert summary.exit_code == 0
    assert summary.notes == ["no re-run runs in the corpus"]


def test_bad_regex_is_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(
        monkeypatch,
        {"repos/o/r/actions/runs/1": {"run_attempt": 1, "created_at": "2026-08-01T00:00:00Z"}},
    )
    with pytest.raises(ReportError, match="artifact-regex"):
        ingest_run("o/r", "1", artifact_regex="(")
