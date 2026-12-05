"""Per-signature and per-job flake-rate estimates.

This is the layer the command and the report hooks call. It turns a
corpus into intervals, a decay-weighted score, and wasted minutes, and it
runs the change-point detectors and the before/after test for one group.
The counting rules live in :mod:`flaketriage.stats.series`. The formulas
live in the modules those names point at. Nothing here reads the clock:
``today`` is an argument.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime

from ..classify import classify
from .changepoint import (
    BinsegConfig,
    BinsegResult,
    BocpdConfig,
    BocpdResult,
    ChangeEvent,
    CusumConfig,
    CusumResult,
    binary_segmentation,
    bocpd,
    consensus,
    cusum,
)
from .errors import StatsError
from .hypothesis import ProportionComparison, SampleSize, compare_proportions, equal_sample_size
from .intervals import beta_interval, wilson_interval
from .prior import DEFAULT_PRIOR, Prior
from .score import weighted_rate
from .series import (
    Calendar,
    DayCount,
    GroupSeries,
    Ignored,
    clean_label,
    daily_rate_summary,
    prepare,
)
from .validate import require_unit_interval
from .waste import DurationModel, wasted_minutes

RANK_KEYS = ("waste", "score", "rate", "lower")
KINDS = ("signature", "job")
METHODS = ("cusum", "bocpd", "binseg")


@dataclass(frozen=True, slots=True)
class RateEstimate:
    """One signature or one job.

    ``events / trials`` is the binomial rate: distinct runs that carried
    this name, over workflow runs in the window. ``occurrences`` counts
    flake records and can be larger, because two jobs in one run can emit
    the same signature. Intervals and the score use events. Waste uses
    occurrences.

    ``score`` is the decay-weighted posterior quantile (default the 5th
    percentile). The Wilson and beta intervals are unweighted, on the raw
    window. A signature that flared last quarter and has since gone quiet
    can have a wide-but-real Wilson interval and a small score. That is
    intentional: the interval says what the window showed, the score says
    whether it is still showing it.
    """

    kind: str
    name: str
    bucket: str
    bucket_why: str
    trials: int
    events: int
    occurrences: int
    point: float | None
    wilson_low: float | None
    wilson_high: float | None
    wilson_center: float | None
    posterior_mean: float
    credible_low: float
    credible_high: float
    hpd_low: float
    hpd_high: float
    hpd_kind: str
    score: float
    score_quantile: float
    n_eff: float
    k_eff: float
    recent_share: float
    first_seen: date | None
    last_seen: date | None
    jobs: tuple[str, ...]
    wasted_minutes: float
    waste_share: float
    daily_median: float | None
    daily_spread: float | None


@dataclass(frozen=True, slots=True)
class Analysis:
    """Estimates for every group that cleared ``min_events``.

    Signature rows and job rows are separate rankings. A flake is in both,
    so the two waste totals are two views of one set of records, not a sum.
    Within a kind, ``waste_share`` sums to 1 over the rows that are here
    (after ``min_events``), or to 0 when every cost was zero.
    """

    today: date
    since: date | None
    until: date
    trials: int
    first_run: date | None
    last_run: date | None
    prior: Prior
    half_life_days: float
    confidence: float
    score_quantile: float
    duration: DurationModel
    ignored: Ignored
    signatures: tuple[RateEstimate, ...]
    jobs: tuple[RateEstimate, ...]

    @property
    def signature_waste(self) -> float:
        return sum(row.wasted_minutes for row in self.signatures)

    @property
    def job_waste(self) -> float:
        return sum(row.wasted_minutes for row in self.jobs)


@dataclass(frozen=True, slots=True)
class Comparison:
    """Before/after test for one signature or job.

    ``split`` is the first day of the after window. ``call`` is ``reduced``
    when the after rate is lower and Fisher's exact lower tail is below
    ``alpha``, ``increased`` for the mirror, and ``not-significant``
    otherwise. The call follows Fisher. ``disagreement`` is true when that
    and Newcombe's interval do not tell the same yes/no story: the interval
    excludes zero exactly when the z-style reading is confident, and Fisher
    can dissent at small counts.
    """

    name: str
    kind: str
    split: date
    before_events: int
    before_trials: int
    after_events: int
    after_trials: int
    test: ProportionComparison
    alpha: float
    call: str
    disagreement: bool
    sample_size: SampleSize


@dataclass(frozen=True, slots=True)
class ChangeReport:
    """Detectors run on one group's daily series, plus any consensus."""

    name: str
    kind: str
    days: tuple[DayCount, ...]
    events: tuple[ChangeEvent, ...]
    notes: tuple[str, ...]
    regime_start: int | None
    daily_median: float | None
    daily_spread: float | None


def analyze(
    state: Mapping[str, object],
    *,
    today: date,
    since: date | None = None,
    until: date | None = None,
    half_life_days: float = 14.0,
    prior: Prior | None = None,
    confidence: float = 0.95,
    score_quantile: float = 0.05,
    duration: DurationModel | None = None,
    min_events: int = 1,
) -> Analysis:
    """Estimate every signature and job in ``state`` as of ``today``."""
    anchor = _day("today", today)
    chosen_prior = prior if prior is not None else DEFAULT_PRIOR
    level = require_unit_interval("confidence", confidence, inclusive=False)
    quantile = require_unit_interval("score_quantile", score_quantile, inclusive=False)
    if isinstance(half_life_days, bool) or not isinstance(half_life_days, (int, float)):
        raise StatsError("half_life_days must be > 0")
    if float(half_life_days) <= 0.0:
        raise StatsError("half_life_days must be > 0")
    floor = _non_negative_int("min_events", min_events)
    model = duration if duration is not None else DurationModel()
    calendar = prepare(state, today=anchor, since=since, until=until)
    signatures = _rows(
        calendar.signatures,
        anchor,
        chosen_prior,
        float(half_life_days),
        level,
        quantile,
        model,
        floor,
    )
    jobs = _rows(
        calendar.jobs, anchor, chosen_prior, float(half_life_days), level, quantile, model, floor
    )
    return Analysis(
        today=anchor,
        since=since,
        until=calendar.until,
        trials=calendar.trials,
        first_run=calendar.first_run,
        last_run=calendar.last_run,
        prior=chosen_prior,
        half_life_days=float(half_life_days),
        confidence=level,
        score_quantile=quantile,
        duration=model,
        ignored=calendar.ignored,
        signatures=signatures,
        jobs=jobs,
    )


def rank_estimates(
    rows: tuple[RateEstimate, ...] | list[RateEstimate], by: str
) -> tuple[RateEstimate, ...]:
    """Reorder rows. ``waste_share`` is left as it was."""
    if by not in RANK_KEYS:
        known = ", ".join(RANK_KEYS)
        raise StatsError(f"unknown rank {by!r}; known ranks: {known}")
    return tuple(sorted(rows, key=_rank_key(by)))


def compare_group(
    state: Mapping[str, object],
    name: str,
    *,
    split: date,
    today: date,
    kind: str = "signature",
    since: date | None = None,
    until: date | None = None,
    alpha: float = 0.05,
    confidence: float = 0.95,
) -> Comparison:
    """Test whether ``name``'s rate changed at ``split``.

    The split day belongs to the after window. Both windows need at least
    one run; a fix cannot be declared from an empty side.
    """
    anchor = _day("today", today)
    cut = _day("split", split)
    level = require_unit_interval("alpha", alpha, inclusive=False)
    group = _find(prepare(state, today=anchor, since=since, until=until), _kind(kind), name)
    before_events, before_trials = _side(group, cut, before=True)
    after_events, after_trials = _side(group, cut, before=False)
    if before_trials < 1 or after_trials < 1:
        raise StatsError(
            f"{name!r} needs runs on both sides of {cut.isoformat()} "
            f"({before_trials} before, {after_trials} after)"
        )
    test = compare_proportions(
        before_events,
        before_trials,
        after_events,
        after_trials,
        confidence=confidence,
    )
    call = _call(test, level)
    # Fisher's two-sided p-value and Newcombe's interval answer the same
    # yes/no question in different ways. At small counts they can split.
    fisher_says_change = test.fisher.pvalue_two_sided < level
    disagreement = fisher_says_change != test.interval_excludes_zero
    size = equal_sample_size(test.estimate_1, test.estimate_2, alpha=level)
    return Comparison(
        name=group.name,
        kind=group.kind,
        split=cut,
        before_events=before_events,
        before_trials=before_trials,
        after_events=after_events,
        after_trials=after_trials,
        test=test,
        alpha=level,
        call=call,
        disagreement=disagreement,
        sample_size=size,
    )


def detect_changes(
    state: Mapping[str, object],
    name: str,
    *,
    today: date,
    kind: str = "signature",
    since: date | None = None,
    until: date | None = None,
    methods: tuple[str, ...] = METHODS,
    cusum_config: CusumConfig | None = None,
    bocpd_config: BocpdConfig | None = None,
    binseg_config: BinsegConfig | None = None,
    tolerance_days: int = 3,
) -> ChangeReport:
    """Run the requested detectors on one group and add consensus events."""
    anchor = _day("today", today)
    selected = _methods(methods)
    group = _find(prepare(state, today=anchor, since=since, until=until), _kind(kind), name)
    events: list[ChangeEvent] = []
    notes: list[str] = []
    regime: int | None = None
    if "cusum" in selected:
        found = cusum(group.days, cusum_config)
        events.extend(found.events)
        notes.extend(_tagged("cusum", found))
    if "bocpd" in selected:
        found_b = bocpd(group.days, bocpd_config)
        events.extend(found_b.events)
        notes.extend(_tagged("bocpd", found_b))
        regime = found_b.regime_start
    if "binseg" in selected:
        found_s = binary_segmentation(group.days, binseg_config)
        events.extend(found_s.events)
        notes.extend(_tagged("binseg", found_s))
    agreed = consensus(events, group.days, tolerance_days=tolerance_days)
    median, spread = daily_rate_summary(group.days)
    return ChangeReport(
        name=group.name,
        kind=group.kind,
        days=group.days,
        events=tuple(events) + agreed,
        notes=tuple(note for note in notes if note),
        regime_start=regime,
        daily_median=median,
        daily_spread=spread,
    )


def _rows(
    groups: tuple[GroupSeries, ...],
    today: date,
    prior: Prior,
    half_life: float,
    confidence: float,
    quantile: float,
    duration: DurationModel,
    min_events: int,
) -> tuple[RateEstimate, ...]:
    built = [
        _estimate(group, today, prior, half_life, confidence, quantile, duration)
        for group in groups
        if group.events >= min_events
    ]
    ordered = sorted(built, key=_rank_key("waste"))
    return _with_shares(ordered)


def _estimate(
    group: GroupSeries,
    today: date,
    prior: Prior,
    half_life: float,
    confidence: float,
    quantile: float,
    duration: DurationModel,
) -> RateEstimate:
    if group.kind == "signature":
        bucket, why = classify(group.name, group.raw)
    else:
        bucket, why = "", ""
    trials = group.trials
    events = group.events
    point = events / trials if trials else None
    wilson_low = wilson_high = wilson_center = None
    if trials > 0:
        wilson = wilson_interval(events, trials, confidence=confidence)
        wilson_low, wilson_high, wilson_center = wilson.low, wilson.high, wilson.center
    posterior = beta_interval(events, trials, prior=prior, confidence=confidence)
    weighted = weighted_rate(
        [(day.day, day.events, day.trials) for day in group.days],
        as_of=today,
        half_life_days=half_life,
        prior=prior,
        quantile=quantile,
    )
    median, spread = daily_rate_summary(group.days)
    return RateEstimate(
        kind=group.kind,
        name=group.name,
        bucket=bucket,
        bucket_why=why,
        trials=trials,
        events=events,
        occurrences=len(group.occurrences),
        point=point,
        wilson_low=wilson_low,
        wilson_high=wilson_high,
        wilson_center=wilson_center,
        posterior_mean=posterior.mean,
        credible_low=posterior.low,
        credible_high=posterior.high,
        hpd_low=posterior.hpd_low,
        hpd_high=posterior.hpd_high,
        hpd_kind=posterior.hpd_kind,
        score=weighted.score,
        score_quantile=quantile,
        n_eff=weighted.n_eff,
        k_eff=weighted.k_eff,
        recent_share=weighted.recent_share,
        first_seen=group.first_seen,
        last_seen=group.last_seen,
        jobs=group.jobs,
        wasted_minutes=wasted_minutes(group.occurrences, duration),
        waste_share=0.0,
        daily_median=median,
        daily_spread=spread,
    )


def _with_shares(rows: list[RateEstimate]) -> tuple[RateEstimate, ...]:
    total = sum(row.wasted_minutes for row in rows)
    shared: list[RateEstimate] = []
    for row in rows:
        share = row.wasted_minutes / total if total > 0.0 else 0.0
        shared.append(replace(row, waste_share=share))
    return tuple(shared)


def _rank_key(by: str) -> Callable[[RateEstimate], tuple[float, float | int, str]]:
    def waste(row: RateEstimate) -> tuple[float, float, str]:
        return (-row.wasted_minutes, -row.score, row.name)

    def score(row: RateEstimate) -> tuple[float, float, str]:
        return (-row.score, -row.wasted_minutes, row.name)

    def rate(row: RateEstimate) -> tuple[float, int, str]:
        return (-(row.point or 0.0), -row.events, row.name)

    def lower(row: RateEstimate) -> tuple[float, int, str]:
        return (-(row.wilson_low or 0.0), -row.events, row.name)

    keys = {"waste": waste, "score": score, "rate": rate, "lower": lower}
    return keys[by]


def _side(group: GroupSeries, split: date, *, before: bool) -> tuple[int, int]:
    events = 0
    trials = 0
    for day in group.days:
        if before and day.day >= split:
            continue
        if not before and day.day < split:
            continue
        events += day.events
        trials += day.trials
    return events, trials


def _call(test: ProportionComparison, alpha: float) -> str:
    if test.estimate_2 < test.estimate_1 and test.fisher.pvalue_less < alpha:
        return "reduced"
    if test.estimate_2 > test.estimate_1 and test.fisher.pvalue_greater < alpha:
        return "increased"
    return "not-significant"


def _find(calendar: Calendar, kind: str, name: str) -> GroupSeries:
    cleaned = clean_label(name) if isinstance(name, str) else ""
    if not cleaned:
        raise StatsError(f"{kind} name is empty")
    pool = calendar.signatures if kind == "signature" else calendar.jobs
    for group in pool:
        if group.name == cleaned:
            return group
    raise StatsError(f"no {kind} {cleaned!r} in the window")


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise StatsError(f"kind must be signature or job, got {kind!r}")
    return kind


def _methods(methods: tuple[str, ...]) -> tuple[str, ...]:
    if not methods:
        raise StatsError("name at least one change-point method")
    unknown = [name for name in methods if name not in METHODS]
    if unknown:
        known = ", ".join(METHODS)
        raise StatsError(f"unknown method {unknown[0]!r}; known methods: {known}")
    return methods


def _tagged(method: str, result: CusumResult | BocpdResult | BinsegResult) -> list[str]:
    return [f"{method}: {note}" for note in result.notes]


def _day(name: str, value: object) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise StatsError(f"{name} must be a datetime.date")
    return value


def _non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StatsError(f"{name} must be an integer >= 0")
    return value
