"""Normal, beta, and binomial primitives.

The normal cdf is ``math.erf``. Its inverse is bracketed and polished with
Halley's method, so a confidence level turns into a z score with no
coefficient table to mistranscribe. The regularized incomplete beta is the
beta cdf: a power series when ``b x`` is small, otherwise Lentz's
continued fraction, and the symmetry ``I_x(a, b) = 1 - I_{1-x}(b, a)`` so
the fraction is always evaluated on the cheaper side. The inverse is
Halley guarded by bisection. Wilson intervals need the normal quantile.
Beta credible intervals need the beta quantile. Nothing else in the stdlib
supplies the beta one.

The binomial coefficient is exact (Python integers) and also available as
a log via ``lgamma``, which is what the hypergeometric tail uses when the
table is too wide for an exact rational sum.
"""

from __future__ import annotations

import math

from .errors import StatsError

_LN2PI = math.log(2.0 * math.pi)
# Below this, Halley on the normal cdf is pointless: the density underflows
# and the bracket search already has the root.
_NORMAL_HALLEY_LIMIT = 8.0


def logsumexp(values: list[float]) -> float:
    """log(sum(exp(v))) for a list, or ``-inf`` when ``values`` is empty."""
    if not values:
        return -math.inf
    peak = max(values)
    if not math.isfinite(peak):
        return peak
    shifted = 0.0
    for value in values:
        shifted += math.exp(value - peak)
    return peak + math.log(shifted)


def norm_pdf(x: float) -> float:
    """Standard normal density."""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def norm_cdf(x: float) -> float:
    """Standard normal cdf, via ``erf``."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_sf(x: float) -> float:
    """Standard normal survival function, via ``erfc`` so the far tail stays accurate."""
    return 0.5 * math.erfc(x / math.sqrt(2.0))


def norm_ppf(p: float) -> float:
    """Standard normal quantile.

    ``p`` has to sit in (0, 1). The search starts at 0 and walks outward
    until the cdf brackets ``p``, then bisects, then takes Halley steps
    while the density is representable. Two steps of Halley from a
    bisection start invert ``norm_cdf`` to about ``1e-12``.
    """
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        raise StatsError("probability must be a real number")
    probability = float(p)
    if not math.isfinite(probability) or not 0.0 < probability < 1.0:
        raise StatsError("probability must be between 0 and 1, exclusive")
    if probability == 0.5:
        return 0.0
    lo, hi = _normal_bracket(probability)
    for _ in range(20):
        mid = 0.5 * (lo + hi)
        if norm_cdf(mid) < probability:
            lo = mid
        else:
            hi = mid
    guess = 0.5 * (lo + hi)
    for _ in range(8):
        error = norm_cdf(guess) - probability
        # Stop once the cdf matches. A further step is rounding noise, and
        # the bracket built from earlier guesses can exclude that noise and
        # pull a correct root back off the answer.
        if abs(error) < 1e-14:
            return guess
        if abs(guess) > _NORMAL_HALLEY_LIMIT:
            break
        density = norm_pdf(guess)
        if density == 0.0 or not math.isfinite(density):
            break
        # f = cdf - p, f' = pdf, f'' = -x pdf. Halley's step is
        # f / (f' - f f'' / (2 f')) = error / (pdf + 0.5 * error * x).
        denom = density + 0.5 * error * guess
        if denom == 0.0 or not math.isfinite(denom):
            break
        step = error / denom
        if abs(step) < 1e-14:
            return guess
        updated = guess - step
        if not lo < updated < hi or not math.isfinite(updated):
            updated = 0.5 * (lo + hi)
        if updated < guess:
            hi = guess
        else:
            lo = guess
        guess = updated
    return guess


def _normal_bracket(probability: float) -> tuple[float, float]:
    lo = -1.0
    hi = 1.0
    # Φ(-40) underflows to 0. A probability smaller than that has no
    # finite float quantile that the cdf can distinguish from 0.
    for _ in range(60):
        if norm_cdf(lo) <= probability:
            break
        lo *= 1.5
    else:
        raise StatsError("probability is too small for the normal quantile")
    for _ in range(60):
        if norm_cdf(hi) >= probability:
            break
        hi *= 1.5
    else:
        raise StatsError("probability is too large for the normal quantile")
    return lo, hi


def chi2_sf_1(x: float) -> float:
    """Survival function of chi-square with one degree of freedom.

    A chi-square with one degree of freedom is a squared standard normal,
    so ``P(Z^2 > x) = erfc(sqrt(x / 2))``. Binary segmentation reports this
    as a naive tail probability of the likelihood-ratio statistic. It does
    not account for the search over split points.
    """
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise StatsError("chi-square statistic must be a real number")
    statistic = float(x)
    if not math.isfinite(statistic):
        raise StatsError("chi-square statistic must be finite")
    if statistic <= 0.0:
        return 1.0
    return math.erfc(math.sqrt(statistic / 2.0))


def log_binom(n: int, k: int) -> float:
    """log(C(n, k)), or ``-inf`` when ``k`` is outside ``0..n``."""
    if k < 0 or k > n:
        return -math.inf
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def binom(n: int, k: int) -> int:
    """Exact binomial coefficient. The result is a Python int, not a float."""
    if k < 0 or k > n:
        return 0
    k = min(k, n - k)
    value = 1
    for i in range(1, k + 1):
        value = value * (n - k + i) // i
    return value


def log_beta(a: float, b: float) -> float:
    """log(B(a, b))."""
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def log_beta_pdf(a: float, b: float, x: float) -> float:
    """Log density of Beta(a, b) at ``x``. ``x`` must be in (0, 1)."""
    return (a - 1.0) * math.log(x) + (b - 1.0) * math.log1p(-x) - log_beta(a, b)


def log_beta_binom_pmf(k: int, n: int, alpha: float, beta: float) -> float:
    """Log pmf of the beta-binomial: ``k`` successes in ``n`` trials.

    The predictive distribution of a binomial likelihood with a Beta prior.
    Summing ``exp`` of this over ``k = 0..n`` is 1, which is how the tests
    check it. ``n`` may be large; the implementation is ``lgamma``, not a
    product that overflows.
    """
    if n < 0 or k < 0 or k > n:
        return -math.inf
    if alpha <= 0.0 or beta <= 0.0:
        raise StatsError("beta-binomial parameters must be positive")
    return (
        log_binom(n, k)
        + math.lgamma(alpha + k)
        + math.lgamma(beta + (n - k))
        - math.lgamma(alpha + beta + n)
        - log_beta(alpha, beta)
    )


def betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta ``I_x(a, b)``, the Beta(a, b) cdf.

    ``a`` and ``b`` must be positive. ``x`` outside [0, 1] is rejected
    rather than clamped, because a caller that passed it has already lost
    track of a probability.
    """
    _require_beta_shape(a, b)
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise StatsError("beta cdf input must be a real number")
    position = float(x)
    if not math.isfinite(position) or not 0.0 <= position <= 1.0:
        raise StatsError("beta cdf input must be between 0 and 1")
    if position == 0.0:
        return 0.0
    if position == 1.0:
        return 1.0
    # Evaluate on the side where x is at most the mean-ish split. The
    # continued fraction converges much faster there, and the identity
    # I_x(a, b) = 1 - I_{1-x}(b, a) makes that free.
    if position > (a + 1.0) / (a + b + 2.0):
        result = 1.0 - _betainc_unswapped(b, a, 1.0 - position)
    else:
        result = _betainc_unswapped(a, b, position)
    if result < 0.0:
        return 0.0
    if result > 1.0:
        return 1.0
    return result


def betaincinv(a: float, b: float, p: float) -> float:
    """Inverse of :func:`betainc`. The Beta(a, b) quantile of ``p``.

    Halley's method, and a bisection step whenever Halley would leave the
    bracket. The bracket starts from the small-x approximation
    ``I_x ≈ x^a / (a B(a, b))``, which is the right scale for the skewed
    posteriors a rare flake rate produces. Endpoints return 0 and 1.
    """
    _require_beta_shape(a, b)
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        raise StatsError("beta quantile must be a real number")
    probability = float(p)
    if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
        raise StatsError("beta quantile must be between 0 and 1")
    if probability == 0.0:
        return 0.0
    if probability == 1.0:
        return 1.0
    lo = 0.0
    hi = 1.0
    guess = _beta_quantile_guess(a, b, probability)
    for _ in range(80):
        cdf = betainc(a, b, guess)
        if abs(cdf - probability) <= 1e-14:
            return guess
        density = _beta_density(a, b, guess)
        step_ok = False
        updated = guess
        if density > 0.0 and math.isfinite(density):
            slope = (a - 1.0) / guess - (b - 1.0) / (1.0 - guess)
            error = cdf - probability
            denom = density - 0.5 * error * slope
            if denom != 0.0 and math.isfinite(denom):
                candidate = guess - error / denom
                if lo < candidate < hi and math.isfinite(candidate):
                    updated = candidate
                    step_ok = True
        if not step_ok:
            updated = _beta_bisect(lo, hi, guess)
        if cdf > probability:
            hi = guess
        else:
            lo = guess
        if updated <= lo or updated >= hi:
            updated = _beta_bisect(lo, hi, guess)
        guess = updated
        if hi - lo <= 1e-15 * max(1.0, hi):
            return guess
    return guess


def _require_beta_shape(a: float, b: float) -> None:
    if isinstance(a, bool) or isinstance(b, bool):
        raise StatsError("beta parameters must be positive")
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        raise StatsError("beta parameters must be positive")
    if not math.isfinite(a) or not math.isfinite(b) or a <= 0.0 or b <= 0.0:
        raise StatsError("beta parameters must be positive")


def _betainc_unswapped(a: float, b: float, x: float) -> float:
    """``I_x(a, b)`` when ``x`` is already on the cheap side of the symmetry split."""
    # Cephes uses the power series when b*x is at most 1. Past that the
    # terms grow before they shrink and the continued fraction is stabler.
    if b * x <= 1.0 and x <= 0.95:
        return _beta_series(a, b, x)
    log_front = a * math.log(x) + b * math.log1p(-x) - math.log(a) - log_beta(a, b)
    if log_front < -745.0:
        return 0.0
    return math.exp(log_front) * _beta_continued_fraction(a, b, x)


def _beta_series(a: float, b: float, x: float) -> float:
    """Power series from expanding ``(1 - t)^{b - 1}`` inside the integral.

    ``B_x(a, b) = sum_n (1 - b)_n / n! * x^{a + n} / (a + n)``. Dividing by
    ``B(a, b)`` is the regularized value. The recurrence multiplies the
    previous term by ``(n + 1 - b) x (a + n) / ((n + 1) (a + n + 1))``.
    """
    log_pref = a * math.log(x) + math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    if log_pref < -745.0:
        return 0.0
    term = 1.0 / a
    total = term
    for n in range(500):
        ratio = (n + 1.0 - b) * x / (n + 1.0) * (a + n) / (a + n + 1.0)
        term *= ratio
        total += term
        if abs(term) <= abs(total) * 1e-16:
            break
    else:
        # Did not settle. The continued fraction is the fallback, not a
        # second opinion we average with.
        log_front = log_pref - math.log(a) + b * math.log1p(-x)
        if log_front < -745.0:
            return 0.0
        return math.exp(log_front) * _beta_continued_fraction(a, b, x)
    return math.exp(log_pref) * total


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    """Lentz's algorithm for the incomplete-beta continued fraction.

    The fraction is the one in Numerical Recipes: even terms
    ``m (b - m) x / ((a + 2m - 1) (a + 2m))`` and odd terms
    ``-(a + m) (a + b + m) x / ((a + 2m) (a + 2m + 1))``. Modified Lentz
    keeps the recurrence from dividing by zero. 200 iterations is past
    the point where a representable double stops changing.
    """
    max_iter = 200
    eps = 1e-14
    tiny = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            return h
    raise StatsError("incomplete beta continued fraction did not converge")


def _beta_density(a: float, b: float, x: float) -> float:
    log_density = log_beta_pdf(a, b, x)
    if log_density < -745.0 or log_density > 700.0:
        return 0.0
    return math.exp(log_density)


def _beta_quantile_guess(a: float, b: float, p: float) -> float:
    """A starting point on the right scale. Not required to be accurate."""
    if p <= 0.5:
        # First term of the series: I_x ≈ x^a / (a B(a, b)) when x is small
        # and (1 - x)^b ≈ 1. Solving for x gives the order of magnitude.
        log_x = (math.log(p) + math.log(a) + log_beta(a, b)) / a
        if log_x < -700.0:
            return 1e-300
        return min(0.5, max(1e-300, math.exp(log_x)))
    mirror = _beta_quantile_guess(b, a, 1.0 - p)
    return min(1.0 - 1e-16, max(0.5, 1.0 - mirror))


def _beta_bisect(lo: float, hi: float, current: float) -> float:
    """Next guess inside ``(lo, hi)``. Geometric while the root is still near 0."""
    if lo == 0.0:
        return current * 0.5 if current < hi else hi * 0.5
    return 0.5 * (lo + hi)
