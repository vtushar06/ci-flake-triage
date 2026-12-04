"""Commands that talk to the optional model."""

import argparse
from typing import Any

from .. import analyze, evalcmd
from ..model import ModelUnavailable


def register(subparsers: Any) -> None:
    analyze_cmd = subparsers.add_parser(
        "analyze",
        help="ask the model about pre-extracted evidence",
    )
    analyze_cmd.add_argument("--limit", type=int)
    analyze_cmd.add_argument(
        "--evidence",
        choices=("auto", "context", "diff"),
        default="auto",
        help=(
            "auto uses the attempt diff when both logs exist, otherwise the "
            "context block; context never calls GitHub; diff skips a flake "
            "whose logs are gone (default: auto)"
        ),
    )
    analyze_cmd.set_defaults(func=_analyze)

    eval_parser = subparsers.add_parser("eval", help="measure the model against hand labels")
    eval_parser.add_argument("--json", action="store_true", help="print the score as JSON")
    eval_parser.add_argument(
        "--evidence",
        choices=("auto", "context", "diff"),
        default="context",
        help=(
            "which evidence to score; context is the default so eval keeps "
            "working after the job logs expire"
        ),
    )
    eval_parser.set_defaults(func=_eval)


def _fail(exc: ModelUnavailable) -> int:
    print(exc)
    return 1


def _analyze(args: argparse.Namespace) -> int:
    try:
        analyze.analyze(limit=args.limit, evidence=args.evidence)
    except ModelUnavailable as exc:
        return _fail(exc)
    return 0


def _eval(args: argparse.Namespace) -> int:
    try:
        evalcmd.run(as_json=args.json, evidence=args.evidence)
    except ModelUnavailable as exc:
        return _fail(exc)
    return 0
