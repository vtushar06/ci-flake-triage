"""Failed-then-passed at test level, and the report rendered from it."""

from __future__ import annotations

from datetime import date

from flaketriage.testreport.flakes import build_report, select_history
from flaketriage.testreport.model import Observation, Origin, make_result, observe
from flaketriage.testreport.render import render_json, render_markdown


def _obs(
    *,
    key: str = "pytest:tests/test_a.py::test_race",
    status: str = "failed",
    attempt: int = 1,
    run_id: str = "9",
    scope: str = "job:unit",
    message: str = "",
    sha: str = "abc",
    day: str = "2026-08-01",
    job: str = "unit",
    intra: bool = False,
    ordinal: int = 0,
    position: int = 0,
    basis: str = "window",
) -> Observation:
    result = make_result(
        framework="pytest",
        suite="tests/test_a.py",
        name="test_race",
        parameters="",
        file="tests/test_a.py",
        line=10,
        key=key,
        status=status,
        variant="pytest",
        format="junit",
        duration_s=0.2 if status == "failed" else 0.1,
        message=message,
        message_type="AssertionError" if message else "",
        ordinal=ordinal,
        position=position,
        intra_flake=intra,
        truncated=False,
    )
    return observe(
        result,
        Origin(
            repo="o/r",
            run_id=run_id,
            attempt=attempt,
            attempt_basis=basis,
            head_sha=sha,
            date=day,
            job=job,
            job_id="11" if attempt == 1 else "12",
            artifact_name="junit",
            scope=scope,
        ),
    )


def test_failed_then_passed_is_one_flake_and_absence_is_not_a_pass() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, message="AssertionError: port closed"),
            _obs(status="passed", attempt=2, message=""),
            _obs(
                key="pytest:tests/test_a.py::test_only_failed",
                status="failed",
                attempt=1,
                message="no",
            ),
            _obs(key="pytest:tests/test_a.py::test_skip", status="failed", attempt=1, message="no"),
            _obs(key="pytest:tests/test_a.py::test_skip", status="skipped", attempt=2),
        ]
    )
    assert len(report.confirmed) == 1
    flake = report.confirmed[0]
    assert flake.test_key == "pytest:tests/test_a.py::test_race"
    assert flake.flake_runs == 1
    assert flake.jobs == ("unit",)
    assert flake.messages[0].count == 1
    assert "port closed" in flake.messages[0].example
    assert report.regressed == ()
    assert report.intra_only == ()


def test_pass_then_fail_is_a_regression_not_a_flake() -> None:
    report = build_report(
        [
            _obs(status="passed", attempt=1),
            _obs(status="failed", attempt=2, message="later"),
        ]
    )
    assert report.confirmed == ()
    assert len(report.regressed) == 1
    assert [view.status for view in report.regressed[0].patterns[0].attempts] == [
        "passed",
        "failed",
    ]


def test_fail_then_pass_then_fail_stays_confirmed() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, message="once"),
            _obs(status="passed", attempt=2),
            _obs(status="failed", attempt=3, message="once"),
        ]
    )
    assert len(report.confirmed) == 1
    assert report.regressed == ()
    assert report.confirmed[0].messages[0].count == 2


def test_different_scopes_do_not_pair() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, scope="job:unit", job="unit"),
            _obs(status="passed", attempt=2, scope="job:integration", job="integration"),
        ]
    )
    assert report.confirmed == ()


def test_intra_attempt_is_separate_until_a_later_attempt_passes() -> None:
    only = build_report([_obs(status="passed", attempt=1, intra=True, message="race")])
    assert len(only.intra_only) == 1
    assert only.confirmed == ()
    assert "race" in only.intra_only[0].messages[0].example
    both = build_report(
        [
            _obs(status="failed", attempt=1, message="race"),
            _obs(status="passed", attempt=2, intra=True, message="race"),
        ]
    )
    assert len(both.confirmed) == 1
    assert both.intra_only == ()
    assert both.confirmed[0].patterns[0].attempts[1].intra is True


def test_ordinals_inside_one_attempt_count_as_intra() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, ordinal=0, position=0, message="no"),
            _obs(status="passed", attempt=1, ordinal=1, position=1),
        ]
    )
    assert len(report.intra_only) == 1
    assert report.confirmed == ()


def test_disagreement_on_the_commit_is_not_a_pair() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, sha="aaa", message="no"),
            _obs(status="passed", attempt=2, sha="bbb"),
        ]
    )
    assert report.confirmed == ()
    assert report.sha_mismatch == 1


def test_unknown_attempt_is_history_only() -> None:
    report = build_report([_obs(status="failed", attempt=0, basis="unknown", message="no")])
    assert report.confirmed == ()
    assert report.unpaired == 1
    assert report.observations == 1


def test_window_drops_other_days_and_undated_rows() -> None:
    rows = [
        _obs(status="failed", attempt=1, day="2026-08-01", message="old"),
        _obs(status="passed", attempt=2, day="2026-08-01"),
        _obs(status="failed", attempt=1, run_id="10", day="2026-09-01", message="new"),
        _obs(status="passed", attempt=2, run_id="10", day="2026-09-01"),
        _obs(status="failed", attempt=1, run_id="11", day="not-a-day", message="bad"),
    ]
    report = build_report(rows, since=date(2026, 8, 1), until=date(2026, 8, 31))
    assert report.confirmed[0].flake_runs == 1
    assert report.since == "2026-08-01"
    assert report.until == "2026-08-31"
    assert report.undated == 1
    open_report = build_report(rows)
    assert open_report.undated == 1
    assert open_report.confirmed[0].flake_runs == 2


def test_history_filters() -> None:
    rows = [
        _obs(status="failed", attempt=1, message="port closed"),
        _obs(status="passed", attempt=2),
        _obs(key="go:p::TestOther", status="failed", attempt=1, run_id="3"),
    ]
    assert len(select_history(rows, test_key="pytest:tests/test_a.py::test_race")) == 2
    assert len(select_history(rows, contains="port closed")) == 1
    assert len(select_history(rows, suite="tests/test_a.py")) == 3
    assert select_history(rows, since=date(2026, 9, 1)) == ()
    assert select_history(rows)[0].attempt == 1


def test_markdown_and_json_share_the_flake() -> None:
    report = build_report(
        [
            _obs(status="failed", attempt=1, message="AssertionError: port <closed>"),
            _obs(status="passed", attempt=2),
        ]
    )
    text = render_markdown(report)
    assert "# flaky tests" in text
    assert "failed and later passed" in text
    assert "pytest:tests/test_a.py::test_race" in text
    assert "port <closed>" in text
    assert "https://github.com/o/r/actions/runs/9/job/11" in text
    payload = render_json(report)
    assert '"schema": 1' in payload
    assert "port <closed>" in payload
    assert payload.endswith("\n")
