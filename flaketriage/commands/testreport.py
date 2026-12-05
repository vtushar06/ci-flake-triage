"""``flaketriage tests``: ingest reports and list test-level flakes.

``ingest`` reads JUnit XML, ``go test -json``, and pytest JSON from a
local path or from the artifacts of a rerun. ``report`` lists tests
that failed and later passed on the same commit. ``history`` lists one
test's stored executions. ``parse`` prints the normalised results and
does not touch the ledger.

Dates are flags or the run's ``created_at``. None of these commands
read the clock.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .. import paths
from ..testreport.errors import ReportError
from ..testreport.flakes import build_report, select_history
from ..testreport.ingest import LocalRequest, ingest_corpus, ingest_path
from ..testreport.ledger import Ledger, write_atomic
from ..testreport.limits import Limits
from ..testreport.model import parse_day
from ..testreport.parse import parse_path
from ..testreport.render import (
    default_paths,
    render_history,
    render_json,
    render_markdown,
    write_report,
)


def register(subparsers: Any) -> None:
    """Add the ``tests`` command and its subcommands."""
    parser = subparsers.add_parser(
        "tests",
        help="ingest test reports and list flakes at test level",
        description=(
            "Read JUnit XML, go test -json, and pytest JSON reports, "
            "then list tests that failed and later passed on the same commit. "
            "See docs/test-reports.md."
        ),
    )
    commands = parser.add_subparsers(dest="tests_command", required=True)

    ingest = commands.add_parser(
        "ingest",
        help="read test reports from a path or from rerun artifacts",
    )
    ingest.add_argument("--path", help="file, zip, or directory of reports; no GitHub calls")
    ingest.add_argument("--repo", help="owner/name, when ingesting a run that is not in the corpus")
    ingest.add_argument("--run", help="workflow run id")
    ingest.add_argument("--attempt", type=int, help="attempt number for --path (1-based)")
    ingest.add_argument("--date", help="UTC day YYYY-MM-DD for --path")
    ingest.add_argument("--sha", default="", help="commit recorded with --path")
    ingest.add_argument("--job", default="", help="job name recorded with --path")
    ingest.add_argument("--job-id", default="", help="job id recorded with --path")
    ingest.add_argument("--artifact-name", default="", help="artifact name recorded with --path")
    ingest.add_argument("--artifact-id", default="", help="artifact id recorded with --path")
    ingest.add_argument(
        "--member",
        action="append",
        default=[],
        help="zip member basename to parse (repeatable); default is every report member",
    )
    ingest.add_argument(
        "--format",
        default="auto",
        choices=("auto", "junit", "gotest", "pytest-json", "pytest-log"),
        help="parser to use for --path (default: sniff)",
    )
    ingest.add_argument(
        "--artifact-regex",
        help="only download artifacts whose name matches this regular expression",
    )
    ingest.add_argument(
        "--all-artifacts",
        action="store_true",
        help="download every artifact under the size cap, not only test-report names",
    )
    ingest.add_argument(
        "--max-bytes",
        type=int,
        default=Limits().max_bytes,
        help="maximum bytes to read from one file or artifact",
    )
    ingest.add_argument(
        "--grace-seconds",
        type=int,
        default=600,
        help="how long after a job finishes its artifact upload still counts",
    )
    ingest.add_argument(
        "--force",
        action="store_true",
        help="parse again even when this source is already in the ledger",
    )
    ingest.set_defaults(func=_ingest)

    report = commands.add_parser(
        "report",
        help="write reports/flaky-tests.md and flaky-tests.json",
    )
    report.add_argument("--since", help="include runs on or after this UTC day")
    report.add_argument("--until", help="include runs on or before this UTC day")
    report.add_argument(
        "-o",
        "--output",
        help="markdown path (JSON is written beside it); default reports/flaky-tests.md",
    )
    report.add_argument(
        "--stdout",
        choices=("md", "json"),
        help="write one format to stdout instead of the reports directory",
    )
    report.set_defaults(func=_report)

    history = commands.add_parser("history", help="list stored results for one test")
    history.add_argument("--key", help="exact test key")
    history.add_argument("--contains", help="case-sensitive substring of the key, name, or message")
    history.add_argument("--suite", help="suite or file, or a prefix of one")
    history.add_argument("--since", help="include runs on or after this UTC day")
    history.add_argument("--until", help="include runs on or before this UTC day")
    history.add_argument("--json", action="store_true", help="print the observations as JSON")
    history.set_defaults(func=_history)

    parse = commands.add_parser("parse", help="print normalised results for one file or zip")
    parse.add_argument("path", help="report file or zip")
    parse.add_argument(
        "--format",
        default="auto",
        choices=("auto", "junit", "gotest", "pytest-json", "pytest-log"),
    )
    parse.add_argument("--member", action="append", default=[], help="zip member basename")
    parse.add_argument("-o", "--output", help="write JSON to this file instead of stdout")
    parse.set_defaults(func=_parse)


def _ingest(args: argparse.Namespace) -> int:
    try:
        limits = _limits(args.max_bytes)
        grace = _grace(args.grace_seconds)
        if args.path:
            if args.attempt is None or not args.date or not args.run:
                raise ReportError(
                    "--path requires --run, --attempt, and --date",
                    exit_code=2,
                )
            summary = ingest_path(
                LocalRequest(
                    path=Path(args.path),
                    run_id=str(args.run),
                    attempt=args.attempt,
                    date=str(args.date),
                    repo=args.repo or "",
                    head_sha=args.sha or "",
                    job=args.job or "",
                    job_id=args.job_id or "",
                    artifact_name=args.artifact_name or "",
                    artifact_id=args.artifact_id or "",
                    members=tuple(args.member or []),
                    fmt=args.format,
                ),
                limits=limits,
                force=bool(args.force),
            )
        else:
            summary = ingest_corpus(
                run_id=args.run,
                repo=args.repo,
                limits=limits,
                force=bool(args.force),
                artifact_regex=args.artifact_regex,
                all_artifacts=bool(args.all_artifacts),
                grace=grace,
            )
    except ReportError as exc:
        print(f"tests ingest: {exc}", file=sys.stderr)
        return exc.exit_code
    except ValueError as exc:
        print(f"tests ingest: {exc}", file=sys.stderr)
        return 2
    print(summary.text())
    for error in summary.errors:
        print(f"tests ingest: {error}", file=sys.stderr)
    return summary.exit_code


def _report(args: argparse.Namespace) -> int:
    try:
        since = _day(args.since, "--since")
        until = _day(args.until, "--until")
        observations, problems = Ledger().load()
        report = build_report(observations, since=since, until=until, ignored_lines=len(problems))
        if args.stdout == "json":
            sys.stdout.write(render_json(report))
        elif args.stdout == "md":
            sys.stdout.write(render_markdown(report))
        else:
            markdown, payload = _output_paths(args.output)
            write_report(report, markdown, payload)
            print(f"wrote {markdown}")
            print(f"wrote {payload}")
    except ReportError as exc:
        print(f"tests report: {exc}", file=sys.stderr)
        return exc.exit_code
    except ValueError as exc:
        print(f"tests report: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        written = _output_paths(args.output) if args.output else default_paths()
        print(f"tests report: {paths.write_error_message(exc, *written)}", file=sys.stderr)
        return 1
    return 0


def _history(args: argparse.Namespace) -> int:
    if not args.key and not args.contains and not args.suite:
        print("tests history: pass --key, --contains, or --suite", file=sys.stderr)
        return 2
    try:
        since = _day(args.since, "--since")
        until = _day(args.until, "--until")
        observations, _problems = Ledger().load()
        selected = select_history(
            observations,
            test_key=args.key,
            contains=args.contains,
            suite=args.suite,
            since=since,
            until=until,
        )
    except ReportError as exc:
        print(f"tests history: {exc}", file=sys.stderr)
        return exc.exit_code
    except ValueError as exc:
        print(f"tests history: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(render_history(selected, as_json=bool(args.json)))
    return 0


def _parse(args: argparse.Namespace) -> int:
    try:
        parsed = parse_path(
            Path(args.path),
            fmt=args.format,
            members=tuple(args.member or []),
        )
        text = json.dumps(
            {"reports": [item.to_json() for item in parsed]},
            indent=2,
            ensure_ascii=False,
        )
        text += "\n"
        if args.output:
            write_atomic(Path(args.output), text)
        else:
            sys.stdout.write(text)
    except ReportError as exc:
        print(f"tests parse: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"tests parse: {paths.write_error_message(exc, Path(args.output))}", file=sys.stderr)
        return 1
    return 0


def _limits(max_bytes: int) -> Limits:
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ReportError("--max-bytes must be a positive integer", exit_code=2)
    prolog = min(max_bytes, 1024 * 1024)
    return Limits(max_bytes=max_bytes, max_member_bytes=max_bytes, max_prolog_bytes=prolog)


def _grace(seconds: int) -> timedelta:
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ReportError("--grace-seconds must be >= 0", exit_code=2)
    return timedelta(seconds=seconds)


def _day(value: str | None, flag: str) -> date | None:
    if value is None:
        return None
    parsed = parse_day(value)
    if parsed is None:
        raise ReportError(f"{flag} must be YYYY-MM-DD", exit_code=2)
    return parsed


def _output_paths(output: str | None) -> tuple[Path, Path]:
    if not output:
        return default_paths()
    markdown = Path(output)
    if markdown.suffix == ".json":
        return markdown.with_suffix(".md"), markdown
    if markdown.suffix == ".md":
        return markdown, markdown.with_suffix(".json")
    return markdown, Path(str(markdown) + ".json")
