"""Commands that write the reports a person reads."""

import argparse
from datetime import date
from typing import Any

from .. import propose, report


def register(subparsers: Any) -> None:
    report_cmd = subparsers.add_parser(
        "report",
        help="write reports/known-flakes.md and known-flakes.json",
    )
    report_cmd.add_argument(
        "--no-issues",
        action="store_true",
        help="do not query open issues",
    )
    report_cmd.add_argument(
        "--stats",
        action="store_true",
        help="append Wilson intervals, scores, and wasted minutes",
    )
    report_cmd.add_argument(
        "--today",
        type=_date_arg,
        help="UTC date to treat as today (YYYY-MM-DD)",
    )
    report_cmd.set_defaults(func=_report)

    weekly = subparsers.add_parser(
        "weekly",
        help="write reports/weekly.md for the last 7 UTC days",
    )
    weekly.set_defaults(func=_weekly)

    propose_cmd = subparsers.add_parser(
        "propose",
        help="draft issue comments, skip designed failures, never post",
    )
    propose_cmd.set_defaults(func=_propose)


def _report(args: argparse.Namespace) -> int:
    # Without --stats the clock stays inside full_report, which is what the
    # existing tests patch. With --stats both writers share one date.
    if args.stats:
        today = args.today if args.today is not None else report._today()
        report.full_report(with_issues=not args.no_issues, today=today, with_stats=True)
    elif args.today is not None:
        report.full_report(with_issues=not args.no_issues, today=args.today)
    else:
        report.full_report(with_issues=not args.no_issues)
    return 0


def _date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date: {value}") from None


def _weekly(args: argparse.Namespace) -> int:
    report.weekly()
    return 0


def _propose(args: argparse.Namespace) -> int:
    propose.proposals()
    return 0
