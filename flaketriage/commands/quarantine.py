"""Suggest an expiring quarantine list, or audit one.

The command writes a TOML file and can exit 1 for a stale row. It does
not edit a workflow or any other CI config.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, cast

from .. import match, store
from ..policy import (
    PolicyError,
    adjust_audit,
    evaluate,
    load_policy,
    overridden,
    quarantine_document,
    tracked_from_document,
)
from ..quarantine import (
    DEFAULT_LIMIT,
    DEFAULT_MIN_COUNT,
    DEFAULT_MIN_RATE,
    DEFAULT_QUIET_DAYS,
    DEFAULT_TTL_DAYS,
    KNOWN_BUCKETS,
    Document,
    QuarantineError,
    audit,
    build,
    format_report,
    parse_toml,
    render_toml,
    utc_today,
)
from ..stats.errors import StatsError
from ..types import Corpus


def register(subparsers: Any) -> None:
    command = subparsers.add_parser(
        "quarantine",
        help="suggest an expiring quarantine list, or audit one",
        description=(
            "Write a TOML list of signatures above a flake-rate threshold, "
            "or check a list for expired and gone-quiet rows. "
            "This command never edits a workflow."
        ),
    )
    _add_suggest_arguments(command)
    command.set_defaults(func=_suggest)
    nested = command.add_subparsers(dest="quarantine_action", required=False)
    check = nested.add_parser(
        "check",
        help="exit 1 when a row has expired or gone quiet",
    )
    check.add_argument("file", help="quarantine TOML to audit")
    check.add_argument(
        "--policy",
        metavar="FILE",
        help="also mark a row RELEASE or IGNORE when this policy says so",
    )
    _add_clock_arguments(check)
    check.add_argument(
        "--stats",
        action="store_true",
        help="print current Wilson intervals after the audit",
    )
    check.set_defaults(func=_check)


def _add_suggest_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "-o",
        "--output",
        default="quarantine.toml",
        help="output path, or - for stdout (default: quarantine.toml)",
    )
    command.add_argument(
        "--force",
        action="store_true",
        help="replace an existing output file",
    )
    command.add_argument("--since", type=_date_arg, help="first date of the rate window")
    command.add_argument("--until", type=_date_arg, help="last date of the rate window")
    command.add_argument(
        "--window",
        type=_positive_int,
        dest="window_days",
        help="rate the last N days through --until or --today, inclusive",
    )
    command.add_argument(
        "--policy",
        metavar="FILE",
        help="choose rows with this policy file instead of the fixed thresholds",
    )
    command.add_argument(
        "--min-count",
        type=_positive_int,
        default=None,
        help=f"minimum flakes in the window (default: {DEFAULT_MIN_COUNT})",
    )
    command.add_argument(
        "--min-rate",
        type=_rate_arg,
        default=None,
        help=f"minimum flake rate (default: {DEFAULT_MIN_RATE})",
    )
    command.add_argument(
        "--ttl",
        type=_positive_int,
        default=None,
        dest="ttl_days",
        help=f"days until a row expires (default: {DEFAULT_TTL_DAYS})",
    )
    command.add_argument(
        "--limit",
        type=_non_negative_int,
        default=None,
        help=f"maximum rows, 0 for no cap (default: {DEFAULT_LIMIT})",
    )
    command.add_argument(
        "--buckets",
        type=_buckets_arg,
        help="comma-separated buckets (default: test,unknown)",
    )
    command.add_argument(
        "--no-issues",
        action="store_true",
        help="do not query open issues",
    )
    command.add_argument(
        "--stats",
        action="store_true",
        help="add a Wilson interval, a flakiness score, and wasted minutes to each row",
    )
    command.add_argument(
        "--conservative",
        action="store_true",
        help="require the Wilson lower bound, not the point rate, to clear --min-rate",
    )
    command.add_argument(
        "--rank",
        choices=("rate", "score", "waste"),
        default="rate",
        help="order rows by the point rate, the score, or wasted minutes (default: rate)",
    )
    command.add_argument("--minutes", type=_non_negative_float, default=15.0)
    command.add_argument(
        "--no-retry",
        action="store_true",
        help="charge only the failed attempt when estimating wasted minutes",
    )
    _add_clock_arguments(command)


def _add_clock_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--today", type=_date_arg, help="UTC date to treat as today (YYYY-MM-DD)")
    command.add_argument(
        "--quiet-days",
        type=_positive_int,
        help=f"days of silence before a signature is quiet (default {DEFAULT_QUIET_DAYS})",
    )


def _suggest(args: argparse.Namespace) -> int:
    try:
        return _write_suggestion(args)
    except (QuarantineError, PolicyError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except StatsError as exc:
        print(exc, file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"corpus is not valid JSON: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


def _check(args: argparse.Namespace) -> int:
    try:
        return _audit_file(args)
    except (QuarantineError, PolicyError) as exc:
        print(f"{args.file}: {exc}", file=sys.stderr)
        return 1
    except StatsError as exc:
        print(f"{args.file}: {exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"corpus is not valid JSON: {exc}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print(f"{args.file}: not valid UTF-8", file=sys.stderr)
        return 1
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


def _write_suggestion(args: argparse.Namespace) -> int:
    state = _load()
    limit = DEFAULT_LIMIT if args.limit is None else args.limit
    adjust = bool(args.stats or args.conservative or args.rank != "rate")
    if args.policy:
        document = _policy_document(args, state)
        limit = document.limit
    else:
        issues = _issues(state, no_issues=bool(args.no_issues))
        document = build(
            state,
            today=_today(args),
            issues=issues,
            since=args.since,
            until=args.until,
            window_days=args.window_days,
            min_count=DEFAULT_MIN_COUNT if args.min_count is None else args.min_count,
            min_rate=DEFAULT_MIN_RATE if args.min_rate is None else args.min_rate,
            ttl_days=DEFAULT_TTL_DAYS if args.ttl_days is None else args.ttl_days,
            quiet_days=args.quiet_days if args.quiet_days is not None else DEFAULT_QUIET_DAYS,
            limit=0 if adjust else limit,
            buckets=args.buckets,
        )
    if adjust:
        from ..stats.hooks import annotate_quarantine
        from ..stats.waste import DurationModel

        document = annotate_quarantine(
            document,
            state,
            today=_today(args),
            conservative=bool(args.conservative),
            rank=args.rank,
            limit=limit,
            duration=DurationModel(minutes=args.minutes, count_retry=not args.no_retry),
        )
    text = render_toml(document)
    summary = _summary(document)
    if args.output == "-":
        sys.stdout.write(text)
        print(summary, file=sys.stderr)
        return 0
    path = Path(args.output)
    if path.exists() and path.is_dir():
        raise QuarantineError(f"{path} is a directory")
    if path.exists() and not args.force:
        raise QuarantineError(f"{path} already exists; pass --force to replace it")
    _write_atomic(path, text)
    print(f"{summary} to {path}")
    return 0


def _policy_document(args: argparse.Namespace, state: Corpus) -> Document:
    if args.since is not None or args.until is not None:
        raise QuarantineError(
            "do not combine --policy with --since or --until; the policy file sets the window"
        )
    policy = overridden(
        load_policy(Path(args.policy)),
        min_count=args.min_count,
        min_rate=args.min_rate,
        window_days=args.window_days,
        ttl_days=args.ttl_days,
        quiet_days=args.quiet_days,
        limit=args.limit,
        buckets=args.buckets,
    )
    document = quarantine_document(
        policy,
        state,
        today=_today(args),
        issues=_issues(state, no_issues=bool(args.no_issues)),
    )
    if args.quiet_days is None:
        return document
    return replace(document, quiet_days=args.quiet_days)


def _apply_policy(args: argparse.Namespace, document: Document, result: Any) -> Any:
    policy = load_policy(Path(args.policy))
    evaluation = evaluate(
        policy,
        _load(),
        today=_today(args),
        tracked=tracked_from_document(document),
    )
    return adjust_audit(result, evaluation)


def _audit_file(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise QuarantineError("no such file")
    document = parse_toml(path.read_text(encoding="utf-8"))
    result = audit(
        document,
        _load(),
        today=_today(args),
        quiet_days=args.quiet_days,
    )
    if args.policy:
        result = _apply_policy(args, document, result)
    sys.stdout.write(format_report(args.file, result))
    if args.stats:
        from ..stats.hooks import quarantine_check_notes

        sys.stdout.write(quarantine_check_notes(document, _load(), _today(args)))
    return 0 if result.ok else 1


def _load() -> Corpus:
    return store.load_state()


def _issues(state: Mapping[str, Any], *, no_issues: bool) -> list[dict[str, Any]]:
    if no_issues:
        return []
    repo = state.get("repo")
    if not isinstance(repo, str) or not repo:
        return []
    return match.fetch_issues(repo)


def _today(args: argparse.Namespace) -> date:
    chosen = cast(date | None, args.today)
    return utc_today() if chosen is None else chosen


def _summary(document: Document) -> str:
    count = len(document.entries)
    word = "entry" if count == 1 else "entries"
    return (
        f"wrote {count} {word} "
        f"({document.runs} runs from {document.window_start.isoformat()} "
        f"to {document.window_end.isoformat()})"
    )


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def _date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date: {value}") from None


def _positive_int(value: str) -> int:
    number = _integer(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def _non_negative_int(value: str) -> int:
    number = _integer(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def _integer(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value}") from None


def _non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def _rate_arg(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value}") from None
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return number


def _buckets_arg(value: str) -> frozenset[str]:
    names = [part.strip() for part in value.split(",") if part.strip()]
    if not names:
        raise argparse.ArgumentTypeError("name at least one bucket")
    unknown = [name for name in names if name not in KNOWN_BUCKETS]
    if unknown:
        known = ", ".join(sorted(KNOWN_BUCKETS))
        raise argparse.ArgumentTypeError(f"unknown bucket {unknown[0]!r}; known buckets: {known}")
    return frozenset(names)
