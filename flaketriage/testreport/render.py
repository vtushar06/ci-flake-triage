"""Render a test-flake report as Markdown and as JSON.

Both come from the same ``TestReport``. The Markdown is what a person
reads; the JSON is the same facts for anything that should not scrape
it. Neither renderer reads the clock: the window is the ``since`` and
``until`` that were passed in, or "all ingested runs" when they were not.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ..paths import reports_dir
from .flakes import AttemptView, FlakyTest, Pattern, TestReport
from .ledger import write_atomic
from .model import Observation

_MESSAGE_WIDTH = 500


def default_paths() -> tuple[Path, Path]:
    """``reports/flaky-tests.md`` and ``reports/flaky-tests.json``."""
    directory = reports_dir()
    return directory / "flaky-tests.md", directory / "flaky-tests.json"


def render_markdown(report: TestReport) -> str:
    """The human report. Ends with a newline."""
    lines: list[str] = ["# flaky tests", ""]
    lines.append(_window_line(report))
    lines.append(
        f"{_plural(report.runs, 'run')}, "
        f"{_plural(report.observations, 'observation')}, "
        f"{_plural(report.tests, 'test')}"
    )
    lines.append(
        f"{_plural(len(report.confirmed), 'test')} failed and later passed on the same commit"
    )
    lines.append(
        f"{_plural(len(report.intra_only), 'test')} failed and passed inside a single attempt"
    )
    lines.append(f"{_plural(len(report.regressed), 'test')} passed and later failed")
    if report.unpaired:
        lines.append(
            f"{_plural(report.unpaired, 'observation')} could not be tied to an attempt "
            "and were not paired"
        )
    if report.sha_mismatch:
        lines.append(
            f"{_plural(report.sha_mismatch, 'observation')} were dropped because the "
            "commit differed inside one run"
        )
    if report.undated:
        lines.append(f"{_plural(report.undated, 'observation')} had no YYYY-MM-DD date")
    if report.ignored_lines:
        lines.append(f"{_plural(report.ignored_lines, 'ledger line')} could not be read")
    lines.append("")
    _section(lines, "failed then passed", report.confirmed)
    _section(lines, "failed then passed inside one attempt", report.intra_only)
    _section(lines, "passed then failed", report.regressed)
    return "\n".join(lines).rstrip() + "\n"


def render_json(report: TestReport) -> str:
    """The machine report. Ends with a newline."""
    return json.dumps(_report_json(report), indent=2, ensure_ascii=False) + "\n"


def write_report(report: TestReport, markdown_path: Path, json_path: Path) -> None:
    """Write both files atomically. The directory is created if needed."""
    write_atomic(markdown_path, render_markdown(report))
    write_atomic(json_path, render_json(report))


def render_history(observations: Sequence[Observation], *, as_json: bool) -> str:
    """One test's stored executions, oldest first."""
    if as_json:
        payload = [item.to_json() for item in observations]
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if not observations:
        return "0 observations\n"
    lines = [f"{_plural(len(observations), 'observation')}", ""]
    for item in observations:
        lines.append(_history_line(item))
        if item.message:
            lines.append("  " + _plain(item.message, _MESSAGE_WIDTH))
    return "\n".join(lines).rstrip() + "\n"


def _window_line(report: TestReport) -> str:
    if report.since is None and report.until is None:
        return "window: all ingested runs"
    start = report.since or "beginning"
    end = report.until or "latest"
    return f"window: {start} .. {end}"


def _section(lines: list[str], title: str, tests: tuple[FlakyTest, ...]) -> None:
    lines.append(f"## {title}")
    lines.append("")
    if not tests:
        lines.append("none")
        lines.append("")
        return
    for test in tests:
        lines.extend(_test_block(test))
    lines.append("")


def _test_block(test: FlakyTest) -> list[str]:
    lines = [f"### {_plain(test.test_key, 400)}", ""]
    where = test.framework or test.variant or "test"
    if test.jobs:
        where += ", " + ", ".join(test.jobs)
    elif test.patterns:
        scopes = sorted({pattern.scope for pattern in test.patterns})
        where += ", " + ", ".join(scopes)
    lines.append(where)
    span = f"{_plural(test.flake_runs, 'run')}"
    if test.first_seen or test.last_seen:
        span += f", first {test.first_seen or '?'}, last {test.last_seen or '?'}"
    lines.append(span)
    if test.labels:
        lines.append("labels: " + ", ".join(test.labels))
    lines.append("")
    for pattern in test.patterns:
        lines.append(f"- {_pattern_heading(pattern)}")
        for view in pattern.attempts:
            lines.append(f"  - {_attempt_line(view)}")
    if test.messages:
        lines.append("")
        lines.append("messages:")
        lines.append("")
        for message in test.messages:
            lines.append(
                f"- {message.count} times, last on {message.last_seen or '?'} "
                f"in run {message.last_run_id} attempt {message.last_attempt}"
            )
            if message.example:
                lines.append("  " + _plain(message.example, _MESSAGE_WIDTH))
    lines.append("")
    return lines


def _pattern_heading(pattern: Pattern) -> str:
    sha = ""
    if pattern.head_sha:
        sha = " " + pattern.head_sha[:12]
    job = f" {pattern.job}" if pattern.job else ""
    scope = "" if pattern.job else f" {pattern.scope}"
    link = _run_link(pattern)
    head = f"run {pattern.run_id}{sha} {pattern.date}{job}{scope}"
    if link:
        return f"{head} ({link})"
    return head


def _attempt_line(view: AttemptView) -> str:
    duration = f" {view.duration_s}s" if view.duration_s is not None else ""
    intra = " intra" if view.intra else ""
    text = f"attempt {view.attempt} {view.status}{duration}{intra}"
    if view.message and (view.status in {"failed", "error"} or view.intra):
        text += ": " + _plain(view.message, 240)
    return text


def _history_line(item: Observation) -> str:
    duration = f" {item.duration_s}s" if item.duration_s is not None else ""
    job = f" {item.job}" if item.job else ""
    return (
        f"{item.date}  run {item.run_id}  attempt {item.attempt}  "
        f"{item.status}{duration}{job}  {item.test_key}"
    )


def _run_link(pattern: Pattern) -> str:
    if not pattern.repo or not pattern.run_id:
        return ""
    base = f"https://github.com/{pattern.repo}/actions/runs/{pattern.run_id}"
    job_id = next(
        (
            view.job_id
            for view in pattern.attempts
            if view.job_id and view.status in {"failed", "error"}
        ),
        "",
    )
    if not job_id:
        job_id = next((view.job_id for view in reversed(pattern.attempts) if view.job_id), "")
    if job_id:
        return f"{base}/job/{job_id}"
    return base


def _report_json(report: TestReport) -> dict[str, object]:
    return {
        "schema": report.schema,
        "since": report.since,
        "until": report.until,
        "runs": report.runs,
        "observations": report.observations,
        "tests": report.tests,
        "unpaired": report.unpaired,
        "sha_mismatch": report.sha_mismatch,
        "undated": report.undated,
        "ignored_lines": report.ignored_lines,
        "confirmed": [_test_json(item) for item in report.confirmed],
        "intra_only": [_test_json(item) for item in report.intra_only],
        "regressed": [_test_json(item) for item in report.regressed],
    }


def _test_json(test: FlakyTest) -> dict[str, object]:
    return {
        "test_key": test.test_key,
        "framework": test.framework,
        "variant": test.variant,
        "suite": test.suite,
        "name": test.name,
        "parameters": test.parameters,
        "file": test.file,
        "labels": list(test.labels),
        "jobs": list(test.jobs),
        "flake_runs": test.flake_runs,
        "series": test.series,
        "first_seen": test.first_seen,
        "last_seen": test.last_seen,
        "kind": test.kind,
        "patterns": [_pattern_json(pattern) for pattern in test.patterns],
        "messages": [
            {
                "fingerprint": message.fingerprint,
                "count": message.count,
                "example": message.example,
                "message_type": message.message_type,
                "last_seen": message.last_seen,
                "last_run_id": message.last_run_id,
                "last_attempt": message.last_attempt,
            }
            for message in test.messages
        ],
    }


def _pattern_json(pattern: Pattern) -> dict[str, object]:
    return {
        "run_id": pattern.run_id,
        "repo": pattern.repo,
        "head_sha": pattern.head_sha,
        "scope": pattern.scope,
        "job": pattern.job,
        "date": pattern.date,
        "url": _run_link(pattern),
        "attempts": [
            {
                "attempt": view.attempt,
                "status": view.status,
                "intra": view.intra,
                "message": view.message,
                "message_type": view.message_type,
                "fingerprint": view.fingerprint,
                "job": view.job,
                "job_id": view.job_id,
                "artifact_name": view.artifact_name,
                "duration_s": view.duration_s,
            }
            for view in pattern.attempts
        ],
    }


def _plain(text: str, width: int) -> str:
    cleaned = []
    for char in text.replace("\r", " ").replace("\n", " "):
        cleaned.append(char if char.isprintable() else " ")
    flat = "".join(cleaned).replace("`", "'")
    if len(flat) <= width:
        return flat
    return flat[: width - 1] + "…"


def _plural(count: int, word: str) -> str:
    if count == 1:
        return f"1 {word}"
    return f"{count} {word}s"
