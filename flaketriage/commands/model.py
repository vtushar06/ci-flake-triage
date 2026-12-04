"""Commands that talk to the optional model."""

import argparse
from typing import Any

from .. import analyze, evalcmd


def register(subparsers: Any) -> None:
    analyze_cmd = subparsers.add_parser(
        "analyze",
        help="ask the model about pre-extracted evidence",
    )
    analyze_cmd.add_argument("--limit", type=int)
    analyze_cmd.set_defaults(func=_analyze)

    eval_parser = subparsers.add_parser("eval", help="measure the model against hand labels")
    eval_parser.set_defaults(func=_eval)


def _analyze(args: argparse.Namespace) -> int:
    analyze.analyze(limit=args.limit)
    return 0


def _eval(args: argparse.Namespace) -> int:
    evalcmd.run()
    return 0
