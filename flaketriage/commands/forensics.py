"""Commands that fetch one job's evidence: the journal and the attempt diff."""

import argparse
from typing import Any

from .. import artifacts, attemptdiff


def register(subparsers: Any) -> None:
    journal = subparsers.add_parser(
        "journal",
        help="fetch the earliest journal artifact; an expired one is not saved",
    )
    journal.add_argument("job_id")
    journal.set_defaults(func=_journal)

    diff = subparsers.add_parser("diff", help="lines only in the failing attempt")
    diff.add_argument("job_id")
    diff.set_defaults(func=_diff)


def _journal(args: argparse.Namespace) -> int:
    if artifacts.fetch(args.job_id) is None:
        return 1
    return 0


def _diff(args: argparse.Namespace) -> int:
    if attemptdiff.render(args.job_id) is None:
        return 1
    return 0
