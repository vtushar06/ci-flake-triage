"""`trend` command: classify signatures across rolling UTC weeks.

The rules live in flaketriage.trend. This module only parses flags, reads
the corpus through store.load_state, and prints.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..trend import (
    DEFAULT_HISTORY,
    DEFAULT_THRESHOLDS,
    DEFAULT_WINDOW_DAYS,
    Thresholds,
    parse_today,
    render_json,
    render_text,
    rolling_windows,
    to_dict,
    trends,
)

_DESCRIPTION = """\
Classify each flake signature from rolling UTC windows.

  new         first seen in the latest window, at least --new-min times
  rising      latest window is at least --rise-min and --rise-ratio times the previous
  gone-quiet  nothing in the latest window, at least --quiet-min in the previous
  steady      still appearing, and not new or rising

Windows end on --today (UTC). The command reads the corpus and does not call GitHub.
"""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the same result as JSON",
    )
    parser.add_argument(
        "--today",
        metavar="YYYY-MM-DD",
        help="UTC day the latest window ends on (default: today)",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        metavar="DAYS",
        help="days in each window (default: %(default)s)",
    )
    parser.add_argument(
        "--history",
        type=int,
        default=DEFAULT_HISTORY,
        metavar="N",
        help="how many windows to count, oldest first (default: %(default)s)",
    )
    parser.add_argument(
        "--new-min",
        dest="new_min",
        type=int,
        default=DEFAULT_THRESHOLDS.new_min,
        metavar="N",
        help="minimum latest-window count for a first appearance (default: %(default)s)",
    )
    parser.add_argument(
        "--rise-ratio",
        dest="rise_ratio",
        type=float,
        default=DEFAULT_THRESHOLDS.rise_ratio,
        metavar="X",
        help="latest window must be at least this times the previous (default: %(default)s)",
    )
    parser.add_argument(
        "--rise-min",
        dest="rise_min",
        type=int,
        default=DEFAULT_THRESHOLDS.rise_min,
        metavar="N",
        help="minimum latest-window count for rising (default: %(default)s)",
    )
    parser.add_argument(
        "--quiet-min",
        dest="quiet_min",
        type=int,
        default=DEFAULT_THRESHOLDS.quiet_min,
        metavar="N",
        help="minimum previous-window count for gone-quiet (default: %(default)s)",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="add Wilson intervals and a Fisher test of recent versus prior",
    )


def register(subparsers: Any) -> None:
    """Add the `trend` subcommand. One line from the top-level parser."""
    parser = subparsers.add_parser(
        "trend",
        help="flag new, rising, and gone-quiet signatures",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_arguments(parser)
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    try:
        today = parse_today(args.today)
        thresholds = Thresholds(
            new_min=args.new_min,
            rise_ratio=args.rise_ratio,
            rise_min=args.rise_min,
            quiet_min=args.quiet_min,
        )
        # Reject a bad window before touching the corpus.
        rolling_windows(today, args.window, args.history)
    except (TypeError, ValueError) as exc:
        print(f"trend: {exc}", file=sys.stderr)
        return 2
    try:
        report = trends(
            _load_state(),
            today,
            window_days=args.window,
            history=args.history,
            thresholds=thresholds,
        )
    except (TypeError, ValueError) as exc:
        print(f"trend: {exc}", file=sys.stderr)
        return 2
    try:
        if args.stats:
            text = _with_stats(report, args.json)
        else:
            text = render_json(report) if args.json else render_text(report)
    except (TypeError, ValueError) as exc:
        print(f"trend: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 0


def _with_stats(report: Any, as_json: bool) -> str:
    """Append rate tests. The trend classes themselves are unchanged."""
    import json

    from ..stats.hooks import trend_rows, trend_section

    recent = report.recent_window
    prior = report.prior_window
    names = [row.signature for row in report.signatures]
    state = _load_state()
    if as_json:
        body = to_dict(report)
        body["statistics"] = trend_rows(
            state,
            today=report.as_of,
            signatures=names,
            recent_start=recent.start,
            recent_end=recent.end,
            prior_start=prior.start,
            prior_end=prior.end,
        )
        return json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    section = trend_section(
        state,
        today=report.as_of,
        signatures=names,
        recent_start=recent.start,
        recent_end=recent.end,
        prior_start=prior.start,
        prior_end=prior.end,
    )
    return render_text(report).rstrip("\n") + "\n\n" + section


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="flaketriage trend",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_arguments(parser)
    args = parser.parse_args(argv)
    return run(args)


def _load_state() -> Any:
    # Imported lazily so importing this module does not open the corpus or
    # pull in the GitHub client. Tests replace flaketriage.store.
    from ..store import load_state

    return load_state()
