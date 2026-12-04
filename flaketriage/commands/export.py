"""flaketriage export: known flake signatures as JUnit, CSV, SARIF, or JSON.

The corpus path is the one store.load_state already uses, so --data-dir
and FLAKETRIAGE_HOME apply here the same way they do for every other command.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ..export import FORMATS, ExportError, parse_since, render, write_output
from ..store import load_state


def register(subparsers: Any) -> None:
    """Add the ``export`` subcommand. One call from the CLI registrar."""
    parser = subparsers.add_parser(
        "export",
        help="write known flakes as JUnit, CSV, SARIF, or JSON",
        description=(
            "Group confirmed flakes by signature and write JUnit, CSV, "
            "SARIF 2.1.0, or JSON. Flakes with no signature are counted "
            "and omitted. See docs/export.md."
        ),
    )
    parser.add_argument(
        "--format",
        required=True,
        choices=FORMATS,
        help="output format",
    )
    parser.add_argument(
        "--since",
        metavar="DATE",
        help="include flakes on or after this UTC day (YYYY-MM-DD)",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="write to FILE instead of stdout (- is stdout)",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    """Load the corpus, render the requested format, and write it."""
    try:
        since = parse_since(getattr(args, "since", None))
        fmt = getattr(args, "format", None)
        if not isinstance(fmt, str):
            raise ExportError("missing --format", exit_code=2)
        text = render(load_state(), fmt, since=since)
        write_output(text, getattr(args, "output", None))
    except ExportError as exc:
        print(f"export: {exc}", file=sys.stderr)
        return exc.exit_code
    except json.JSONDecodeError as exc:
        print(f"export: corpus is not valid JSON ({exc})", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"export: {exc}", file=sys.stderr)
        return 1
    return 0
