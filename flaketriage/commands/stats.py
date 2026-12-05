"""`stats` command: rates, intervals, scores, change points, wasted minutes.

The calculations live in flaketriage.stats. This module parses flags, reads
the corpus, and prints. The only clock read is the default for ``--today``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..stats.analysis import KINDS, METHODS, RANK_KEYS, analyze, compare_group, detect_changes
from ..stats.changepoint import BinsegConfig, BocpdConfig, CusumConfig
from ..stats.errors import StatsError
from ..stats.prior import Prior
from ..stats.render import (
    changes_payload,
    comparison_payload,
    payload,
    render_changes,
    render_comparison,
    render_csv,
    render_text,
)
from ..stats.waste import DurationModel

_DESCRIPTION = """\
Estimate flake rates per signature and per job.

The rate is confirmed flakes per workflow run, with a Wilson interval and a
beta-binomial credible interval. The score is a lower posterior bound that
down-weights small samples and old days. Rows are ranked by estimated
wasted CI minutes. `stats changes` looks for the day a rate shifted.
`stats compare` tests whether a split (a fix, a revert) actually moved it.

Dates are UTC calendar days. Pass --today in tests and in anything else
that must not depend on the wall clock.
"""


def register(subparsers: Any) -> None:
    """Add the `stats` subcommand."""
    parser = subparsers.add_parser(
        "stats",
        help="estimate flake rates, intervals, and wasted CI minutes",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_summary_arguments(parser)
    parser.set_defaults(func=_summary)
    nested = parser.add_subparsers(dest="stats_action", required=False)

    changes = nested.add_parser(
        "changes",
        help="find when a signature or job changed rate",
        description="CUSUM, Bayesian online change points, and binary segmentation.",
    )
    changes.add_argument("name", nargs="?", help="signature or job; omit to scan every group")
    _add_window_arguments(changes)
    _add_kind_argument(changes)
    changes.add_argument(
        "--method",
        default=",".join(METHODS),
        help="comma-separated subset of cusum,bocpd,binseg (default: all three)",
    )
    changes.add_argument("--min-events", type=_non_negative_int, default=1)
    _add_format_arguments(changes, default_top=0)
    changes.set_defaults(func=_changes)

    compare = nested.add_parser(
        "compare",
        help="test whether a split reduced or increased a rate",
        description="Fisher's exact test and a two-proportion z test around --split.",
    )
    compare.add_argument("name", help="signature or job name")
    compare.add_argument(
        "--split", type=_date_arg, required=True, help="first day of the after window"
    )
    _add_window_arguments(compare)
    _add_kind_argument(compare)
    compare.add_argument("--alpha", type=_unit_arg, default=0.05)
    compare.add_argument("--confidence", type=_unit_arg, default=0.95)
    _add_format_arguments(compare, default_top=0)
    compare.set_defaults(func=_compare)


def _add_summary_arguments(parser: argparse.ArgumentParser) -> None:
    _add_window_arguments(parser)
    parser.add_argument("--half-life", type=_positive_float, default=14.0, dest="half_life")
    parser.add_argument("--prior-mean", type=_unit_arg, default=0.01, dest="prior_mean")
    parser.add_argument(
        "--prior-strength", type=_positive_float, default=10.0, dest="prior_strength"
    )
    parser.add_argument("--confidence", type=_unit_arg, default=0.95)
    parser.add_argument(
        "--quantile", type=_unit_arg, default=0.05, help="posterior quantile used as the score"
    )
    parser.add_argument("--minutes", type=_non_negative_float, default=15.0)
    parser.add_argument(
        "--no-retry",
        action="store_true",
        help="charge only the failed attempt, not the passing retry",
    )
    parser.add_argument(
        "--job-minutes",
        action="append",
        default=[],
        metavar="JOB=MINUTES",
        help="override --minutes for one job name; repeatable",
    )
    parser.add_argument("--min-events", type=_non_negative_int, default=1)
    parser.add_argument("--by", choices=RANK_KEYS, default="waste")
    parser.add_argument(
        "--with-changes",
        action="store_true",
        help="run change-point detection on the rows this command prints",
    )
    _add_format_arguments(parser, default_top=None)


def _add_window_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--today", type=_date_arg, help="UTC day to treat as today (YYYY-MM-DD)")
    parser.add_argument("--since", type=_date_arg, help="first day of the window")
    parser.add_argument("--until", type=_date_arg, help="last day of the window (default: --today)")


def _add_kind_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--kind", choices=KINDS, default="signature")


def _add_format_arguments(parser: argparse.ArgumentParser, *, default_top: int | None) -> None:
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--csv", action="store_true", help="print CSV (summary only)")
    parser.add_argument(
        "--top",
        type=_non_negative_int,
        default=default_top,
        help="rows to print, 0 for all (text default 20, JSON and CSV default all)",
    )
    parser.add_argument("-o", "--output", default="-", help="output path, or - for stdout")


def _summary(args: argparse.Namespace) -> int:
    try:
        _reject_both_formats(args)
        today = _today(args)
        found = analyze(
            _load_state(),
            today=today,
            since=args.since,
            until=args.until,
            half_life_days=args.half_life,
            prior=Prior(args.prior_mean, args.prior_strength),
            confidence=args.confidence,
            score_quantile=args.quantile,
            duration=_duration(args),
            min_events=args.min_events,
        )
        top = _summary_top(args)
        if args.json:
            body = payload(found, top=top, by=args.by)
            if args.with_changes:
                body["changes"] = _change_payloads(found, args, today, top)
            text = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
        elif args.csv:
            if args.with_changes:
                raise StatsError("--with-changes is text or JSON; CSV is the rate table")
            text = render_csv(found, top=top, by=args.by)
        else:
            text = render_text(found, top=top, by=args.by)
            if args.with_changes:
                text = text.rstrip("\n") + "\n\n" + _change_text(found, args, today, top)
        _emit(text, args.output)
        return 0
    except (StatsError, TypeError, ValueError) as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 1


def _changes(args: argparse.Namespace) -> int:
    try:
        _reject_both_formats(args)
        if args.csv:
            raise StatsError("changes does not write CSV; use --json or text")
        today = _today(args)
        methods = _method_list(args.method)
        state = _load_state()
        reports = _change_reports(state, args, today, methods)
        if args.json:
            text = json.dumps(
                {"version": 1, "groups": [changes_payload(report) for report in reports]},
                indent=2,
                ensure_ascii=False,
            )
            text += "\n"
        else:
            if not reports:
                text = "no change point\n"
            else:
                text = "\n".join(render_changes(report).rstrip("\n") for report in reports) + "\n"
        _emit(text, args.output)
        return 0
    except (StatsError, TypeError, ValueError) as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 1


def _compare(args: argparse.Namespace) -> int:
    try:
        _reject_both_formats(args)
        if args.csv:
            raise StatsError("compare does not write CSV; use --json or text")
        today = _today(args)
        result = compare_group(
            _load_state(),
            args.name,
            split=args.split,
            today=today,
            kind=args.kind,
            since=args.since,
            until=args.until,
            alpha=args.alpha,
            confidence=args.confidence,
        )
        text = (
            json.dumps(comparison_payload(result), indent=2, ensure_ascii=False) + "\n"
            if args.json
            else render_comparison(result)
        )
        _emit(text, args.output)
        return 0
    except (StatsError, TypeError, ValueError) as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"stats: {exc}", file=sys.stderr)
        return 1


def _change_reports(
    state: Any,
    args: argparse.Namespace,
    today: date,
    methods: tuple[str, ...],
) -> list[Any]:
    if args.name:
        return [
            detect_changes(
                state,
                args.name,
                today=today,
                kind=args.kind,
                since=args.since,
                until=args.until,
                methods=methods,
                cusum_config=CusumConfig(),
                bocpd_config=BocpdConfig(),
                binseg_config=BinsegConfig(),
            )
        ]
    found = analyze(
        state,
        today=today,
        since=args.since,
        until=args.until,
        min_events=max(1, args.min_events),
    )
    pool = found.signatures if args.kind == "signature" else found.jobs
    reports = []
    for row in pool:
        report = detect_changes(
            state,
            row.name,
            today=today,
            kind=args.kind,
            since=args.since,
            until=args.until,
            methods=methods,
        )
        if report.events:
            reports.append(report)
    return reports


def _change_text(found: Any, args: argparse.Namespace, today: date, top: int) -> str:
    blocks = []
    for row in _shown(found, args.by, top):
        report = detect_changes(
            _load_state(),
            row.name,
            today=today,
            kind=row.kind,
            since=args.since,
            until=args.until,
        )
        blocks.append(render_changes(report).rstrip("\n"))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _change_payloads(
    found: Any, args: argparse.Namespace, today: date, top: int
) -> list[dict[str, object]]:
    state = _load_state()
    bodies = []
    for row in _shown(found, args.by, top):
        report = detect_changes(
            state,
            row.name,
            today=today,
            kind=row.kind,
            since=args.since,
            until=args.until,
        )
        bodies.append(changes_payload(report))
    return bodies


def _shown(found: Any, by: str, top: int) -> list[Any]:
    from ..stats.analysis import rank_estimates

    rows = list(rank_estimates(found.signatures, by)) + list(rank_estimates(found.jobs, by))
    if top == 0:
        return rows
    return rows[:top]


def _summary_top(args: argparse.Namespace) -> int:
    if args.top is not None:
        return int(args.top)
    if args.json or args.csv:
        return 0
    return 20


def _duration(args: argparse.Namespace) -> DurationModel:
    return DurationModel(
        minutes=args.minutes,
        per_job=tuple(_job_minutes(item) for item in args.job_minutes),
        count_retry=not args.no_retry,
    )


def _job_minutes(value: str) -> tuple[str, float]:
    if "=" not in value:
        raise StatsError(f"job minutes must be name=minutes, got {value!r}")
    name, raw = value.split("=", 1)
    name = name.strip()
    if not name:
        raise StatsError(f"job minutes must be name=minutes, got {value!r}")
    try:
        minutes = float(raw)
    except ValueError as exc:
        raise StatsError(f"job minutes must be name=minutes, got {value!r}") from exc
    if minutes < 0 or not math.isfinite(minutes):
        raise StatsError(f"minutes for {name} must be >= 0")
    return name, minutes


def _method_list(value: str) -> tuple[str, ...]:
    names = tuple(part.strip() for part in value.split(",") if part.strip())
    if not names:
        raise StatsError("name at least one change-point method")
    return names


def _reject_both_formats(args: argparse.Namespace) -> None:
    if args.json and args.csv:
        raise StatsError("pass --json or --csv, not both")


def utc_today() -> date:
    """The CLI default. Library code does not call this."""
    return datetime.now(UTC).date()


def _today(args: argparse.Namespace) -> date:
    chosen = args.today
    if chosen is None:
        return utc_today()
    if not isinstance(chosen, date):
        raise StatsError("today must be YYYY-MM-DD")
    return chosen


def _emit(text: str, output: str) -> None:
    if output == "-":
        sys.stdout.write(text)
        return
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _load_state() -> Any:
    from ..store import load_state

    return load_state()


def _date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date: {value}") from None


def _unit_arg(value: str) -> float:
    number = _float_arg(value)
    if not 0.0 < number < 1.0:
        raise argparse.ArgumentTypeError("must be between 0 and 1, exclusive")
    return number


def _positive_float(value: str) -> float:
    number = _float_arg(value)
    if number <= 0.0:
        raise argparse.ArgumentTypeError("must be > 0")
    return number


def _non_negative_float(value: str) -> float:
    number = _float_arg(value)
    if number < 0.0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def _float_arg(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value}") from None


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number
