"""Commands that answer a question about the corpus."""

import argparse
from typing import Any

from .. import check


def register(subparsers: Any) -> None:
    check_cmd = subparsers.add_parser("check", help="is this test name a known flake?")
    check_cmd.add_argument("query", nargs="+", help="test name, as pasted from a log")
    check_cmd.set_defaults(func=_check)


def _check(args: argparse.Namespace) -> int:
    return check.check(" ".join(args.query))
