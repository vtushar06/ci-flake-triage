"""Commands that answer a question about the corpus."""

import argparse
from typing import Any

from .. import check


def register(subparsers: Any) -> None:
    check_cmd = subparsers.add_parser("check", help="is this test name a known flake?")
    check_cmd.add_argument("query", nargs="+", help="test name, as pasted from a log")
    check_cmd.add_argument(
        "--limit",
        type=_limit,
        default=5,
        metavar="N",
        help="show at most N matches (default: 5)",
    )
    check_cmd.add_argument(
        "--json",
        action="store_true",
        help="print the matches as JSON instead of text",
    )
    check_cmd.set_defaults(func=_check)


def _check(args: argparse.Namespace) -> int:
    return check.check(" ".join(args.query), limit=args.limit, as_json=args.json)


def _limit(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value}") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number
