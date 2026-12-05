"""Job chains: which retried GitLab jobs are confirmed flakes."""

from __future__ import annotations

import pytest
from flaketriage.providers.gitlab.history import (
    attempt_count,
    chains_of,
    failed_only,
    failed_then_passed,
    passing_twin,
    pipeline_conclusion,
    terminal,
    with_attempts,
)
from flaketriage.providers.model import Job


def _job(
    job_id: str,
    name: str = "pytest",
    conclusion: str = "failure",
    stage: str = "test",
    web_url: str = "",
) -> Job:
    return Job(
        id=job_id,
        name=name,
        conclusion=conclusion,
        stage=stage,
        web_url=web_url or f"https://gitlab.example/acme/widgets/-/jobs/{job_id}",
    )


def _grouped(jobs: list[Job]) -> dict[str, tuple[Job, ...]]:
    return with_attempts(chains_of(jobs))


def test_a_failure_followed_by_a_pass_is_the_failed_job() -> None:
    grouped = _grouped(
        [
            _job("2", conclusion="success"),
            _job("1", conclusion="failure"),
        ]
    )
    found = failed_then_passed(grouped)
    assert [item.job_id for item in found] == ["1"]
    assert found[0].name == "pytest"
    assert attempt_count(grouped) == 2
    assert [job.attempt for job in grouped["pytest"]] == [1, 2]


def test_the_latest_failure_is_the_one_recorded_when_several_failed() -> None:
    grouped = _grouped(
        [
            _job("3", conclusion="success"),
            _job("1", conclusion="failure"),
            _job("2", conclusion="failure"),
        ]
    )
    found = failed_then_passed(grouped)
    assert [item.job_id for item in found] == ["2"]


def test_a_chain_that_is_still_failing_is_not_confirmed() -> None:
    grouped = _grouped(
        [
            _job("2", conclusion="failure"),
            _job("1", conclusion="failure"),
        ]
    )
    assert failed_then_passed(grouped) == []


def test_a_single_attempt_is_not_a_rerun() -> None:
    grouped = _grouped([_job("1", conclusion="success")])
    assert attempt_count(grouped) == 1
    assert failed_then_passed(grouped) == []
    assert failed_only(grouped) == []


def test_a_cancelled_attempt_between_failure_and_success_stays_a_flake() -> None:
    grouped = _grouped(
        [
            _job("1", conclusion="failure"),
            _job("2", conclusion="cancelled"),
            _job("3", conclusion="success"),
        ]
    )
    assert [item.job_id for item in failed_then_passed(grouped)] == ["1"]


def test_skipped_then_success_is_not_a_failure() -> None:
    grouped = _grouped(
        [
            _job("1", conclusion="skipped"),
            _job("2", conclusion="success"),
        ]
    )
    assert failed_then_passed(grouped) == []


def test_two_jobs_are_independent_when_only_one_was_retried() -> None:
    grouped = _grouped(
        [
            _job("1", name="pytest", conclusion="failure"),
            _job("4", name="lint", conclusion="failure"),
            _job("5", name="lint", conclusion="success"),
            _job("3", name="pytest", conclusion="success"),
            _job("2", name="pytest", conclusion="failure"),
        ]
    )
    # pytest was tried three times, lint twice. The pipeline attempt count
    # is the longer chain, and both passing tails are flakes.
    assert attempt_count(grouped) == 3
    by_name = {item.name: item.job_id for item in failed_then_passed(grouped)}
    assert by_name == {"pytest": "2", "lint": "4"}


def test_the_same_name_in_two_stages_does_not_confirm_across_stages() -> None:
    grouped = _grouped(
        [
            _job("1", name="test", conclusion="failure", stage="unit"),
            _job("2", name="test", conclusion="success", stage="integration"),
        ]
    )
    assert set(grouped) == {"test (unit)", "test (integration)"}
    assert failed_then_passed(grouped) == []
    assert attempt_count(grouped) == 1


def test_a_retry_inside_one_of_two_stages_uses_the_disambiguated_name() -> None:
    grouped = _grouped(
        [
            _job("1", name="test", conclusion="failure", stage="unit"),
            _job("2", name="test", conclusion="success", stage="unit"),
            _job("3", name="test", conclusion="success", stage="integration"),
        ]
    )
    found = failed_then_passed(grouped)
    assert [(item.name, item.job_id) for item in found] == [("test (unit)", "1")]


def test_never_retried_failures_are_the_corroboration_inputs() -> None:
    grouped = _grouped(
        [
            _job("1", name="pytest", conclusion="failure"),
            _job("2", name="lint", conclusion="failure"),
            _job("3", name="lint", conclusion="success"),
        ]
    )
    only = failed_only(grouped)
    assert [job.name for job in only] == ["pytest"]


def test_the_passing_twin_is_the_latest_success() -> None:
    grouped = _grouped(
        [
            _job("1", conclusion="failure"),
            _job("2", conclusion="success"),
        ]
    )
    twin = passing_twin(grouped, "pytest", "1")
    assert twin is not None and twin.id == "2"
    assert passing_twin(grouped, "pytest", "2") is None
    assert passing_twin(grouped, "missing", "1") is None


def test_an_empty_pipeline_still_has_one_attempt() -> None:
    assert attempt_count({}) == 1


def test_a_non_numeric_job_id_is_rejected() -> None:
    with pytest.raises(ValueError, match="non-numeric"):
        chains_of([_job("nope")])


def test_pipeline_words_match_the_scan_comparisons() -> None:
    assert pipeline_conclusion("failed") == "failure"
    assert pipeline_conclusion("canceled") == "cancelled"
    assert pipeline_conclusion("success") == "success"
    assert terminal("success")
    assert terminal("failed")
    assert terminal("canceled")
    assert terminal("skipped")
    assert not terminal("running")
    assert not terminal("manual")
    assert not terminal("pending")
