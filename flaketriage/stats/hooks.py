"""Small adapters for report, trend, and quarantine.

Those commands already have a contract: default bytes stay put, and a flag
adds a section. This module builds that section. It does not decide which
signatures are new or which rows are quiet. It only answers the rate
question those commands were not answering: is the count big enough, and
is it recent, to treat the rate as real.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime

from ..quarantine import Document, Entry
from .analysis import RateEstimate, analyze
from .errors import StatsError
from .hypothesis import compare_proportions
from .intervals import wilson_interval
from .render import payload, render_markdown
from .series import Calendar, GroupSeries, clean_label, prepare
from .validate import require_unit_interval
from .waste import DurationModel


def report_bundle(
    state: Mapping[str, object],
    today: date,
    *,
    top: int = 8,
) -> tuple[str, dict[str, object]]:
    """Markdown appendix and the JSON object stored under ``statistics``."""
    found = analyze(state, today=_day(today))
    return render_markdown(found, top=top), payload(found, top=0, by="waste")


def trend_section(
    state: Mapping[str, object],
    *,
    today: date,
    signatures: Sequence[str],
    recent_start: date,
    recent_end: date,
    prior_start: date,
    prior_end: date,
    alpha: float = 0.05,
) -> str:
    """One block per signature trend already decided to show."""
    rows = trend_rows(
        state,
        today=today,
        signatures=signatures,
        recent_start=recent_start,
        recent_end=recent_end,
        prior_start=prior_start,
        prior_end=prior_end,
        alpha=alpha,
    )
    lines = [
        "statistics  Wilson 95% on runs, Fisher exact for recent versus prior",
        "a rise in the count is not the same thing as a rise in the rate",
    ]
    if not rows:
        lines.append("no signatures to test")
        return "\n".join(lines) + "\n"
    for row in rows:
        lines.append(f"  {row['signature']}")
        lines.append(f"    recent {row['recent_text']}")
        lines.append(f"    prior  {row['prior_text']}")
        lines.append(f"    {row['test_text']}")
    return "\n".join(lines) + "\n"


def trend_rows(
    state: Mapping[str, object],
    *,
    today: date,
    signatures: Sequence[str],
    recent_start: date,
    recent_end: date,
    prior_start: date,
    prior_end: date,
    alpha: float = 0.05,
) -> list[dict[str, object]]:
    """Structured form of :func:`trend_section`. Empty windows stay in the list."""
    anchor = _day(today)
    level = require_unit_interval("alpha", alpha, inclusive=False)
    start = min(prior_start, recent_start)
    end = max(prior_end, recent_end)
    anchor = max(anchor, end)
    calendar = prepare(state, today=anchor, since=start, until=end)
    recent_trials = _trials(calendar, recent_start, recent_end)
    prior_trials = _trials(calendar, prior_start, prior_end)
    rows: list[dict[str, object]] = []
    for name in signatures:
        group = _match_group(calendar.signatures, name)
        recent_events = _events(group, recent_start, recent_end)
        prior_events = _events(group, prior_start, prior_end)
        rows.append(
            _trend_row(
                name if group is None else group.name,
                recent_events,
                recent_trials,
                prior_events,
                prior_trials,
                level,
            )
        )
    return rows


def annotate_quarantine(
    document: Document,
    state: Mapping[str, object],
    *,
    today: date,
    conservative: bool,
    rank: str,
    limit: int,
    duration: DurationModel | None = None,
) -> Document:
    """Filter, reorder, and attach intervals to a quarantine document.

    ``rank="rate"`` keeps the order ``build`` already chose. ``waste`` and
    ``score`` reorder. ``conservative`` drops a row whose Wilson lower bound
    is below ``min_rate``, which is a stronger gate than the point rate the
    file's ``rate`` field still records. ``limit`` 0 keeps every survivor.
    The attached fields are how a later reader sees which gate was applied.
    """
    if rank not in {"rate", "waste", "score"}:
        raise StatsError(f"unknown quarantine rank {rank!r}")
    anchor = _day(today)
    anchor = max(anchor, document.window_end)
    found = analyze(
        state,
        today=anchor,
        since=document.window_start,
        until=document.window_end,
        duration=duration,
        min_events=1,
    )
    by_name = {row.name: row for row in found.signatures}
    kept: list[Entry] = []
    for entry in document.entries:
        estimate = by_name.get(clean_label(entry.signature))
        if conservative and not _clears(estimate, document.min_rate):
            continue
        kept.append(_fill_entry(entry, estimate, document.min_rate, conservative))
    if rank == "waste":
        kept.sort(key=lambda entry: (-(entry.wasted_minutes or 0.0), entry.signature))
    elif rank == "score":
        kept.sort(key=lambda entry: (-(entry.score or 0.0), entry.signature))
    if limit > 0:
        kept = kept[:limit]
    return replace(document, entries=tuple(kept))


def quarantine_check_notes(
    document: Document,
    state: Mapping[str, object],
    today: date,
) -> str:
    """Current intervals for the rows, from the corpus, not from the file."""
    anchor = _day(today)
    found = analyze(state, today=anchor, min_events=1)
    by_name = {row.name: row for row in found.signatures}
    lines = [
        (
            f"current rates as of {anchor.isoformat()} "
            f"({found.trials} runs; not the rates stored in the file)"
        )
    ]
    for entry in document.entries:
        estimate = by_name.get(clean_label(entry.signature))
        if estimate is None or estimate.point is None:
            lines.append(f"  {entry.signature}: not in the current window")
            continue
        lines.append(
            f"  {estimate.events}/{estimate.trials} = {estimate.point:.4f}  "
            f"wilson [{estimate.wilson_low:.4f}, {estimate.wilson_high:.4f}]  "
            f"score {estimate.score:.4f}  waste {estimate.wasted_minutes:.0f} min"
            f"  {entry.signature}"
        )
    return "\n".join(lines) + "\n"


def _trend_row(
    name: str,
    recent_events: int,
    recent_trials: int,
    prior_events: int,
    prior_trials: int,
    alpha: float,
) -> dict[str, object]:
    recent_text = _count_text(recent_events, recent_trials)
    prior_text = _count_text(prior_events, prior_trials)
    if recent_trials < 1 or prior_trials < 1:
        return {
            "signature": name,
            "recent_events": recent_events,
            "recent_trials": recent_trials,
            "prior_events": prior_events,
            "prior_trials": prior_trials,
            "pvalue": None,
            "direction": None,
            "significant": False,
            "recent_text": recent_text,
            "prior_text": prior_text,
            "test_text": "not enough runs in one of the windows to test the rates",
        }
    test = compare_proportions(prior_events, prior_trials, recent_events, recent_trials)
    if test.estimate_2 > test.estimate_1:
        direction = "greater"
        pvalue = test.fisher.pvalue_greater
    elif test.estimate_2 < test.estimate_1:
        direction = "less"
        pvalue = test.fisher.pvalue_less
    else:
        direction = "equal"
        pvalue = test.fisher.pvalue_two_sided
    significant = direction != "equal" and pvalue < alpha
    if significant:
        verdict = f"significant at {alpha:g} ({direction})"
    elif direction == "equal":
        verdict = "rates are equal"
    else:
        verdict = f"not distinguishable from noise at {alpha:g} ({direction})"
    return {
        "signature": name,
        "recent_events": recent_events,
        "recent_trials": recent_trials,
        "prior_events": prior_events,
        "prior_trials": prior_trials,
        "pvalue": pvalue,
        "direction": direction,
        "significant": significant,
        "recent_text": recent_text,
        "prior_text": prior_text,
        "test_text": f"fisher p={pvalue:.4f}  {verdict}",
    }


def _count_text(events: int, trials: int) -> str:
    if trials < 1:
        return f"{events}/{trials}  no runs"
    interval = wilson_interval(events, trials)
    rate = events / trials
    return f"{events}/{trials} = {rate:.4f}  [{interval.low:.4f}, {interval.high:.4f}]"


def _trials(calendar: Calendar, start: date, end: date) -> int:
    return sum(count for day, count in calendar.run_counts if start <= day <= end)


def _events(group: GroupSeries | None, start: date, end: date) -> int:
    if group is None:
        return 0
    return sum(day.events for day in group.days if start <= day.day <= end)


def _match_group(groups: tuple[GroupSeries, ...], name: str) -> GroupSeries | None:
    cleaned = clean_label(name)
    for group in groups:
        if group.name == cleaned:
            return group
    return None


def _clears(estimate: RateEstimate | None, min_rate: float) -> bool:
    if estimate is None or estimate.wilson_low is None:
        return False
    return estimate.wilson_low + 1e-12 >= float(min_rate)


def _fill_entry(
    entry: Entry,
    estimate: RateEstimate | None,
    min_rate: float,
    conservative: bool,
) -> Entry:
    if estimate is None:
        return entry
    low = estimate.wilson_low
    high = estimate.wilson_high
    reason = entry.reason
    if conservative and low is not None:
        reason = f"{reason}; Wilson lower bound {low:.4f} clears {float(min_rate):.4f}"
    return replace(
        entry,
        reason=reason,
        rate_low=low,
        rate_high=high,
        score=estimate.score,
        wasted_minutes=estimate.wasted_minutes,
    )


def _day(value: date) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise StatsError("today must be a datetime.date")
    return value
