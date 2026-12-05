"""Command line.

``-h`` exits 0. A usage error exits 2. A failed GitHub request prints the
message and exits 1, never a traceback.
"""

import argparse
import sys
from collections.abc import Callable
from typing import cast

from . import __version__, gh, paths
from .commands import (
    acquire,
    dashboard,
    export,
    forensics,
    lookup,
    quarantine,
    reports,
    serve,
    trend,
)
from .commands import model as model_cmd
from .commands import store as store_cmd
from .storage.errors import StoreError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flaketriage",
        description="Find confirmed flakes in a GitHub Actions workflow and report them.",
    )
    parser.add_argument(
        "--data-dir",
        metavar="DIR",
        help="workspace root (default: $FLAKETRIAGE_HOME, or the current directory)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    acquire.register(subparsers)
    lookup.register(subparsers)
    reports.register(subparsers)
    export.register(subparsers)
    quarantine.register(subparsers)
    model_cmd.register(subparsers)
    forensics.register(subparsers)
    trend.register(subparsers)
    dashboard.register(subparsers)
    store_cmd.register(subparsers)
    serve.register(subparsers)
    return parser


def _code(exc: SystemExit) -> int:
    if exc.code is None or exc.code == 0:
        return 0
    if isinstance(exc.code, int):
        return exc.code
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return _code(exc)
    if args.data_dir:
        paths.set_data_dir(args.data_dir)
    command = cast(Callable[[argparse.Namespace], int], args.func)
    try:
        return command(args)
    except gh.ApiError as exc:
        print(exc)
        return 1
    except StoreError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
