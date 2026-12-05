"""Write the self-contained HTML dashboard from the local corpus."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from .. import paths
from ..dashboard import build_model, render_html
from ..store import load_state


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "dashboard",
        help="write a self-contained HTML report of the corpus",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="HTML file to write (default: reports/dashboard.html)",
    )
    parser.set_defaults(func=_dashboard)


def _dashboard(args: argparse.Namespace) -> int:
    dest = Path(args.output) if args.output else paths.reports_dir() / "dashboard.html"
    if dest.exists() and dest.is_dir():
        print(f"dashboard: {dest} is a directory", file=sys.stderr)
        return 1
    try:
        page = render_html(build_model(load_state()))
    except (TypeError, ValueError) as exc:
        print(f"dashboard: {exc}", file=sys.stderr)
        return 1
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(page, encoding="utf-8")
    except OSError as exc:
        print(f"dashboard: {paths.write_error_message(exc, dest)}", file=sys.stderr)
        return 1
    print(f"wrote {dest}")
    return 0
