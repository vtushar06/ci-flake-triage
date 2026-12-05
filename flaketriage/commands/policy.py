"""Show which quarantine rule fired, and fail when the list would change.

``explain`` always exits 0 when the file and the corpus can be read.
``check`` exits 1 when a quarantine or a release fired, which is the
signal a CI job uses. Both print the same report. Neither edits a
workflow or the quarantine file.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, cast

from .. import store
from ..policy import (
    PolicyError,
    evaluate,
    format_json,
    format_text,
    load_policy,
    tracked_from_document,
)
from ..quarantine import QuarantineError, parse_toml


def register(subparsers: Any) -> None:
    command = subparsers.add_parser(
        "policy",
        help="evaluate quarantine rules from a TOML file",
        description=(
            "Load a policy file and print which rule fired for each job. "
            "check exits 1 when a quarantine or a release fired. "
            "explain exits 0 for the same report. Neither command edits a workflow."
        ),
    )
    nested = command.add_subparsers(dest="policy_action", required=True)
    _add(nested, "check", _check, "exit 1 when a rule would quarantine or release")
    _add(nested, "explain", _explain, "show which rule fired for each job")


def _add(nested: Any, name: str, func: Any, help_text: str) -> None:
    command = nested.add_parser(name, help=help_text)
    command.add_argument(
        "file",
        nargs="?",
        help="policy TOML (default: policy.toml in the workspace)",
    )
    command.add_argument("--today", type=_date_arg, help="UTC date to treat as today (YYYY-MM-DD)")
    command.add_argument(
        "--quarantine",
        metavar="FILE",
        help="quarantine list; release rules apply to signatures in this file",
    )
    command.add_argument("--json", action="store_true", help="print the report as JSON")
    command.set_defaults(func=func)


def _check(args: argparse.Namespace) -> int:
    return _run(args, fail_on_action=True)


def _explain(args: argparse.Namespace) -> int:
    return _run(args, fail_on_action=False)


def _run(args: argparse.Namespace, *, fail_on_action: bool) -> int:
    try:
        policy = load_policy(_policy_path(args.file))
        tracked = _tracked(args.quarantine)
        evaluation = evaluate(
            policy,
            store.load_state(),
            today=_today(args),
            tracked=tracked,
        )
    except (PolicyError, QuarantineError, OSError, UnicodeDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"corpus is not valid JSON: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(format_json(evaluation) if args.json else format_text(evaluation))
    if fail_on_action and evaluation.actionable():
        return 1
    return 0


def _policy_path(value: str | None) -> Path:
    if value:
        return Path(value)
    direct = Path("policy.toml")
    if direct.is_file():
        return direct
    from ..paths import data_dir

    found = data_dir() / "policy.toml"
    if found.is_file():
        return found
    raise PolicyError(f"pass a policy file; looked for {direct.resolve()} and {found}")


def _tracked(value: str | None) -> tuple[Any, ...] | None:
    if not value:
        return None
    path = Path(value)
    if not path.is_file():
        raise QuarantineError(f"{path}: no such file")
    document = parse_toml(path.read_text(encoding="utf-8"))
    return tracked_from_document(document)


def _today(args: argparse.Namespace) -> date:
    from ..quarantine import utc_today

    chosen = cast(date | None, args.today)
    return utc_today() if chosen is None else chosen


def _date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date: {value}") from None
