"""Command line.

``-h`` exits 0. A usage error exits 2. A failed provider request prints the
message and exits 1, never a traceback.

``--provider`` and the GitLab flags are global. They may be written before
the command or after it.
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
    notify,
    policy,
    quarantine,
    reports,
    serve,
    stats,
    trend,
)
from .commands import model as model_cmd
from .commands import store as store_cmd
from .commands import testreport as testreport_cmd
from .providers.select import configure
from .storage.errors import StoreError

_GLOBAL_FLAGS = ("--provider", "--gitlab-url", "--gitlab-source", "--gitlab-ref")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flaketriage",
        description="Find confirmed flakes in GitHub Actions or GitLab CI and report them.",
    )
    parser.add_argument(
        "--data-dir",
        metavar="DIR",
        help="workspace root (default: $FLAKETRIAGE_HOME, or the current directory)",
    )
    parser.add_argument(
        "--provider",
        choices=("github", "gitlab"),
        help="CI provider (default: flaketriage.toml, otherwise github)",
    )
    parser.add_argument(
        "--gitlab-url",
        metavar="URL",
        help="GitLab instance (default: $GITLAB_URL, otherwise https://gitlab.com)",
    )
    parser.add_argument(
        "--gitlab-source",
        metavar="SOURCE",
        help="limit GitLab pipelines to this source, for example push or schedule",
    )
    parser.add_argument(
        "--gitlab-ref",
        metavar="REF",
        help="limit GitLab pipelines to this branch or tag",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    acquire.register(subparsers)
    lookup.register(subparsers)
    reports.register(subparsers)
    export.register(subparsers)
    quarantine.register(subparsers)
    policy.register(subparsers)
    notify.register(subparsers)
    model_cmd.register(subparsers)
    forensics.register(subparsers)
    trend.register(subparsers)
    stats.register(subparsers)
    dashboard.register(subparsers)
    store_cmd.register(subparsers)
    serve.register(subparsers)
    testreport_cmd.register(subparsers)
    return parser


def _code(exc: SystemExit) -> int:
    if exc.code is None or exc.code == 0:
        return 0
    if isinstance(exc.code, int):
        return exc.code
    return 1


def hoist_globals(argv: list[str]) -> list[str]:
    """Move provider flags in front of the subcommand.

    ``flaketriage scan group/proj .gitlab-ci.yml --provider gitlab`` and the
    same flags before ``scan`` parse as one command. A ``--`` stops the move.
    """
    front: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            rest.extend(argv[index:])
            break
        name, separator, _value = token.partition("=")
        if name in _GLOBAL_FLAGS:
            if separator:
                front.append(token)
                index += 1
                continue
            front.append(token)
            if index + 1 < len(argv):
                front.append(argv[index + 1])
                index += 2
            else:
                index += 1
            continue
        rest.append(token)
        index += 1
    return front + rest


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = sys.argv[1:] if argv is None else list(argv)
    try:
        args = parser.parse_args(hoist_globals(raw))
    except SystemExit as exc:
        return _code(exc)
    if args.data_dir:
        paths.set_data_dir(args.data_dir)
    configure(
        provider=args.provider,
        gitlab_url=args.gitlab_url,
        gitlab_source=args.gitlab_source,
        gitlab_ref=args.gitlab_ref,
    )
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
