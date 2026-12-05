"""Wilson and beta-binomial intervals for a binomial rate.

The point estimate ``k / n`` is a bad summary of a flake rate. Five flakes
in a thousand runs and five flakes in thirty runs are the same 0.5 per
hundred only until you ask how sure you are. Wilson's interval is the
interval whose coverage stays close to the nominal level for every true
rate, including the rates near zero that this corpus actually has. The
beta interval is the posterior credible interval under :class:`Prior`.

Both are for ``k`` runs that showed the signature out of ``n`` workflow
runs. ``k`` may be fractional when the counts have been decay-weighted.
Wilson's formula needs a real ``k`` in ``[0, n]`` too; the algebra does
not require ``k`` to be an integer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .errors import StatsError
from .prior import Prior
from .special import betaincinv, norm_ppf
from .validate import require_real, require_unit_interval


@dataclass(frozen=True, slots=True)
class WilsonInterval:
    """Wilson score interval.

    ``estimate`` is ``k / n``. ``center`` is the shrunk center of the
    interval, ``(estimate + z^2 / (2n)) / (1 + z^2 / n)``, which is not
    the same number. Near zero the center sits above the estimate: that
    is the shrinkage, not a second estimate of the rate.
    """

    low: float
    high: float
    center: float
    estimate: float
    successes: float
    trials: float
    confidence: float


@dataclass(frozen=True, slots=True)
class BetaInterval:
    """Equal-tailed credible interval and the highest-posterior-density interval.

    ``low`` and ``high`` are the equal-tailed bounds: the posterior puts
    ``(1 - confidence) / 2`` in each tail. For a skewed posterior that
    interval is wider than the highest-density interval of the same
    probability, and it can include rates the posterior barely visits.
    ``hpd_low`` and ``hpd_high`` are the shortest interval. When the
    density decreases from 0 (the usual shape after a rare-event prior
    and few successes) the shortest interval starts at 0 and
    ``hpd_kind`` is ``"lower-tail"``. ``"upper-tail"`` is the mirror.
    ``"shortest"`` is an interior mode. ``"u-shaped"`` means both
    parameters are below 1, the density is unbounded at both ends, and
    the reported HPD falls back to the equal-tailed interval because a
    single interval is the wrong shape.
    """

    low: float
    high: float
    mean: float
    hpd_low: float
    hpd_high: float
    hpd_kind: str
    alpha: float
    beta: float
    successes: float
    trials: float
    confidence: float


def wilson_interval(
    successes: float,
    trials: float,
    *,
    confidence: float = 0.95,
) -> WilsonInterval:
    """Wilson score interval for ``successes`` events in ``trials`` trials.

    With ``z`` the standard-normal quantile of ``1 - (1 - confidence) / 2``:

        center = (p + z^2 / (2n)) / (1 + z^2 / n)
        half   = z * sqrt(p (1 - p) / n + z^2 / (4 n^2)) / (1 + z^2 / n)

    where ``p = successes / trials``. At ``successes = 0`` the lower bound
    is 0 and the upper bound is ``z^2 / (n + z^2)``. At ``successes = n``
    the ends swap around 1. ``trials`` must be positive.
    """
    k, n, level = _proportion_inputs(successes, trials, confidence)
    z = norm_ppf(1.0 - (1.0 - level) / 2.0)
    z2 = z * z
    estimate = k / n
    denom = 1.0 + z2 / n
    center = (estimate + z2 / (2.0 * n)) / denom
    margin = z * math.sqrt(estimate * (1.0 - estimate) / n + z2 / (4.0 * n * n)) / denom
    low = center - margin
    high = center + margin
    # The closed forms are exactly 0 and 1. Float subtraction leaves a
    # speck outside the unit interval; the bound is the unit interval.
    if k == 0.0:
        low = 0.0
    if k == n:
        high = 1.0
    low = min(1.0, max(0.0, low))
    high = min(1.0, max(0.0, high))
    return WilsonInterval(
        low=low,
        high=high,
        center=center,
        estimate=estimate,
        successes=k,
        trials=n,
        confidence=level,
    )


def beta_interval(
    successes: float,
    trials: float,
    *,
    prior: Prior | None = None,
    confidence: float = 0.95,
) -> BetaInterval:
    """Equal-tailed and highest-density intervals for a beta posterior.

    The posterior is ``Beta(prior.alpha + successes, prior.beta + trials
    - successes)``. ``trials`` may be zero, in which case the interval is
    the prior's. ``successes`` may be fractional: exponential decay produces
    fractional counts, and the beta integral does not require integers.
    """
    k = require_real("successes", successes)
    n = require_real("trials", trials)
    if k < 0.0 or n < 0.0 or k > n + 1e-9:
        raise StatsError(f"beta interval has {k} successes in {n} trials")
    level = require_unit_interval("confidence", confidence, inclusive=False)
    chosen = prior if prior is not None else Prior()
    alpha = chosen.alpha + k
    beta = chosen.beta + (n - k)
    if alpha <= 0.0 or beta <= 0.0:
        raise StatsError("beta posterior parameters must be positive")
    tail = (1.0 - level) / 2.0
    low = betaincinv(alpha, beta, tail)
    high = betaincinv(alpha, beta, 1.0 - tail)
    mean = alpha / (alpha + beta)
    hpd_low, hpd_high, kind = _hpd(alpha, beta, level, low, high)
    return BetaInterval(
        low=low,
        high=high,
        mean=mean,
        hpd_low=hpd_low,
        hpd_high=hpd_high,
        hpd_kind=kind,
        alpha=alpha,
        beta=beta,
        successes=k,
        trials=n,
        confidence=level,
    )


def _proportion_inputs(
    successes: float,
    trials: float,
    confidence: float,
) -> tuple[float, float, float]:
    k = require_real("successes", successes)
    n = require_real("trials", trials)
    if n <= 0.0:
        raise StatsError("Wilson interval needs at least one trial")
    if k < 0.0 or k > n + 1e-9:
        raise StatsError(f"Wilson interval has {k} successes in {n} trials")
    level = require_unit_interval("confidence", confidence, inclusive=False)
    return k, n, level


def _hpd(
    alpha: float,
    beta: float,
    confidence: float,
    equal_low: float,
    equal_high: float,
) -> tuple[float, float, str]:
    """Shortest posterior interval of mass ``confidence``."""
    if alpha < 1.0 and beta < 1.0:
        return equal_low, equal_high, "u-shaped"
    if alpha < 1.0 <= beta:
        # Density decreases from 0, so the shortest interval is the lower tail.
        return 0.0, betaincinv(alpha, beta, confidence), "lower-tail"
    if beta < 1.0 <= alpha:
        return betaincinv(alpha, beta, 1.0 - confidence), 1.0, "upper-tail"
    low, high = _shortest_interval(alpha, beta, confidence)
    return low, high, "shortest"


def _shortest_interval(alpha: float, beta: float, confidence: float) -> tuple[float, float]:
    """Shortest interval for a unimodal interior beta density.

    The width of a fixed-mass interval, as a function of how much tail is
    left on the left, is unimodal. Ternary search finds that split. For a
    symmetric posterior the split is half the leftover tail and the result
    matches the equal-tailed interval.
    """
    leftover = 1.0 - confidence
    lo = 0.0
    hi = leftover

    def ends(left: float) -> tuple[float, float, float]:
        right = left + confidence
        low = 0.0 if left <= 0.0 else betaincinv(alpha, beta, left)
        high = 1.0 if right >= 1.0 else betaincinv(alpha, beta, right)
        return high - low, low, high

    for _ in range(40):
        span = hi - lo
        if span < 1e-8 * max(leftover, 1e-6):
            break
        left_third = lo + span / 3.0
        right_third = hi - span / 3.0
        if ends(left_third)[0] < ends(right_third)[0]:
            hi = right_third
        else:
            lo = left_third
    _width, low, high = ends(0.5 * (lo + hi))
    return low, high
