"""Commands that add to the corpus: scan, extract, corroborate."""

import argparse
from typing import Any

from .. import corroborate, extract, ingest


def register(subparsers: Any) -> None:
    scan = subparsers.add_parser(
        "scan",
        help="walk completed runs and record failed-then-passed jobs",
    )
    scan.add_argument("repo", help="owner/name, or a GitLab group/project")
    scan.add_argument("workflow", help="workflow file, for example ci.yml or .gitlab-ci.yml")
    scan.add_argument("--limit", type=int, help="stop after this many new runs")
    scan.add_argument("--created", help="window YYYY-MM-DD..YYYY-MM-DD")
    scan.set_defaults(func=_scan)

    extract_cmd = subparsers.add_parser(
        "extract",
        help="fetch failing logs and take the failure line",
    )
    extract_cmd.add_argument(
        "--retry-no-log",
        action="store_true",
        help="drop the no-log marker so those flakes are fetched again",
    )
    extract_cmd.set_defaults(func=_extract)

    corr = subparsers.add_parser(
        "corroborate",
        help="find known signatures in runs nobody re-ran",
    )
    corr.add_argument("--limit", type=int)
    corr.add_argument("--created", help="window YYYY-MM-DD..YYYY-MM-DD")
    corr.add_argument(
        "--min-runs",
        type=int,
        default=1,
        help="only signatures confirmed in at least this many runs can seed",
    )
    corr.set_defaults(func=_corroborate)


def _scan(args: argparse.Namespace) -> int:
    ingest.scan(args.repo, args.workflow, limit=args.limit, created=args.created)
    return 0


def _extract(args: argparse.Namespace) -> int:
    if args.retry_no_log:
        extract.retry_no_log()
    extract.extract_all()
    return 0


def _corroborate(args: argparse.Namespace) -> int:
    corroborate.corroborate(limit=args.limit, created=args.created, min_runs=args.min_runs)
    return 0
