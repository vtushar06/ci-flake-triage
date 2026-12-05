"""Change points in a daily flake-rate series.

Three detectors, because they fail in different ways.

CUSUM watches a reference rate and accumulates the binomial log likelihood
ratio for a shift of a given size. A run of ordinary days keeps the sum at
zero. A sustained move off the reference crosses a threshold. The
reference starts as the rate of a baseline prefix (or a rate the caller
supplies) and, after an alarm, becomes the rate of the excursion that
just fired. That is what makes "became flaky, then got fixed" two alarms
instead of one alarm that never resets. A baseline with no successes does
not run the downward detector: there is no lower rate to fall to, and a
stream of zeros is not a fix.

Bayesian online change-point detection (Adams and MacKay) is the abrupt
companion. A constant hazard is the prior chance that each new day starts
a new regime. The predictive distribution inside a regime is beta-binomial
with a Jeffreys prior, reset at each hypothesized change. With a constant
hazard the probability that the change is exactly today is the hazard on
every day; the data shows up as a collapse in the most probable run
length. A sharp jump collapses it. A slow drift, which is what the CUSUM
is for, usually does not.

Binary segmentation is retrospective. It splits the window at the point
where two binomial rates fit the counts better than one, and it keeps the
split only when the likelihood-ratio deviance beats a BIC penalty. It then
repeats on each side. A change that was already underway at the start of
the window, which the CUSUM baseline can swallow, still shows up here.

Consensus is not a fourth detector. It reports a day on which at least two
of the three agree, in the same direction, within a few days. One method
firing alone stays in the listing; it is just not called agreement.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from .errors import StatsError
from .prior import Prior
from .series import DayCount
from .special import chi2_sf_1, log_beta_binom_pmf, logsumexp
from .validate import require_positive, require_unit_interval

# SPRT threshold for a false-alarm probability and a missed-alarm
# probability of 0.01: log((1 - beta) / alpha) = log(99).
DEFAULT_CUSUM_THRESHOLD = math.log(99.0)
DEFAULT_HAZARD = 1.0 / 60.0


@dataclass(frozen=True, slots=True)
class ChangeEvent:
    """One detected change.

    ``index`` is the day the detector committed (the CUSUM crossing, the
    BOCPD peak, the first day of a binary-segmentation right-hand segment).
    ``onset_index`` is when the new regime is estimated to have started.
    For CUSUM those differ: the sum needs time to cross, and the onset is
    the day it left zero. For the other methods they are the same index.
    Rates are maximum-likelihood on the two sides the detector compared,
    not shrunk.
    """

    method: str
    index: int
    onset_index: int
    direction: str
    before_rate: float
    after_rate: float
    statistic: float
    detail: str


@dataclass(frozen=True, slots=True)
class CusumConfig:
    """Binomial likelihood-ratio CUSUM.

    ``shift`` is multiplicative. 2 means "detect a doubling and a halving".
    ``baseline_points`` is only used when ``baseline_rate`` is omitted, and
    the detector starts after that prefix so the baseline is not tested
    against itself. ``floor_successes`` keeps an all-zero baseline from
    having a reference rate of exactly zero, which has no likelihood ratio.
    """

    baseline_rate: float | None = None
    baseline_points: int = 10
    shift: float = 2.0
    threshold: float = DEFAULT_CUSUM_THRESHOLD
    floor_successes: float = 0.5
    max_changes: int = 8

    def __post_init__(self) -> None:
        if self.baseline_rate is not None:
            rate = require_unit_interval("baseline_rate", self.baseline_rate, inclusive=True)
            object.__setattr__(self, "baseline_rate", rate)
        points = _positive_int("baseline_points", self.baseline_points)
        shift = require_positive("shift", self.shift)
        if shift <= 1.0:
            raise StatsError("shift must be > 1")
        threshold = require_positive("threshold", self.threshold)
        floor = require_positive("floor_successes", self.floor_successes)
        changes = _positive_int("max_changes", self.max_changes)
        object.__setattr__(self, "baseline_points", points)
        object.__setattr__(self, "shift", shift)
        object.__setattr__(self, "threshold", threshold)
        object.__setattr__(self, "floor_successes", floor)
        object.__setattr__(self, "max_changes", changes)


@dataclass(frozen=True, slots=True)
class CusumResult:
    events: tuple[ChangeEvent, ...]
    notes: tuple[str, ...]
    reference_rate: float


@dataclass(frozen=True, slots=True)
class BocpdConfig:
    """Constant-hazard Bayesian online change-point filter.

    With a constant hazard the probability that the change is exactly
    today is the hazard, every day: the data cancels out of that one
    number. What moves is the most probable run length. An alarm is a
    collapse in that length, and ``threshold`` is the posterior
    probability the new short run has to carry before the collapse is
    reported. The first day is a start, not a change.

    ``hazard`` is the prior probability that any later day starts a new
    regime. A gap of ``g`` days with no runs uses
    ``1 - (1 - hazard) ** g``, so a month of dark CI is a larger prior
    chance of a change than a single quiet night.
    """

    hazard: float = DEFAULT_HAZARD
    threshold: float = 0.5
    prior: Prior | None = None
    max_hypotheses: int = 2000

    def __post_init__(self) -> None:
        hazard = require_unit_interval("hazard", self.hazard, inclusive=False)
        threshold = require_unit_interval("threshold", self.threshold, inclusive=False)
        cap = _positive_int("max_hypotheses", self.max_hypotheses)
        object.__setattr__(self, "hazard", hazard)
        object.__setattr__(self, "threshold", threshold)
        object.__setattr__(self, "max_hypotheses", cap)


@dataclass(frozen=True, slots=True)
class BocpdResult:
    events: tuple[ChangeEvent, ...]
    notes: tuple[str, ...]
    changepoint_probability: tuple[float, ...]
    map_run_length: tuple[int, ...]
    map_probability: tuple[float, ...]
    regime_start: int | None


@dataclass(frozen=True, slots=True)
class BinsegConfig:
    """Retrospective binary segmentation with a BIC penalty.

    A split is kept when ``2 * log_likelihood_ratio > penalty * log(trials)``
    on the segment being split. ``penalty`` 1 is the BIC cost of one extra
    rate. ``min_points`` and ``min_trials`` apply to each side, so a single
    bad day cannot become a regime. ``max_changes`` stops the recursion.
    """

    penalty: float = 1.0
    min_points: int = 5
    min_trials: int = 20
    max_changes: int = 8

    def __post_init__(self) -> None:
        penalty = require_positive("penalty", self.penalty)
        points = _positive_int("min_points", self.min_points)
        trials = _positive_int("min_trials", self.min_trials)
        changes = _positive_int("max_changes", self.max_changes)
        object.__setattr__(self, "penalty", penalty)
        object.__setattr__(self, "min_points", points)
        object.__setattr__(self, "min_trials", trials)
        object.__setattr__(self, "max_changes", changes)


@dataclass(frozen=True, slots=True)
class BinsegResult:
    events: tuple[ChangeEvent, ...]
    notes: tuple[str, ...]


def cusum(days: Sequence[DayCount], config: CusumConfig | None = None) -> CusumResult:
    """Likelihood-ratio CUSUM. One alarm per excursion, then a new reference."""
    chosen = config if config is not None else CusumConfig()
    _require_days(days)
    if not days:
        return CusumResult(events=(), notes=("no days",), reference_rate=0.0)
    reference, start, saw_success, note = _cusum_reference(days, chosen)
    notes = [note] if note else []
    events: list[ChangeEvent] = []
    position = start
    while position < len(days) and len(events) < chosen.max_changes:
        found = _cusum_excursion(
            days,
            position,
            reference,
            chosen,
            allow_down=saw_success,
        )
        if found is None:
            break
        events.append(found)
        reference, saw_success = _rebaseline(days, found, reference)
        position = found.index + 1
    return CusumResult(events=tuple(events), notes=tuple(notes), reference_rate=reference)


def bocpd(days: Sequence[DayCount], config: BocpdConfig | None = None) -> BocpdResult:
    """Online filter. Alarms are collapses in the most probable run length."""
    chosen = config if config is not None else BocpdConfig()
    _require_days(days)
    if not days:
        return BocpdResult((), ("no days",), (), (), (), None)
    prior = chosen.prior if chosen.prior is not None else Prior.jeffreys()
    probabilities, lengths, map_probs, capped = _bocpd_filter(days, chosen, prior)
    alarms = _bocpd_alarms(lengths, map_probs, chosen.threshold)
    events = tuple(_bocpd_event(days, alarms, index, map_probs[index]) for index in alarms)
    regime = _regime_start(lengths)
    notes: list[str] = []
    if capped:
        notes.append(f"kept the {chosen.max_hypotheses} most probable run lengths")
    if regime is None:
        notes.append("the most probable regime is still the start of the window")
    elif not events:
        notes.append("the probable regime changed without a single day clearing the threshold")
    return BocpdResult(
        events=events,
        notes=tuple(notes),
        changepoint_probability=probabilities,
        map_run_length=lengths,
        map_probability=map_probs,
        regime_start=regime,
    )


def binary_segmentation(
    days: Sequence[DayCount],
    config: BinsegConfig | None = None,
) -> BinsegResult:
    """Greedy BIC segmentation. Splits are the first day of each right-hand piece."""
    chosen = config if config is not None else BinsegConfig()
    _require_days(days)
    if len(days) < chosen.min_points * 2:
        return BinsegResult((), ("series is shorter than two minimum segments",))
    prefix_k = [0]
    prefix_n = [0]
    for day in days:
        prefix_k.append(prefix_k[-1] + day.events)
        prefix_n.append(prefix_n[-1] + day.trials)
    found: list[ChangeEvent] = []
    _segment(0, len(days), prefix_k, prefix_n, chosen, found)
    found.sort(key=lambda event: event.index)
    if not found:
        return BinsegResult((), ("no split beat the penalty",))
    return BinsegResult(tuple(found), ())


def consensus(
    events: Sequence[ChangeEvent],
    days: Sequence[DayCount],
    *,
    tolerance_days: int = 3,
) -> tuple[ChangeEvent, ...]:
    """Days where at least two methods agree on the direction.

    Clustering is by onset, not by the day a slow CUSUM finally crossed.
    A new event joins a cluster when it shares the cluster's direction and
    its onset is within ``tolerance_days`` of that cluster's first onset,
    so a chain of barely-overlapping pairs cannot cover a whole quarter.
    """
    _require_days(days)
    tolerance = _non_negative_int("tolerance_days", tolerance_days)
    fresh = [event for event in events if event.method != "consensus"]
    agreed: list[ChangeEvent] = []
    for direction in ("increase", "decrease"):
        group = [event for event in fresh if event.direction == direction]
        group.sort(key=lambda event: _onset_day(event, days).toordinal())
        agreed.extend(_clusters(group, days, tolerance))
    agreed.sort(key=lambda event: event.index)
    return tuple(agreed)


def _cusum_reference(
    days: Sequence[DayCount],
    config: CusumConfig,
) -> tuple[float, int, bool, str]:
    if config.baseline_rate is not None:
        return config.baseline_rate, 0, True, ""
    points = min(config.baseline_points, max(1, len(days) // 3))
    if len(days) < points + 2:
        points = max(1, len(days) // 2)
    successes = sum(day.events for day in days[:points])
    trials = sum(day.trials for day in days[:points])
    if trials <= 0:
        return 0.5, points, False, "baseline had no trials"
    raw = successes / trials
    if successes == 0:
        rate = min(0.5, config.floor_successes / trials)
        note = (
            f"baseline {points} days had no flakes; "
            f"reference rate floored at {rate:.4g}, decrease detector off"
        )
        return rate, points, False, note
    if successes == trials:
        rate = max(0.5, 1.0 - config.floor_successes / trials)
        note = f"baseline {points} days were all flakes; reference rate {rate:.4g}"
        return rate, points, True, note
    return raw, points, True, f"reference rate {raw:.4g} from the first {points} days"


def _cusum_excursion(
    days: Sequence[DayCount],
    start: int,
    reference: float,
    config: CusumConfig,
    *,
    allow_down: bool,
) -> ChangeEvent | None:
    # A reference of exactly 0 or 1 has no likelihood ratio. The floor is
    # far below any rate the baseline estimator would report on real runs.
    reference = min(1.0 - 1e-9, max(1e-9, reference))
    low, high = _shift_rates(reference, config.shift)
    up = 0.0
    down = 0.0
    up_origin = start
    down_origin = start
    allow_up = high > reference
    can_fall = allow_down and low < reference
    for index in range(start, len(days)):
        day = days[index]
        up_alarm: tuple[float, int] | None = None
        down_alarm: tuple[float, int] | None = None
        if allow_up:
            up, up_origin, crossed = _accumulate(
                up,
                up_origin,
                index,
                _llr(day.events, day.trials, high, reference),
                config.threshold,
            )
            if crossed:
                up_alarm = (up, up_origin)
        if can_fall:
            down, down_origin, crossed = _accumulate(
                down,
                down_origin,
                index,
                _llr(day.events, day.trials, low, reference),
                config.threshold,
            )
            if crossed:
                down_alarm = (down, down_origin)
        if up_alarm is None and down_alarm is None:
            continue
        if down_alarm is None or (up_alarm is not None and up_alarm[0] >= down_alarm[0]):
            assert up_alarm is not None
            statistic, origin = up_alarm
            return _cusum_event(days, index, origin, "increase", reference, high, statistic, start)
        statistic, origin = down_alarm
        return _cusum_event(days, index, origin, "decrease", reference, low, statistic, start)
    return None


def _accumulate(
    statistic: float,
    origin: int,
    index: int,
    increment: float,
    threshold: float,
) -> tuple[float, int, bool]:
    updated = statistic + increment
    updated = max(updated, 0.0)
    if updated == 0.0:
        return 0.0, index + 1, False
    return updated, origin, updated >= threshold


def _cusum_event(
    days: Sequence[DayCount],
    index: int,
    origin: int,
    direction: str,
    reference: float,
    target: float,
    statistic: float,
    search_start: int,
) -> ChangeEvent:
    onset = origin if search_start <= origin <= index else index
    before = _rate(days, search_start, onset)
    after = _rate(days, onset, index + 1)
    # The sides of the excursion can be empty when the sum crosses on the
    # first day. Fall back to the reference and the alternative the sum
    # was aimed at, which are always defined.
    if before is None:
        before = reference
    if after is None:
        after = target
    return ChangeEvent(
        method="cusum",
        index=index,
        onset_index=onset,
        direction=direction,
        before_rate=before,
        after_rate=after,
        statistic=statistic,
        detail=f"reference {reference:.4g}, alternative {target:.4g}",
    )


def _rebaseline(
    days: Sequence[DayCount], event: ChangeEvent, previous: float
) -> tuple[float, bool]:
    """The excursion's own rate becomes the reference the next excursion is judged against."""
    rate = _rate(days, event.onset_index, event.index + 1)
    if rate is None:
        rate = previous
    rate = min(1.0 - 1e-9, max(1e-9, rate))
    saw_success = rate > 1e-6
    return rate, saw_success


def _shift_rates(reference: float, shift: float) -> tuple[float, float]:
    eps = 1e-9
    base = min(1.0 - eps, max(eps, reference))
    high = min(1.0 - eps, base * shift)
    if high <= base:
        high = min(1.0 - eps, base + max(0.01, (1.0 - base) * 0.5))
    low = max(eps, base / shift)
    if low >= base:
        low = max(eps, base * 0.5)
    return low, high


def _llr(successes: int, trials: int, alternative: float, null: float) -> float:
    """Binomial log likelihood ratio of ``alternative`` against ``null``."""
    if trials <= 0:
        return 0.0
    return successes * math.log(alternative / null) + (trials - successes) * math.log(
        (1.0 - alternative) / (1.0 - null)
    )


@dataclass(slots=True)
class _Run:
    length: int
    log_p: float
    alpha: float
    beta: float


def _bocpd_filter(
    days: Sequence[DayCount],
    config: BocpdConfig,
    prior: Prior,
) -> tuple[tuple[float, ...], tuple[int, ...], tuple[float, ...], bool]:
    runs: list[_Run] = []
    probabilities: list[float] = []
    lengths: list[int] = []
    map_probs: list[float] = []
    capped = False
    previous: DayCount | None = None
    for day in days:
        if not runs:
            runs = [_Run(0, 0.0, prior.alpha + day.events, prior.beta + day.trials - day.events)]
            probabilities.append(1.0)
            lengths.append(0)
            map_probs.append(1.0)
            previous = day
            continue
        assert previous is not None
        gap = max(1, (day.day - previous.day).days)
        previous = day
        log_hazard, log_survive = _gap_hazard(config.hazard, gap)
        predictive = [
            log_beta_binom_pmf(day.events, day.trials, run.alpha, run.beta) for run in runs
        ]
        log_cp = logsumexp(
            [run.log_p + step + log_hazard for run, step in zip(runs, predictive, strict=True)]
        )
        grown = [
            _Run(
                length=run.length + 1,
                log_p=run.log_p + step + log_survive,
                alpha=run.alpha + day.events,
                beta=run.beta + day.trials - day.events,
            )
            for run, step in zip(runs, predictive, strict=True)
        ]
        fresh = _Run(0, log_cp, prior.alpha + day.events, prior.beta + day.trials - day.events)
        runs = _normalize([fresh, *grown])
        runs, hit_cap = _prune(runs, config.max_hypotheses)
        capped = capped or hit_cap
        change = 0.0
        for run in runs:
            if run.length == 0:
                change = math.exp(run.log_p)
                break
        probabilities.append(change)
        best = max(runs, key=lambda run: run.log_p)
        lengths.append(best.length)
        map_probs.append(math.exp(best.log_p))
    return tuple(probabilities), tuple(lengths), tuple(map_probs), capped


def _gap_hazard(hazard: float, gap: int) -> tuple[float, float]:
    """``log(1 - (1 - h)^g)`` and ``log((1 - h)^g)``."""
    log_survive = gap * math.log1p(-hazard)
    if log_survive < -40.0:
        return 0.0, log_survive
    survive = math.exp(log_survive)
    if survive >= 1.0:
        return math.log(gap * hazard), log_survive
    return math.log1p(-survive), log_survive


def _normalize(runs: list[_Run]) -> list[_Run]:
    log_norm = logsumexp([run.log_p for run in runs])
    return [_Run(run.length, run.log_p - log_norm, run.alpha, run.beta) for run in runs]


def _prune(runs: list[_Run], cap: int) -> tuple[list[_Run], bool]:
    """Drop hypotheses that cannot move the posterior, then enforce the cap.

    A relative floor of about ``1e-12`` removes dust left by the recursion.
    The cap only binds on a long series that really is keeping that many
    live run lengths. The most probable ones stay, and what remains is
    renormalized so the next step still sees a distribution.
    """
    if not runs:
        return runs, False
    peak = max(run.log_p for run in runs)
    kept = [run for run in runs if run.log_p >= peak - 27.6]
    capped = False
    if len(kept) > cap:
        kept.sort(key=lambda run: run.log_p, reverse=True)
        kept = kept[:cap]
        capped = True
    if len(kept) == len(runs):
        return runs, False
    return _normalize(kept), capped


def _bocpd_alarms(
    lengths: Sequence[int],
    map_probs: Sequence[float],
    threshold: float,
) -> list[int]:
    """Days where the most probable regime start jumps forward.

    ``P(r_t = 0)`` is the hazard on every day, so it is not the alarm.
    A real change shows up as the run length collapsing and the new short
    run carrying most of the posterior. ``threshold`` is that posterior
    mass.
    """
    alarms: list[int] = []
    previous_start = 0
    for index in range(1, len(lengths)):
        start = index - lengths[index]
        if start <= previous_start or map_probs[index] < threshold:
            continue
        # A one-day creep of a stable run length is the filter keeping a
        # short hypothesis warm, not a new regime. A real change either
        # shortens the run or relocates its start by more than a day.
        jump = start - previous_start
        shorter = lengths[index] < lengths[index - 1]
        if not shorter and jump <= 1:
            continue
        alarms.append(index)
        previous_start = start
    return alarms


def _bocpd_event(
    days: Sequence[DayCount],
    alarms: list[int],
    index: int,
    probability: float,
) -> ChangeEvent:
    position = alarms.index(index)
    previous = 0 if position == 0 else alarms[position - 1]
    nxt = len(days) if position + 1 == len(alarms) else alarms[position + 1]
    before = _rate(days, previous, index)
    after = _rate(days, index, nxt)
    before_rate = 0.0 if before is None else before
    after_rate = 0.0 if after is None else after
    direction = "increase" if after_rate >= before_rate else "decrease"
    return ChangeEvent(
        method="bocpd",
        index=index,
        onset_index=index,
        direction=direction,
        before_rate=before_rate,
        after_rate=after_rate,
        statistic=probability,
        detail=f"posterior mass on the new regime {probability:.3f}",
    )


def _regime_start(lengths: Sequence[int]) -> int | None:
    """Index where the final most-probable regime began, if that is not day 0."""
    if not lengths:
        return None
    start = (len(lengths) - 1) - lengths[-1]
    if start <= 0:
        return None
    return start


def _segment(
    start: int,
    end: int,
    prefix_k: list[int],
    prefix_n: list[int],
    config: BinsegConfig,
    found: list[ChangeEvent],
) -> None:
    if len(found) >= config.max_changes:
        return
    if end - start < config.min_points * 2:
        return
    total_k = prefix_k[end] - prefix_k[start]
    total_n = prefix_n[end] - prefix_n[start]
    if total_n <= 1:
        return
    base = _binomial_ll(total_k, total_n)
    best_gain = 0.0
    best_index: int | None = None
    for index in range(start + config.min_points, end - config.min_points + 1):
        left_n = prefix_n[index] - prefix_n[start]
        right_n = total_n - left_n
        if left_n < config.min_trials or right_n < config.min_trials:
            continue
        left_k = prefix_k[index] - prefix_k[start]
        right_k = total_k - left_k
        gain = _binomial_ll(left_k, left_n) + _binomial_ll(right_k, right_n) - base
        if gain > best_gain:
            best_gain = gain
            best_index = index
    if best_index is None:
        return
    deviance = 2.0 * best_gain
    if deviance <= config.penalty * math.log(total_n):
        return
    left_k = prefix_k[best_index] - prefix_k[start]
    left_n = prefix_n[best_index] - prefix_n[start]
    right_k = total_k - left_k
    right_n = total_n - left_n
    before = left_k / left_n
    after = right_k / right_n
    if after == before:
        return
    naive = chi2_sf_1(deviance)
    found.append(
        ChangeEvent(
            method="binseg",
            index=best_index,
            onset_index=best_index,
            direction="increase" if after > before else "decrease",
            before_rate=before,
            after_rate=after,
            statistic=deviance,
            detail=f"deviance {deviance:.2f}, naive chi-square p {naive:.3g}",
        )
    )
    _segment(start, best_index, prefix_k, prefix_n, config, found)
    _segment(best_index, end, prefix_k, prefix_n, config, found)


def _binomial_ll(successes: int, trials: int) -> float:
    """Bernoulli log likelihood at the MLE. Zero at a boundary rate.

    All failures have likelihood 1 under ``p = 0``, and the log is 0. Same
    for all successes. Those segments are real (a quiet month) and must
    not be treated as missing data.
    """
    if trials <= 0 or successes <= 0 or successes >= trials:
        return 0.0
    rate = successes / trials
    return successes * math.log(rate) + (trials - successes) * math.log1p(-rate)


def _clusters(
    events: list[ChangeEvent],
    days: Sequence[DayCount],
    tolerance: int,
) -> list[ChangeEvent]:
    if not events:
        return []
    clusters: list[list[ChangeEvent]] = [[events[0]]]
    anchor = _onset_day(events[0], days)
    for event in events[1:]:
        day = _onset_day(event, days)
        if (day - anchor).days <= tolerance:
            clusters[-1].append(event)
            continue
        clusters.append([event])
        anchor = day
    built: list[ChangeEvent] = []
    for cluster in clusters:
        methods = sorted({event.method for event in cluster})
        if len(methods) < 2:
            continue
        onsets = sorted(event.onset_index for event in cluster)
        index = onsets[len(onsets) // 2]
        before = sum(event.before_rate for event in cluster) / len(cluster)
        after = sum(event.after_rate for event in cluster) / len(cluster)
        built.append(
            ChangeEvent(
                method="consensus",
                index=index,
                onset_index=index,
                direction=cluster[0].direction,
                before_rate=before,
                after_rate=after,
                statistic=float(len(methods)),
                detail="agreed by " + ", ".join(methods),
            )
        )
    return built


def _onset_day(event: ChangeEvent, days: Sequence[DayCount]) -> date:
    if not 0 <= event.onset_index < len(days):
        raise StatsError(f"{event.method} onset {event.onset_index} is outside the series")
    return days[event.onset_index].day


def _rate(days: Sequence[DayCount], start: int, end: int) -> float | None:
    if end <= start:
        return None
    trials = sum(day.trials for day in days[start:end])
    if trials <= 0:
        return None
    successes = sum(day.events for day in days[start:end])
    return successes / trials


def _require_days(days: Sequence[DayCount]) -> None:
    for day in days:
        if not isinstance(day, DayCount):
            raise StatsError("change detection expects day counts")


def _positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise StatsError(f"{name} must be an integer >= 1")
    return value


def _non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StatsError(f"{name} must be an integer >= 0")
    return value
