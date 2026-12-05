"""Scan, extract, corroborate, diff, and report against a fake GitLab."""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from pathlib import Path

import pytest
from flaketriage.artifacts import fetch
from flaketriage.attemptdiff import render
from flaketriage.classify import classify
from flaketriage.cli import hoist_globals, main
from flaketriage.corroborate import corroborate
from flaketriage.dashboard import build_model, render_html
from flaketriage.export import render as render_export
from flaketriage.extract import extract_all
from flaketriage.ingest import scan
from flaketriage.match import fetch_issues
from flaketriage.profile import active, clear_cache
from flaketriage.providers.links import gitlab_job_url, issue_url, job_url
from flaketriage.quarantine import build as build_quarantine
from flaketriage.report import build_report
from flaketriage.signatures import prepare_log
from flaketriage.store import load_state, save_state

from tests.fakegitlab import install, project_path

PROJECT = "acme/widgets"
ROOT = project_path(PROJECT)
TRACE = (
    "\x1b[0Ksection_start:1710000000:step_script\r\x1b[0KRunning pytest\n"
    "2026-08-01T03:05:00.000000Z 01O \x1b[31mFAILED tests/test_app.py::test_retry\x1b[0m\n"
    "section_end:1710000001:step_script\r\x1b[0K"
)
PASS_TRACE = "collected 1 item\ntests/test_app.py . [100%]\n"
OTHER_TRACE = "noise\nFAILED tests/test_app.py::test_retry\n"


def _project(config: str | None = None) -> dict[str, object]:
    return {
        "id": 9,
        "path_with_namespace": PROJECT,
        "ci_config_path": config,
        "web_url": "https://gitlab.example.com/acme/widgets",
    }


def _pipeline(
    pipeline_id: int,
    status: str,
    *,
    updated: str = "2026-08-01T04:00:00.000Z",
    created: str = "2026-08-01T03:04:05.000Z",
) -> dict[str, object]:
    return {
        "id": pipeline_id,
        "status": status,
        "created_at": created,
        "updated_at": updated,
        "sha": "abc123",
        "ref": "main",
        "source": "push",
        "web_url": f"https://gitlab.example.com/acme/widgets/-/pipelines/{pipeline_id}",
        "project_id": 9,
    }


def _job(
    job_id: int,
    name: str,
    status: str,
    *,
    stage: str = "test",
) -> dict[str, object]:
    return {
        "id": job_id,
        "status": status,
        "stage": stage,
        "name": name,
        "allow_failure": False,
        "created_at": "2026-08-01T03:05:00.000Z",
        "web_url": f"https://gitlab.example.com/acme/widgets/-/jobs/{job_id}",
        "failure_reason": "script_failure" if status == "failed" else None,
    }


def _routes() -> dict[str, object]:
    return {
        ROOT: _project(None),
        project_path("9"): _project(None),
        f"{ROOT}/pipelines": [
            _pipeline(10, "success"),
            _pipeline(11, "running", updated="2026-08-01T05:00:00.000Z"),
            _pipeline(
                20, "failed", created="2026-08-02T01:00:00.000Z", updated="2026-08-02T01:10:00.000Z"
            ),
        ],
        f"{ROOT}/pipelines/10/jobs": [
            _job(8, "Total Success", "success"),
            _job(7, "Total Success", "failed"),
            _job(2, "pytest", "success"),
            _job(1, "pytest", "failed"),
            _job(4, "lint", "success"),
        ],
        f"{ROOT}/pipelines/20/jobs": [_job(30, "pytest", "failed")],
        f"{ROOT}/jobs/1/trace": TRACE,
        f"{ROOT}/jobs/2/trace": PASS_TRACE,
        f"{ROOT}/jobs/30/trace": OTHER_TRACE,
        f"{ROOT}/issues": [
            {
                "iid": 15,
                "title": "retry flake in test_retry",
                "description": "FAILED tests/test_app.py::test_retry on the runner",
            }
        ],
    }


def _use_gitlab_profile(workspace: Path) -> None:
    (workspace / "flaketriage.toml").write_text(
        'profile = "gitlab"\nprovider = "gitlab"\n',
        encoding="utf-8",
    )
    clear_cache()


def test_prepare_log_strips_runner_framing_and_leaves_github_logs_alone() -> None:
    cleaned = prepare_log(TRACE, "gitlab")
    assert "FAILED tests/test_app.py::test_retry" in cleaned
    assert "section_start" not in cleaned
    assert "\x1b" not in cleaned
    assert prepare_log(TRACE, "github") == TRACE


def test_scan_records_the_failed_attempt_and_skips_a_running_pipeline(
    workspace: Path,
) -> None:
    _use_gitlab_profile(workspace)
    fake = install(_routes())
    scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)
    state = load_state()
    assert state["provider"] == "gitlab"
    assert state["endpoint"] == "https://gitlab.example.com"
    assert state["repo"] == PROJECT
    assert state["workflow"] == ".gitlab-ci.yml"
    assert set(state["runs"]) == {"10", "20"}
    assert state["runs"]["10"]["attempts"] == 2
    assert state["runs"]["10"]["updated"] == "2026-08-01T04:00:00.000Z"
    flakes = state["flakes"]
    assert len(flakes) == 1
    assert flakes[0]["job_id"] == "1"
    assert flakes[0]["job"] == "pytest"
    assert flakes[0]["oracle"] == "rerun"
    assert flakes[0]["date"] == "2026-08-01"
    assert flakes[0]["web_url"].endswith("/-/jobs/1")
    assert "11" not in state["runs"]
    assert any("include_retried=true" in url for url in fake.urls)
    assert all(method == "GET" for method in fake.methods)
    assert all("test-token" not in url for url in fake.urls)

    before = len(fake.urls)
    scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)
    assert not any(url.endswith("/jobs") or "/jobs?" in url for url in fake.urls[before:])
    assert len(load_state()["flakes"]) == 1


def test_a_numeric_project_id_is_stored_as_the_path(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    install(_routes())
    scan("9", ".gitlab-ci.yml", log=lambda *_args: None)
    assert load_state()["repo"] == PROJECT


def test_the_wrong_ci_file_and_a_missing_project_fail(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    install(_routes())
    with pytest.raises(SystemExit, match="GitLab CI config"):
        scan(PROJECT, "ci.yml", log=lambda *_args: None)
    install({ROOT: None})
    with pytest.raises(SystemExit, match="not found"):
        scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)


def test_extract_corroborate_diff_and_the_report_use_gitlab_urls(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    install(_routes())
    scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)
    extract_all(log=lambda *_args: None)
    flake = load_state()["flakes"][0]
    assert flake["sig"] == "FAILED tests/test_app.py::test_retry"
    assert classify(flake["sig"], flake["raw"])[0] == "test"

    corroborate(log=lambda *_args: None)
    added = [item for item in load_state()["flakes"] if item.get("oracle") == "corroborated"]
    assert len(added) == 1
    assert added[0]["job_id"] == "30"
    assert added[0]["sig"] == flake["sig"]
    assert load_state()["runs"]["20"]["corr"] is True

    lines = render("1", log=lambda *_args: None)
    assert lines is not None
    assert any("FAILED tests/test_app.py::test_retry" in line for line in lines)

    issues = fetch_issues(PROJECT)
    assert issues == [
        {
            "number": 15,
            "title": "retry flake in test_retry",
            "body": "FAILED tests/test_app.py::test_retry on the runner",
        }
    ]
    report = build_report(load_state(), issues, dt.date(2026, 8, 5))
    assert report.provider == "gitlab"
    assert report.endpoint == "https://gitlab.example.com"
    urls = [
        item.url for bucket in report.buckets for row in bucket.rows for item in row.occurrences
    ]
    assert any(url.endswith("/-/jobs/1") for url in urls)
    assert all(url.startswith("https://gitlab.example.com/") for url in urls)
    page = render_html(build_model(load_state(), today=dt.date(2026, 8, 5)))
    assert "https://gitlab.example.com/acme/widgets/-/jobs/" in page
    assert "javascript:" not in page
    exported = render_export(load_state(), "json", today=dt.date(2026, 8, 5))
    assert "https://gitlab.example.com/acme/widgets/-/jobs/" in exported


def test_a_short_gitlab_login_page_is_not_a_signature(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    routes = _routes()
    routes[f"{ROOT}/jobs/1/trace"] = "<!DOCTYPE html><html><body>Sign in · GitLab</body></html>"
    install(routes)
    scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)
    extract_all(log=lambda *_args: None)
    flake = load_state()["flakes"][0]
    assert flake["sig"] is None
    assert flake["no_log"] is True


def test_journal_reads_the_failing_job_archive(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("journal-pytest.log", b"journal line\n")
    routes = _routes()
    routes[f"{ROOT}/jobs/1/artifacts"] = buffer.getvalue()
    install(routes)
    scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)
    path = fetch("1", log=lambda *_args: None)
    assert path is not None
    assert Path(path).read_text(encoding="utf-8") == "journal line\n"


def test_a_github_corpus_is_not_scanned_as_gitlab(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    save_state(
        {
            "repo": "acme/widgets",
            "workflow": "ci.yml",
            "provider": "github",
            "runs": {},
            "flakes": [],
        }
    )
    install(_routes())
    with pytest.raises(SystemExit, match="github"):
        scan(PROJECT, ".gitlab-ci.yml", log=lambda *_args: None)


def test_created_window_source_and_ref_are_query_parameters(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    fake = install(_routes())
    assert (
        main(
            [
                "--provider",
                "gitlab",
                "--gitlab-url",
                "https://gitlab.example.com",
                "--gitlab-source",
                "push",
                "--gitlab-ref",
                "main",
                "scan",
                PROJECT,
                ".gitlab-ci.yml",
                "--created",
                "2026-08-01..2026-08-02",
            ]
        )
        == 0
    )
    listing = next(url for url in fake.urls if url.endswith("/pipelines") or "/pipelines?" in url)
    assert (
        "created_after=2026-08-01T00%3A00%3A00Z" in listing
        or "created_after=2026-08-01T00:00:00Z" in listing
    )
    assert "source=push" in listing
    assert "ref=main" in listing
    assert load_state()["source"] == "push"
    assert load_state()["ref"] == "main"


def test_job_and_issue_urls_reject_a_foreign_web_url() -> None:
    built = gitlab_job_url("acme/widgets", "15", "https://gitlab.example.com")
    assert built == "https://gitlab.example.com/acme/widgets/-/jobs/15"
    assert (
        job_url(
            "acme/widgets",
            "10",
            "15",
            provider="gitlab",
            endpoint="https://gitlab.example.com",
            web_url="javascript:alert(1)",
        )
        == built
    )
    assert (
        issue_url(
            "acme/widgets", 15, provider="gitlab", endpoint="https://gitlab.example.com/gitlab"
        )
        == "https://gitlab.example.com/gitlab/acme/widgets/-/issues/15"
    )
    assert job_url("acme/widgets", "10", "15") == (
        "https://github.com/acme/widgets/actions/runs/10/job/15"
    )
    assert (
        issue_url("not a repo", 1, provider="gitlab", endpoint="https://gitlab.example.com") is None
    )


def test_help_lists_the_gitlab_flags(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["-h"]) == 0
    text = capsys.readouterr().out
    assert "--provider" in text
    assert "--gitlab-url" in text
    assert "--gitlab-source" in text
    assert "--gitlab-ref" in text


def test_flags_after_the_command_are_hoisted() -> None:
    assert hoist_globals(["scan", "acme/widgets", ".gitlab-ci.yml", "--provider", "gitlab"]) == [
        "--provider",
        "gitlab",
        "scan",
        "acme/widgets",
        ".gitlab-ci.yml",
    ]
    assert hoist_globals(["--provider=gitlab", "scan", "acme/widgets", ".gitlab-ci.yml"])[0] == (
        "--provider=gitlab"
    )


def test_gitlab_profile_classifies_a_runner_system_failure(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    assert active().name == "gitlab"
    bucket, why = classify(
        "ERROR: Job failed (system failure): prepare environment",
        "ERROR: Job failed (system failure): prepare environment",
    )
    assert bucket == "infra"
    assert "runner" in why


def test_quarantine_issue_link_uses_the_gitlab_project(workspace: Path) -> None:
    _use_gitlab_profile(workspace)
    state = {
        "repo": PROJECT,
        "workflow": ".gitlab-ci.yml",
        "provider": "gitlab",
        "endpoint": "https://gitlab.example.com",
        "runs": {"10": {"attempts": 2, "created": "2026-08-01"}},
        "flakes": [
            {
                "run_id": "10",
                "job_id": "1",
                "job": "pytest",
                "date": "2026-08-01",
                "sig": "error: the widget flaked again on retry",
                "raw": "error: the widget flaked again on retry",
                "oracle": "rerun",
            }
        ],
    }
    document = build_quarantine(
        state,
        today=dt.date(2026, 8, 5),
        issues=[
            {
                "number": 15,
                "title": "retry flake in test_retry",
                "body": "the widget flaked again on retry while the runner was busy",
            }
        ],
        min_count=1,
        min_rate=0.0,
        quiet_days=1,
    )
    assert document.entries
    assert document.entries[0].issue_url == ("https://gitlab.example.com/acme/widgets/-/issues/15")
