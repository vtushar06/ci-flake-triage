"""Tests for "did the rate actually change?"

Two windows of runs, each run either carrying the signature or not, are a
2x2 table. Fisher's exact test is the probability of this table or a more
extreme one with the same margins, under the hypergeometric distribution
that independence implies. It is valid at any sample size, which matters
here: a week of CI is often a few dozen runs. The two-proportion z test is
the large-sample companion, with the pooled standard error under the null.
Newcombe's hybrid score interval is the interval for the difference of the
two rates; it is built from the two Wilson intervals and does not use the
pooled error, so it can disagree with the z test near zero. When they
disagree, the comparison says so and the call follows Fisher.

The exact p-value is a rational number when the support is narrow enough
to sum with Python integers. Wider tables use ``lgamma`` and the same
hypergeometric recurrence. The two agree to well under ``1e-9`` on every
table the rational path can finish; the tests check that on the classic
worked example rather than trusting one implementation.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from .errors import StatsError
from .intervals import wilson_interval
from .special import binom, chi2_sf_1, log_binom, logsumexp, norm_cdf, norm_ppf, norm_sf
from .validate import require_count, require_unit_interval

# Past this many admissible tables the integer coefficients dominate the
# runtime and the log-gamma tail is the one a command should use.
_EXACT_SUPPORT_LIMIT = 2500


@dataclass(frozen=True, slots=True)
class FisherResult:
    """Fisher's exact test on ``[[a, b], [c, d]]``.

    The odds ratio is ``a * d / (b * c)``, the usual sample odds ratio.
    It is ``None`` when a zero cell makes it undefined (``0/0``) and
    infinite when the denominator is zero and the numerator is not.
    ``pvalue_less`` sums hypergeometric probabilities for tables with a
    first-row, first-column entry of ``a`` or smaller. ``pvalue_greater``
    sums the other tail. ``pvalue_two_sided`` sums every table with the
    same margins whose probability is at most the observed table's.
    """

    a: int
    b: int
    c: int
    d: int
    odds_ratio: float | None
    pvalue_less: float
    pvalue_greater: float
    pvalue_two_sided: float
    method: str


@dataclass(frozen=True, slots=True)
class ProportionComparison:
    """Sample 2 against sample 1.

    ``difference`` is ``p2 - p1``. A negative difference means sample 2
    failed less often. ``pvalue_less`` is the evidence for that, from
    Fisher, arranged so "less" refers to sample 2's rate. ``z`` uses the
    same direction: negative when sample 2 is lower. ``newcombe_low`` and
    ``newcombe_high`` bracket ``p2 - p1``.
    """

    successes_1: int
    trials_1: int
    successes_2: int
    trials_2: int
    estimate_1: float
    estimate_2: float
    difference: float
    z: float
    z_pvalue_less: float
    z_pvalue_greater: float
    z_pvalue_two_sided: float
    newcombe_low: float
    newcombe_high: float
    fisher: FisherResult
    confidence: float

    @property
    def interval_excludes_zero(self) -> bool:
        return self.newcombe_high < 0.0 or self.newcombe_low > 0.0


@dataclass(frozen=True, slots=True)
class SampleSize:
    """Equal-n sample size for a two-sided two-proportion z test.

    ``per_group`` is the normal approximation

        n = (z_{1 - alpha/2} + z_{power})^2 * (p1(1-p1) + p2(1-p2)) / (p1 - p2)^2

    It is infinite when the two rates are equal. ``approximation_warning``
    is set when either rate is within 0.05 of 0 or 1, where this formula
    is optimistic and Fisher's test on the observed table is the one to
    read. The number is still reported: "about how many runs" is useful
    even when the approximation is rough, as long as the warning travels
    with it.
    """

    per_group: float
    alpha: float
    power: float
    rate_1: float
    rate_2: float
    approximation_warning: bool


def fisher_exact(a: int, b: int, c: int, d: int) -> FisherResult:
    """Fisher's exact test for the table ``[[a, b], [c, d]]``.

    All four cells are non-negative integers. The hypergeometric is
    conditioned on the row and column totals: population ``a+b+c+d``,
    ``a+b`` marked items, ``a+c`` draws, ``a`` marked draws observed.
    """
    cells = (
        require_count("table cell a", a),
        require_count("table cell b", b),
        require_count("table cell c", c),
        require_count("table cell d", d),
    )
    aa, bb, cc, dd = cells
    odds = _odds_ratio(aa, bb, cc, dd)
    population = aa + bb + cc + dd
    marked = aa + bb
    draws = aa + cc
    lo = max(0, draws - (population - marked))
    hi = min(draws, marked)
    if hi < lo:
        raise StatsError("fisher table has an empty support")
    if hi - lo > _EXACT_SUPPORT_LIMIT:
        less, greater, two = _fisher_log(aa, population, marked, draws, lo, hi)
        method = "log-gamma"
    else:
        less, greater, two = _fisher_rational(aa, population, marked, draws, lo, hi)
        method = "rational"
    return FisherResult(
        a=aa,
        b=bb,
        c=cc,
        d=dd,
        odds_ratio=odds,
        pvalue_less=less,
        pvalue_greater=greater,
        pvalue_two_sided=two,
        method=method,
    )


def compare_proportions(
    successes_1: int,
    trials_1: int,
    successes_2: int,
    trials_2: int,
    *,
    confidence: float = 0.95,
) -> ProportionComparison:
    """Compare two binomial samples. Sample 2 is the later window in a fix test.

    Both trial counts must be positive, and each success count must sit in
    ``0..trials``. The Fisher table is

        successes_2    trials_2 - successes_2
        successes_1    trials_1 - successes_1

    so ``pvalue_less`` is the lower tail for sample 2's rate.
    """
    k1 = require_count("successes_1", successes_1)
    n1 = require_count("trials_1", trials_1)
    k2 = require_count("successes_2", successes_2)
    n2 = require_count("trials_2", trials_2)
    if n1 < 1 or n2 < 1:
        raise StatsError("both samples need at least one trial")
    if k1 > n1 or k2 > n2:
        raise StatsError("successes cannot exceed trials")
    level = require_unit_interval("confidence", confidence, inclusive=False)
    p1 = k1 / n1
    p2 = k2 / n2
    z, less, greater, two = _two_proportion_z(k1, n1, k2, n2)
    low, high = newcombe_interval(k1, n1, k2, n2, confidence=level)
    # Row 1 is sample 2, so Fisher's "less" means sample 2 has the smaller rate.
    fisher = fisher_exact(k2, n2 - k2, k1, n1 - k1)
    return ProportionComparison(
        successes_1=k1,
        trials_1=n1,
        successes_2=k2,
        trials_2=n2,
        estimate_1=p1,
        estimate_2=p2,
        difference=p2 - p1,
        z=z,
        z_pvalue_less=less,
        z_pvalue_greater=greater,
        z_pvalue_two_sided=two,
        newcombe_low=low,
        newcombe_high=high,
        fisher=fisher,
        confidence=level,
    )


def newcombe_interval(
    successes_1: int,
    trials_1: int,
    successes_2: int,
    trials_2: int,
    *,
    confidence: float = 0.95,
) -> tuple[float, float]:
    """Newcombe's hybrid score interval for ``p2 - p1`` (method 10).

    Let ``(l1, u1)`` and ``(l2, u2)`` be the Wilson intervals and
    ``d = p2 - p1``. The interval is

        d - sqrt((p2 - l2)^2 + (u1 - p1)^2)
        d + sqrt((u2 - p2)^2 + (p1 - l1)^2)

    The first sample's upper bound widens the lower end of the difference,
    because uncertainty that sample 1 was higher is uncertainty that the
    drop was smaller.
    """
    k1 = require_count("successes_1", successes_1)
    n1 = require_count("trials_1", trials_1)
    k2 = require_count("successes_2", successes_2)
    n2 = require_count("trials_2", trials_2)
    if n1 < 1 or n2 < 1 or k1 > n1 or k2 > n2:
        raise StatsError("Newcombe interval needs two binomial samples")
    w1 = wilson_interval(k1, n1, confidence=confidence)
    w2 = wilson_interval(k2, n2, confidence=confidence)
    difference = w2.estimate - w1.estimate
    low = difference - math.sqrt((w2.estimate - w2.low) ** 2 + (w1.high - w1.estimate) ** 2)
    high = difference + math.sqrt((w2.high - w2.estimate) ** 2 + (w1.estimate - w1.low) ** 2)
    return low, high


def equal_sample_size(
    rate_1: float,
    rate_2: float,
    *,
    alpha: float = 0.05,
    power: float = 0.8,
) -> SampleSize:
    """Runs per window to detect ``rate_1`` versus ``rate_2`` at the given power.

    Two-sided, equal sample sizes, normal approximation. Returns an
    infinite ``per_group`` when the rates are equal: no finite sample
    distinguishes a rate from itself.
    """
    p1 = require_unit_interval("rate_1", rate_1, inclusive=True)
    p2 = require_unit_interval("rate_2", rate_2, inclusive=True)
    level = require_unit_interval("alpha", alpha, inclusive=False)
    target = require_unit_interval("power", power, inclusive=False)
    if target <= level:
        raise StatsError("power must be greater than alpha")
    warning = min(p1, p2, 1.0 - p1, 1.0 - p2) < 0.05
    if p1 == p2:
        return SampleSize(
            per_group=math.inf,
            alpha=level,
            power=target,
            rate_1=p1,
            rate_2=p2,
            approximation_warning=warning,
        )
    z_alpha = norm_ppf(1.0 - level / 2.0)
    z_power = norm_ppf(target)
    variance = p1 * (1.0 - p1) + p2 * (1.0 - p2)
    per_group = (z_alpha + z_power) ** 2 * variance / (p1 - p2) ** 2
    return SampleSize(
        per_group=per_group,
        alpha=level,
        power=target,
        rate_1=p1,
        rate_2=p2,
        approximation_warning=warning,
    )


def deviance_pvalue(deviance: float) -> float:
    """Naive chi-square(1) tail of a likelihood-ratio deviance.

    Binary segmentation searches many splits and then quotes the best one.
    This tail treats the split as if it had been chosen in advance, so it
    is too small. The segmentation decision uses the BIC penalty, not this
    number. It is reported so a large deviance is readable as "not a
    close call" without being mistaken for a corrected p-value.
    """
    if isinstance(deviance, bool) or not isinstance(deviance, (int, float)):
        raise StatsError("deviance must be a real number")
    statistic = float(deviance)
    if statistic < 0.0 or not math.isfinite(statistic):
        raise StatsError("deviance must be >= 0")
    return chi2_sf_1(statistic)


def _odds_ratio(a: int, b: int, c: int, d: int) -> float | None:
    numerator = a * d
    denominator = b * c
    if denominator == 0:
        if numerator == 0:
            return None
        return math.inf
    return numerator / denominator


def _fisher_rational(
    observed: int,
    population: int,
    marked: int,
    draws: int,
    lo: int,
    hi: int,
) -> tuple[float, float, float]:
    """Exact p-values as rationals, returned as floats at the boundary."""
    denominator = binom(population, draws)
    if denominator == 0:
        raise StatsError("fisher table has a zero denominator")
    observed_count = binom(marked, observed) * binom(population - marked, draws - observed)
    less = 0
    greater = 0
    two = 0
    for k in range(lo, hi + 1):
        count = binom(marked, k) * binom(population - marked, draws - k)
        if k <= observed:
            less += count
        if k >= observed:
            greater += count
        if count <= observed_count:
            two += count
    return (
        float(Fraction(less, denominator)),
        float(Fraction(greater, denominator)),
        float(Fraction(two, denominator)),
    )


def _fisher_log(
    observed: int,
    population: int,
    marked: int,
    draws: int,
    lo: int,
    hi: int,
) -> tuple[float, float, float]:
    """The same tails in log space. Used when the support is wide."""

    def log_p(k: int) -> float:
        return (
            log_binom(marked, k)
            + log_binom(population - marked, draws - k)
            - log_binom(population, draws)
        )

    # The hypergeometric is unimodal. An observed count that is a mode has
    # every other table at most as likely, so the two-sided p-value is 1.
    if _is_mode(observed, population, marked, draws, lo, hi):
        less = _log_tail(log_p, lo, observed)
        greater = _log_tail(log_p, observed, hi)
        return math.exp(less), math.exp(greater), 1.0
    log_obs = log_p(observed)
    less = math.exp(_log_tail(log_p, lo, observed))
    greater = math.exp(_log_tail(log_p, observed, hi))
    two = math.exp(_log_two_sided(log_p, lo, hi, log_obs))
    return min(1.0, less), min(1.0, greater), min(1.0, two)


def _is_mode(observed: int, population: int, marked: int, draws: int, lo: int, hi: int) -> bool:
    """True when ``observed`` is a mode of this hypergeometric.

    The probability ratio ``P(k+1) / P(k)`` is
    ``(marked - k) * (draws - k) / ((k + 1) * (population - marked - draws + k + 1))``.
    A local mode is the global mode because the ratio crosses 1 once.
    """
    if observed > lo:
        numerator = (marked - observed + 1) * (draws - observed + 1)
        denominator = observed * (population - marked - draws + observed)
        # P(observed) < P(observed - 1) means this count is not a mode.
        # A non-positive denominator is outside the support, so it is not
        # evidence against the observed count.
        if denominator > 0 and numerator < denominator:
            return False
    if observed < hi:
        numerator = (marked - observed) * (draws - observed)
        denominator = (observed + 1) * (population - marked - draws + observed + 1)
        if denominator > 0 and numerator > denominator:
            return False
    return True


def _log_tail(log_p: Callable[[int], float], start: int, end: int) -> float:
    return logsumexp([log_p(k) for k in range(start, end + 1)])


def _log_two_sided(
    log_p: Callable[[int], float],
    lo: int,
    hi: int,
    log_obs: float,
) -> float:
    """Sum both tails of probabilities that do not exceed the observed one.

    Walking inward from each end stops at the mode, where the probabilities
    become larger than the observed. The two walks do not meet when the
    observed value is off the mode; the mode itself is handled by the
    caller. A set guards against a tie on a flat ridge being counted twice.
    """
    seen: set[int] = set()
    chosen: list[float] = []
    k = lo
    while k <= hi:
        value = log_p(k)
        if value > log_obs + 1e-12:
            break
        seen.add(k)
        chosen.append(value)
        k += 1
    k = hi
    while k >= lo and k not in seen:
        value = log_p(k)
        if value > log_obs + 1e-12:
            break
        seen.add(k)
        chosen.append(value)
        k -= 1
    return logsumexp(chosen)


def _two_proportion_z(
    k1: int,
    n1: int,
    k2: int,
    n2: int,
) -> tuple[float, float, float, float]:
    """Pooled two-proportion z for ``p2 - p1``, and its three p-values."""
    p1 = k1 / n1
    p2 = k2 / n2
    pooled = (k1 + k2) / (n1 + n2)
    se2 = pooled * (1.0 - pooled) * (1.0 / n1 + 1.0 / n2)
    if se2 <= 0.0:
        # Both samples are all successes or all failures, so the rates match
        # and the null standard error is zero. There is nothing to test.
        return 0.0, 0.5, 0.5, 1.0
    z = (p2 - p1) / math.sqrt(se2)
    less = norm_cdf(z)
    greater = norm_sf(z)
    two = min(1.0, 2.0 * min(less, greater))
    return z, less, greater, two
