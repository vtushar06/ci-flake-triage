"""Text, JSON, CSV, and the short markdown section the report command appends.

JSON keeps full precision and uses ``null`` for a non-finite number (an
infinite odds ratio, or a sample size that does not exist because the two
rates were equal). CSV quotes fields the way the stdlib writer does, so a
signature with a comma stays one column. Text is the thing a person reads
in a terminal: rates to four decimals, one signature per block, truncation
announced rather than silent.
"""

from __future__ import annotations

import csv
import io
import json
import math
from collections.abc import Sequence

from .analysis import RANK_KEYS, Analysis, ChangeReport, Comparison, RateEstimate, rank_estimates
from .changepoint import ChangeEvent
from .hypothesis import ProportionComparison
from .intervals import wilson_interval
from .series import Ignored

VERSION = 1


def render_text(analysis: Analysis, *, top: int = 20, by: str = "waste") -> str:
    """Plain-text ranking. ``top`` 0 means every row. Ends with one newline."""
    if by not in RANK_KEYS:
        raise ValueError(f"unknown rank {by!r}")
    lines = [_header(analysis, by)]
    lines.extend(_ignored_lines(analysis.ignored))
    lines.append(
        f"signature waste {analysis.signature_waste:.1f} min  "
        f"job waste {analysis.job_waste:.1f} min"
    )
    lines.append("")
    lines.extend(_kind_block("signatures", _ordered(analysis.signatures, by), top))
    lines.append("")
    lines.extend(_kind_block("jobs", _ordered(analysis.jobs, by), top))
    return "\n".join(lines).rstrip() + "\n"


def render_json(analysis: Analysis, *, top: int = 0, by: str = "waste") -> str:
    """JSON object, trailing newline. ``top`` 0 keeps every row."""
    return json.dumps(payload(analysis, top=top, by=by), indent=2, ensure_ascii=False) + "\n"


def render_csv(analysis: Analysis, *, top: int = 0, by: str = "waste") -> str:
    """One row per group. Signatures first, then jobs, each ranked by ``by``."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    for row in _limited(_ordered(analysis.signatures, by), top):
        writer.writerow(_csv_row(row))
    for row in _limited(_ordered(analysis.jobs, by), top):
        writer.writerow(_csv_row(row))
    return buffer.getvalue()


def render_markdown(analysis: Analysis, *, top: int = 8) -> str:
    """Short section for ``known-flakes.md``. Not a second copy of the text report."""
    rows = _limited(list(analysis.signatures), top)
    lines = [
        "## flake rates",
        "",
        (
            f"Wilson and beta {analysis.confidence:.0%} intervals on confirmed flakes "
            f"per workflow run, as of {analysis.today.isoformat()}. "
            f"{analysis.trials} runs"
            + (
                f" from {analysis.first_run.isoformat()} to {analysis.last_run.isoformat()}."
                if analysis.first_run is not None and analysis.last_run is not None
                else "."
            )
        ),
        (
            "The score is the "
            f"{analysis.score_quantile:.0%} quantile of a beta posterior with a "
            f"{analysis.half_life_days:g}-day half-life, so a small sample and an "
            "old burst both score lower than the point rate. Waste assumes "
            f"{analysis.duration.minutes:g} minutes per failed job"
            + (" plus the retry." if analysis.duration.count_retry else ".")
        ),
        "",
    ]
    if not rows:
        lines.append("No signatures in this window.")
        lines.append("")
        return "\n".join(lines)
    percent = f"{analysis.confidence:.0%}"
    lines.append(f"| waste min | score | rate | wilson {percent} | n | k | signature |")
    lines.append("|---|---|---|---|---|---|---|")
    for row in rows:
        interval = _interval(row.wilson_low, row.wilson_high)
        lines.append(
            f"| {row.wasted_minutes:.0f} | {row.score:.4f} | {_rate(row.point)} | "
            f"{interval} | {row.trials} | {row.events} | `{_cell(row.name)}` |"
        )
    hidden = len(analysis.signatures) - len(rows)
    lines.append("")
    if hidden > 0:
        lines.append(f"{hidden} more signatures. `flaketriage stats` prints the full table.")
        lines.append("")
    return "\n".join(lines)


def render_changes(report: ChangeReport) -> str:
    """Text for one group's change points."""
    if not report.days:
        return f"changes for {report.kind} {report.name}\nno days\n"
    lines = [
        f"changes for {report.kind} {report.name}",
        (
            f"points {len(report.days)}  "
            f"runs {sum(day.trials for day in report.days)}  "
            f"from {report.days[0].day.isoformat()} to {report.days[-1].day.isoformat()}"
        ),
    ]
    if report.daily_median is not None:
        spread = "-" if report.daily_spread is None else f"{report.daily_spread:.4f}"
        lines.append(f"daily median rate {_rate(report.daily_median)}  spread {spread}")
    if report.regime_start is not None:
        lines.append(
            "current regime started "
            f"{report.days[report.regime_start].day.isoformat()} (bayesian online)"
        )
    for note in report.notes:
        lines.append(f"note  {note}")
    if not report.events:
        lines.append("no change point")
        return "\n".join(lines) + "\n"
    lines.append("")
    for event in report.events:
        lines.append(_event_line(report, event))
    return "\n".join(lines) + "\n"


def render_comparison(comparison: Comparison) -> str:
    """Text for a before/after test. The call is the sentence a reader needs."""
    test = comparison.test
    before_low, before_high = _wilson_side(test, 1)
    after_low, after_high = _wilson_side(test, 2)
    lines = [
        f"compare {comparison.kind} {comparison.name}",
        f"split {comparison.split.isoformat()} is the first day of after",
        (
            f"before  {comparison.before_events}/{comparison.before_trials} = "
            f"{_rate(test.estimate_1)}  wilson {_interval(before_low, before_high)}"
        ),
        (
            f"after   {comparison.after_events}/{comparison.after_trials} = "
            f"{_rate(test.estimate_2)}  wilson {_interval(after_low, after_high)}"
        ),
        (
            f"difference (after - before) = {test.difference:+.4f}  "
            f"Newcombe {comparison.test.confidence:.0%} "
            f"[{test.newcombe_low:.4f}, {test.newcombe_high:.4f}]"
        ),
        (
            f"Fisher exact ({test.fisher.method})  "
            f"less p={_p(test.fisher.pvalue_less)}  "
            f"greater p={_p(test.fisher.pvalue_greater)}  "
            f"two-sided p={_p(test.fisher.pvalue_two_sided)}  "
            f"odds {_odds(test.fisher.odds_ratio)}"
        ),
        (
            f"two-proportion z = {test.z:+.3f}  "
            f"less p={_p(test.z_pvalue_less)}  "
            f"two-sided p={_p(test.z_pvalue_two_sided)}"
        ),
        _call_sentence(comparison),
    ]
    if comparison.disagreement:
        lines.append(
            "Fisher and the Newcombe interval disagree on whether the difference "
            "clears zero. The call above follows Fisher, which does not need a "
            "large sample."
        )
    return "\n".join(lines) + "\n"


def payload(analysis: Analysis, *, top: int = 0, by: str = "waste") -> dict[str, object]:
    """JSON-ready mapping. Key order is part of the contract."""
    return {
        "version": VERSION,
        "as_of": analysis.today.isoformat(),
        "window": {
            "start": None if analysis.first_run is None else analysis.first_run.isoformat(),
            "end": analysis.until.isoformat(),
        },
        "runs": analysis.trials,
        "half_life_days": analysis.half_life_days,
        "confidence": analysis.confidence,
        "score_quantile": analysis.score_quantile,
        "rank": by,
        "prior": {
            "mean": analysis.prior.mean,
            "strength": analysis.prior.strength,
            "alpha": analysis.prior.alpha,
            "beta": analysis.prior.beta,
        },
        "duration": {
            "minutes": analysis.duration.minutes,
            "count_retry": analysis.duration.count_retry,
            "per_job": {name: value for name, value in analysis.duration.per_job},
        },
        "ignored": {
            "bad_record": analysis.ignored.bad_record,
            "bad_run": analysis.ignored.bad_run,
            "blank_signature": analysis.ignored.blank_signature,
            "blank_job": analysis.ignored.blank_job,
            "unlinked": analysis.ignored.unlinked,
        },
        "wasted_minutes": {
            "signature": analysis.signature_waste,
            "job": analysis.job_waste,
        },
        "signatures": [_row_dict(row) for row in _limited(_ordered(analysis.signatures, by), top)],
        "jobs": [_row_dict(row) for row in _limited(_ordered(analysis.jobs, by), top)],
    }


def comparison_payload(comparison: Comparison) -> dict[str, object]:
    """JSON for one before/after test."""
    test = comparison.test
    size: float | None
    size = (
        None
        if not math.isfinite(comparison.sample_size.per_group)
        else comparison.sample_size.per_group
    )
    return {
        "version": VERSION,
        "name": comparison.name,
        "kind": comparison.kind,
        "split": comparison.split.isoformat(),
        "alpha": comparison.alpha,
        "call": comparison.call,
        "disagreement": comparison.disagreement,
        "before": {"events": comparison.before_events, "trials": comparison.before_trials},
        "after": {"events": comparison.after_events, "trials": comparison.after_trials},
        "estimates": {
            "before": test.estimate_1,
            "after": test.estimate_2,
            "difference": test.difference,
        },
        "newcombe": {"low": test.newcombe_low, "high": test.newcombe_high},
        "fisher": {
            "method": test.fisher.method,
            "odds_ratio": _json_number(test.fisher.odds_ratio),
            "pvalue_less": test.fisher.pvalue_less,
            "pvalue_greater": test.fisher.pvalue_greater,
            "pvalue_two_sided": test.fisher.pvalue_two_sided,
        },
        "z": {
            "statistic": test.z,
            "pvalue_less": test.z_pvalue_less,
            "pvalue_greater": test.z_pvalue_greater,
            "pvalue_two_sided": test.z_pvalue_two_sided,
        },
        "sample_size_per_group": size,
        "sample_size_warning": comparison.sample_size.approximation_warning,
    }


def changes_payload(report: ChangeReport) -> dict[str, object]:
    """JSON for one change-point report, including the daily series."""
    regime = None
    if report.regime_start is not None:
        regime = report.days[report.regime_start].day.isoformat()
    return {
        "version": VERSION,
        "name": report.name,
        "kind": report.kind,
        "regime_start": regime,
        "daily_median": report.daily_median,
        "daily_spread": report.daily_spread,
        "notes": list(report.notes),
        "days": [
            {"date": day.day.isoformat(), "trials": day.trials, "events": day.events}
            for day in report.days
        ],
        "events": [_event_dict(report, event) for event in report.events],
    }


_CSV_COLUMNS = (
    "kind",
    "name",
    "bucket",
    "trials",
    "events",
    "occurrences",
    "point",
    "wilson_low",
    "wilson_high",
    "posterior_mean",
    "credible_low",
    "credible_high",
    "hpd_low",
    "hpd_high",
    "score",
    "n_eff",
    "k_eff",
    "wasted_minutes",
    "waste_share",
    "first_seen",
    "last_seen",
    "jobs",
)


def _header(analysis: Analysis, by: str) -> str:
    window = "no dated runs"
    if analysis.first_run is not None and analysis.last_run is not None:
        window = (
            f"{analysis.first_run.isoformat()}..{analysis.last_run.isoformat()} "
            f"({analysis.trials} runs)"
        )
    retry = "retry counted" if analysis.duration.count_retry else "retry not counted"
    return "\n".join(
        [
            f"flake statistics as of {analysis.today.isoformat()}",
            f"window {window}",
            (
                f"prior Beta({analysis.prior.alpha:.2f}, {analysis.prior.beta:.2f})  "
                f"half-life {analysis.half_life_days:g}d  "
                f"score = weighted posterior {analysis.score_quantile:.0%} quantile"
            ),
            (
                f"intervals {analysis.confidence:.0%} Wilson and equal-tailed beta, unweighted  "
                f"ranked by {by}"
            ),
            f"waste {analysis.duration.minutes:g} min per failed job, {retry}",
        ]
    )


def _ignored_lines(ignored: Ignored) -> list[str]:
    parts = []
    for name, value in (
        ("bad-record", ignored.bad_record),
        ("bad-run", ignored.bad_run),
        ("blank-signature", ignored.blank_signature),
        ("blank-job", ignored.blank_job),
        ("unlinked", ignored.unlinked),
    ):
        if value:
            parts.append(f"{name} {value}")
    if not parts:
        return []
    return ["ignored  " + ", ".join(parts)]


def _kind_block(title: str, rows: list[RateEstimate], top: int) -> list[str]:
    shown = _limited(rows, top)
    lines = [f"{title} {len(rows)}"]
    if not shown:
        lines.append("  none")
        return lines
    for index, row in enumerate(shown, start=1):
        lines.append(
            f"  {index:>3}  waste {row.wasted_minutes:8.1f}  "
            f"share {row.waste_share:6.1%}  score {row.score:.4f}  "
            f"rate {_rate(row.point)}  wilson {_interval(row.wilson_low, row.wilson_high)}  "
            f"beta {_interval(row.credible_low, row.credible_high)}"
        )
        lines.append(
            f"       n {row.trials}  k {row.events}  occ {row.occurrences}  "
            f"eff {row.k_eff:.2f}/{row.n_eff:.2f}  "
            f"last {row.last_seen.isoformat() if row.last_seen else '-'}"
            + (f"  bucket {row.bucket}" if row.bucket else "")
        )
        lines.append(f"       {row.name}")
    hidden = len(rows) - len(shown)
    if hidden > 0:
        lines.append(f"  {hidden} more; --top 0 prints all")
    return lines


def _event_line(report: ChangeReport, event: ChangeEvent) -> str:
    day = report.days[event.index].day.isoformat()
    onset = report.days[event.onset_index].day.isoformat()
    when = day if onset == day else f"{onset} (alarm {day})"
    return (
        f"  {event.method:<10} {event.direction:<9} {when}  "
        f"{event.before_rate:.4f} -> {event.after_rate:.4f}  "
        f"{event.detail}"
    )


def _call_sentence(comparison: Comparison) -> str:
    base = f"call: {comparison.call} at {comparison.alpha:g}"
    size = comparison.sample_size
    if not math.isfinite(size.per_group):
        return base + ". The two rates are equal, so no sample separates them."
    warning = ""
    if size.approximation_warning:
        warning = " The normal approximation is rough at rates this close to 0 or 1."
    return (
        f"{base}. About {math.ceil(size.per_group)} runs on each side would be "
        f"needed to detect {size.rate_1:.4f} versus {size.rate_2:.4f} at "
        f"{size.power:.0%} power (normal approximation)." + warning
    )


def _wilson_side(test: ProportionComparison, which: int) -> tuple[float, float]:
    """Wilson bounds from the counts on the comparison.

    The comparison stores the test, not a second copy of the intervals.
    Recomputing uses the same function as the estimate, at the confidence
    level the test was built with.
    """
    if which == 1:
        successes, trials = test.successes_1, test.trials_1
    else:
        successes, trials = test.successes_2, test.trials_2
    interval = wilson_interval(successes, trials, confidence=test.confidence)
    return interval.low, interval.high


def _ordered(rows: tuple[RateEstimate, ...] | list[RateEstimate], by: str) -> list[RateEstimate]:
    return list(rank_estimates(tuple(rows), by))


def _limited(rows: Sequence[RateEstimate], top: int) -> list[RateEstimate]:
    if top < 0:
        raise ValueError("top must be >= 0")
    if top == 0:
        return list(rows)
    return list(rows[:top])


def _row_dict(row: RateEstimate) -> dict[str, object]:
    return {
        "kind": row.kind,
        "name": row.name,
        "bucket": row.bucket,
        "bucket_why": row.bucket_why,
        "trials": row.trials,
        "events": row.events,
        "occurrences": row.occurrences,
        "point": row.point,
        "wilson": {"low": row.wilson_low, "high": row.wilson_high, "center": row.wilson_center},
        "posterior_mean": row.posterior_mean,
        "credible": {"low": row.credible_low, "high": row.credible_high},
        "hpd": {"low": row.hpd_low, "high": row.hpd_high, "kind": row.hpd_kind},
        "score": row.score,
        "n_eff": row.n_eff,
        "k_eff": row.k_eff,
        "recent_share": row.recent_share,
        "wasted_minutes": row.wasted_minutes,
        "waste_share": row.waste_share,
        "first_seen": None if row.first_seen is None else row.first_seen.isoformat(),
        "last_seen": None if row.last_seen is None else row.last_seen.isoformat(),
        "jobs": list(row.jobs),
        "daily_median": row.daily_median,
        "daily_spread": row.daily_spread,
    }


def _event_dict(report: ChangeReport, event: ChangeEvent) -> dict[str, object]:
    return {
        "method": event.method,
        "direction": event.direction,
        "date": report.days[event.index].day.isoformat(),
        "onset": report.days[event.onset_index].day.isoformat(),
        "before_rate": event.before_rate,
        "after_rate": event.after_rate,
        "statistic": event.statistic,
        "detail": event.detail,
    }


def _csv_row(row: RateEstimate) -> list[object]:
    return [
        row.kind,
        row.name,
        row.bucket,
        row.trials,
        row.events,
        row.occurrences,
        _blank(row.point),
        _blank(row.wilson_low),
        _blank(row.wilson_high),
        row.posterior_mean,
        row.credible_low,
        row.credible_high,
        row.hpd_low,
        row.hpd_high,
        row.score,
        row.n_eff,
        row.k_eff,
        row.wasted_minutes,
        row.waste_share,
        "" if row.first_seen is None else row.first_seen.isoformat(),
        "" if row.last_seen is None else row.last_seen.isoformat(),
        "|".join(row.jobs),
    ]


def _rate(value: float | None) -> str:
    if value is None:
        return "-"
    if value == 0.0:
        return "0"
    if value >= 0.0001:
        return f"{value:.4f}"
    return f"{value:.2e}"


def _interval(low: float | None, high: float | None) -> str:
    if low is None or high is None:
        return "-"
    return f"[{_rate(low)}, {_rate(high)}]"


def _p(value: float) -> str:
    if value >= 0.0001:
        return f"{value:.4f}"
    return f"{value:.2e}"


def _odds(value: float | None) -> str:
    if value is None:
        return "undefined"
    if not math.isfinite(value):
        return "infinite"
    return f"{value:.3g}"


def _json_number(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return value


def _blank(value: float | None) -> float | str:
    if value is None:
        return ""
    return value


def _cell(value: str) -> str:
    return value.replace("`", "'").replace("|", "\\|")
