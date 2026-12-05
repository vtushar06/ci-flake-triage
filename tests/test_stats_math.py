"""Known values for the normal, beta, Wilson, Fisher, and score formulas.

The oracles are closed forms, the binomial sum, and one published table.
A second copy of the same float code would not catch a shared mistake, so
the comparisons below are the algebra with the parameters plugged in.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from fractions import Fraction
from statistics import NormalDist

import pytest
from flaketriage.stats.errors import StatsError
from flaketriage.stats.hypothesis import (
    compare_proportions,
    deviance_pvalue,
    equal_sample_size,
    fisher_exact,
    newcombe_interval,
)
from flaketriage.stats.intervals import beta_interval, wilson_interval
from flaketriage.stats.prior import Prior
from flaketriage.stats.score import decay_weight, weighted_rate
from flaketriage.stats.special import (
    betainc,
    betaincinv,
    binom,
    chi2_sf_1,
    log_beta_binom_pmf,
    log_beta_pdf,
    logsumexp,
    norm_cdf,
    norm_ppf,
    norm_sf,
)

_Z95 = 1.959963984540054


def test_normal_quantile_matches_the_published_95_percent_point() -> None:
    z = norm_ppf(0.975)
    assert z == pytest.approx(_Z95, abs=1e-12)
    assert norm_cdf(z) == pytest.approx(0.975, abs=1e-12)
    assert norm_cdf(1.0) == pytest.approx(0.8413447460685429, abs=1e-15)
    assert norm_ppf(0.5) == 0.0
    assert norm_sf(0.0) == pytest.approx(0.5)


def test_normal_quantile_inverts_the_cdf_and_the_stdlib() -> None:
    oracle = NormalDist()
    for thousandths in range(1, 1000):
        probability = thousandths / 1000
        found = norm_ppf(probability)
        assert found == pytest.approx(oracle.inv_cdf(probability), abs=1e-9)
        assert norm_cdf(found) == pytest.approx(probability, abs=1e-9)


def test_normal_quantile_rejects_endpoints_and_non_numbers() -> None:
    for bad in (0.0, 1.0, -0.1, 1.1, math.nan, True):
        with pytest.raises(StatsError):
            norm_ppf(bad)  # type: ignore[arg-type]


def test_chi_square_one_df_is_a_squared_normal() -> None:
    # P(Z^2 > x) = erfc(sqrt(x / 2)). x = z_95^2 is the 95% point.
    point = _Z95 * _Z95
    assert chi2_sf_1(point) == pytest.approx(0.05, abs=1e-9)
    assert chi2_sf_1(0.0) == 1.0
    assert chi2_sf_1(-1.0) == 1.0
    with pytest.raises(StatsError):
        chi2_sf_1(math.inf)


def test_logsumexp_matches_a_shifted_sum() -> None:
    assert logsumexp([]) == -math.inf
    assert logsumexp([0.0, 0.0]) == pytest.approx(math.log(2.0))
    assert logsumexp([-1000.0, -1000.0]) == pytest.approx(-1000.0 + math.log(2.0))


def test_binomial_coefficient_is_exact() -> None:
    assert binom(16, 9) == 11440
    assert binom(5, 0) == 1
    assert binom(5, 6) == 0
    assert binom(10, 2) == 45


def test_incomplete_beta_matches_polynomials_and_the_arcsine_law() -> None:
    # I_x(2, 2) = 3x^2 - 2x^3. I_x(1, 1) = x.
    for x in (0.0, 0.2, 0.5, 0.8, 1.0):
        assert betainc(2, 2, x) == pytest.approx(3 * x * x - 2 * x * x * x, abs=1e-12)
        assert betainc(1, 1, x) == pytest.approx(x, abs=1e-12)
    # I_x(1/2, 1/2) = (2/pi) arcsin(sqrt(x)). At 1/4 that is 1/3.
    assert betainc(0.5, 0.5, 0.25) == pytest.approx(1.0 / 3.0, abs=1e-12)
    assert betainc(0.5, 0.5, 0.5) == pytest.approx(0.5, abs=1e-12)
    for shape in (0.5, 1.0, 2.0, 10.0, 50.0):
        assert betainc(shape, shape, 0.5) == pytest.approx(0.5, abs=1e-9)


def test_incomplete_beta_continued_fraction_matches_an_integer_integral() -> None:
    # B_x(8, 3) = ∫ t^7 (1-t)^2 dt = t^8/8 - 2 t^9/9 + t^10/10.
    # B(8, 3) = 7! 2! / 10! = 1/360. x=0.4 is on the continued-fraction side.
    x = 0.4
    incomplete = x**8 / 8 - 2 * x**9 / 9 + x**10 / 10
    assert betainc(8, 3, x) == pytest.approx(incomplete * 360, abs=1e-12)
    # x=0.2, a=5, b=3 is on the series side. B(5, 3) = 4! 2! / 7! = 1/105.
    x = 0.2
    incomplete = x**5 / 5 - x**6 / 3 + x**7 / 7
    assert betainc(5, 3, x) == pytest.approx(incomplete * 105, abs=1e-12)


def test_incomplete_beta_symmetry_and_the_binomial_sum() -> None:
    assert betainc(2.5, 4.5, 0.3) + betainc(4.5, 2.5, 0.7) == pytest.approx(1.0, abs=1e-12)
    # sum_{j=k}^{n} C(n, j) p^j (1-p)^{n-j} = I_p(k, n-k+1)
    n, k, p = 10, 4, 0.3
    total = 0.0
    for j in range(k, n + 1):
        total += binom(n, j) * p**j * (1 - p) ** (n - j)
    assert betainc(k, n - k + 1, p) == pytest.approx(total, abs=1e-12)


def test_beta_quantile_inverts_the_cdf_including_a_rare_event_shape() -> None:
    for a in (0.5, 1.0, 2.0, 5.0, 20.0):
        for b in (0.5, 1.0, 2.0, 5.0, 20.0):
            for probability in (0.001, 0.05, 0.5, 0.95, 0.999):
                found = betaincinv(a, b, probability)
                assert betainc(a, b, found) == pytest.approx(probability, abs=1e-8)
    found = betaincinv(0.1, 200.0, 0.05)
    assert betainc(0.1, 200.0, found) == pytest.approx(0.05, abs=1e-8)
    assert betaincinv(2, 2, 0.0) == 0.0
    assert betaincinv(2, 2, 1.0) == 1.0


def test_beta_functions_reject_bad_shapes_and_positions() -> None:
    with pytest.raises(StatsError):
        betainc(0.0, 1.0, 0.5)
    with pytest.raises(StatsError):
        betainc(1.0, 1.0, 1.5)
    with pytest.raises(StatsError):
        betaincinv(-1.0, 1.0, 0.5)
    with pytest.raises(StatsError):
        betaincinv(1.0, 1.0, 2.0)
    with pytest.raises(StatsError):
        log_beta_binom_pmf(0, 1, 0.0, 1.0)


def test_beta_binomial_pmf_sums_to_one() -> None:
    for alpha, beta, trials in ((0.5, 0.5, 10), (0.1, 9.9, 8), (2.0, 5.0, 5)):
        total = sum(math.exp(log_beta_binom_pmf(k, trials, alpha, beta)) for k in range(trials + 1))
        assert total == pytest.approx(1.0, abs=1e-9)
    assert log_beta_binom_pmf(-1, 5, 1.0, 1.0) == -math.inf


def test_wilson_closed_forms_at_zero_and_at_one_and_symmetry() -> None:
    z2 = _Z95 * _Z95
    empty = wilson_interval(0, 10)
    assert empty.low == 0.0
    assert empty.high == pytest.approx(z2 / (10 + z2), abs=1e-12)
    assert empty.estimate == 0.0
    full = wilson_interval(10, 10)
    assert full.high == 1.0
    assert full.low == pytest.approx(10 / (10 + z2), abs=1e-12)
    left = wilson_interval(3, 20)
    right = wilson_interval(17, 20)
    assert left.low == pytest.approx(1.0 - right.high, abs=1e-12)
    assert left.high == pytest.approx(1.0 - right.low, abs=1e-12)
    # 520/1000. The center is near 0.52 and the 95% ends are near 0.49 and 0.55.
    common = wilson_interval(520, 1000)
    assert common.low == pytest.approx(0.4890177, abs=1e-6)
    assert common.high == pytest.approx(0.5508292, abs=1e-6)
    assert common.low < common.estimate < common.high


def test_wilson_rejects_an_empty_sample_and_a_count_past_the_trials() -> None:
    with pytest.raises(StatsError):
        wilson_interval(0, 0)
    with pytest.raises(StatsError):
        wilson_interval(5, 4)
    with pytest.raises(StatsError):
        wilson_interval(1, 10, confidence=1.0)


def test_wilson_interval_covers_a_known_rate_at_about_the_nominal_level() -> None:
    # Average, over the binomial probabilities, of whether 0.2 sits in the
    # 95% interval for n=30. Wilson's coverage stays near the nominal level.
    n, p = 30, 0.2
    covered = 0.0
    for k in range(n + 1):
        mass = binom(n, k) * p**k * (1 - p) ** (n - k)
        interval = wilson_interval(k, n)
        if interval.low <= p <= interval.high:
            covered += mass
    assert covered >= 0.93


def test_beta_interval_shapes() -> None:
    symmetric = beta_interval(5, 10, prior=Prior.uniform(), confidence=0.9)
    # Uniform prior plus 5/10 is Beta(6, 6). The mean is 0.5 and the HPD
    # of a symmetric unimodal density matches the equal-tailed interval.
    assert symmetric.mean == pytest.approx(0.5)
    assert symmetric.hpd_kind == "shortest"
    assert symmetric.hpd_low == pytest.approx(symmetric.low, abs=1e-4)
    assert symmetric.hpd_high == pytest.approx(symmetric.high, abs=1e-4)
    lower = beta_interval(0, 8, prior=Prior.jeffreys())
    assert lower.hpd_kind == "lower-tail"
    assert lower.hpd_low == 0.0
    upper = beta_interval(8, 8, prior=Prior.jeffreys())
    # Beta(8.5, 0.5): density increases toward 1.
    assert upper.alpha > 1.0 and upper.beta < 1.0
    assert upper.hpd_kind == "upper-tail"
    assert upper.hpd_high == 1.0
    u_shape = beta_interval(0, 0, prior=Prior.jeffreys())
    assert u_shape.hpd_kind == "u-shaped"
    skewed = beta_interval(8, 48, prior=Prior.uniform(), confidence=0.95)
    assert skewed.hpd_kind == "shortest"
    assert skewed.hpd_high - skewed.hpd_low <= skewed.high - skewed.low + 1e-8
    low_density = math.exp(log_beta_pdf(skewed.alpha, skewed.beta, skewed.hpd_low))
    high_density = math.exp(log_beta_pdf(skewed.alpha, skewed.beta, skewed.hpd_high))
    assert low_density == pytest.approx(high_density, rel=0.05)


def test_fisher_exact_matches_the_hand_counted_table() -> None:
    # [[8, 2], [1, 5]]. Margins give C(16, 9) = 11440.
    # Two-sided mass is the tables no more likely than k=8: 120+270+10 = 400.
    # The greater tail is k>=8: 270+10 = 280.
    result = fisher_exact(8, 2, 1, 5)
    assert result.method == "rational"
    assert result.odds_ratio == 20.0
    assert result.pvalue_two_sided == float(Fraction(400, 11440))
    assert result.pvalue_greater == float(Fraction(280, 11440))
    assert result.pvalue_less == float(Fraction(11430, 11440))


def test_fisher_exact_on_a_balanced_table_is_one_and_a_wide_table_uses_logs() -> None:
    balanced = fisher_exact(1, 1, 1, 1)
    assert balanced.pvalue_two_sided == 1.0
    wide = fisher_exact(2000, 2000, 2000, 2000)
    assert wide.method == "log-gamma"
    assert wide.pvalue_two_sided == 1.0
    extreme = fisher_exact(5, 0, 0, 5)
    assert extreme.pvalue_greater < 0.01
    assert extreme.odds_ratio == math.inf
    # 0*0 / (5*5) is zero, not undefined. Undefined is 0/0.
    zero_odds = fisher_exact(0, 5, 5, 0)
    assert zero_odds.odds_ratio == 0.0
    both_zero = fisher_exact(0, 0, 0, 0)
    assert both_zero.odds_ratio is None
    # Wide, and not a mode, so the log-gamma two-sided tail is actually walked.
    off_mode = fisher_exact(10, 3000, 3000, 10)
    assert off_mode.method == "log-gamma"
    # The lower tail is far smaller than a float. The upper tail is the rest.
    assert off_mode.pvalue_less == 0.0
    assert off_mode.pvalue_greater == pytest.approx(1.0)
    with pytest.raises(StatsError):
        fisher_exact(-1, 1, 1, 1)


def test_two_proportion_z_matches_a_hand_simplified_case() -> None:
    # 30/100 versus 10/100. Pooled p=0.2, se=sqrt(0.0032), z=-5/sqrt(2).
    result = compare_proportions(30, 100, 10, 100)
    assert result.z == pytest.approx(-(5 / math.sqrt(2)), abs=1e-12)
    assert result.z_pvalue_less == pytest.approx(0.5 * math.erfc(2.5), abs=1e-12)
    assert result.difference == pytest.approx(-0.2)
    assert result.fisher.pvalue_less < 0.01
    low, high = newcombe_interval(0, 10, 0, 10)
    upper = wilson_interval(0, 10).high
    assert low == pytest.approx(-upper, abs=1e-12)
    assert high == pytest.approx(upper, abs=1e-12)
    same = compare_proportions(0, 10, 0, 10)
    assert same.z == 0.0
    assert same.z_pvalue_two_sided == 1.0
    with pytest.raises(StatsError):
        compare_proportions(0, 0, 1, 1)


def test_sample_size_formula_and_the_equal_rate_case() -> None:
    # n = (z_975 + z_80)^2 * 0.25 / 0.01 for 0.2 versus 0.1.
    z = norm_ppf(0.975) + norm_ppf(0.8)
    expected = z * z * 0.25 / 0.01
    found = equal_sample_size(0.2, 0.1)
    assert found.per_group == pytest.approx(expected, rel=1e-12)
    assert found.approximation_warning is False
    rare = equal_sample_size(0.01, 0.0)
    assert rare.approximation_warning is True
    assert equal_sample_size(0.2, 0.2).per_group == math.inf
    with pytest.raises(StatsError):
        equal_sample_size(0.2, 0.1, alpha=0.9, power=0.5)
    assert deviance_pvalue(0.0) == 1.0
    with pytest.raises(StatsError):
        deviance_pvalue(-1.0)


def test_decay_weight_halves_at_the_half_life_and_the_score_shrinks_with_age() -> None:
    assert decay_weight(0, 14) == 1.0
    assert decay_weight(14, 14) == pytest.approx(0.5)
    assert decay_weight(28, 14) == pytest.approx(0.25)
    as_of = date(2026, 8, 20)
    recent = weighted_rate([(as_of, 5, 10)], as_of=as_of, half_life_days=14, prior=Prior())
    older = weighted_rate(
        [(as_of - timedelta(days=14), 5, 10)],
        as_of=as_of,
        half_life_days=14,
        prior=Prior(),
    )
    # Same counts, half the weight: the older score is pulled toward the
    # prior, which is far below 0.5.
    assert recent.score > older.score
    assert recent.k_eff == pytest.approx(5.0)
    assert older.k_eff == pytest.approx(2.5)
    assert recent.recent_share == pytest.approx(1.0)
    quiet = weighted_rate(
        [(as_of - timedelta(days=i), 0, 10) for i in range(30)],
        as_of=as_of,
        half_life_days=14,
        prior=Prior(),
    )
    burst = weighted_rate(
        [(as_of - timedelta(days=i), 1 if i == 0 else 0, 10) for i in range(30)],
        as_of=as_of,
        half_life_days=14,
        prior=Prior(),
    )
    assert burst.score > quiet.score
    with pytest.raises(StatsError):
        decay_weight(-1, 14)
    with pytest.raises(StatsError):
        weighted_rate([(as_of + timedelta(days=1), 0, 1)], as_of=as_of, half_life_days=14)
    with pytest.raises(StatsError):
        weighted_rate([(as_of, 2, 1)], as_of=as_of, half_life_days=14)


def test_prior_parameterisations() -> None:
    default = Prior()
    assert default.alpha == pytest.approx(0.1)
    assert default.beta == pytest.approx(9.9)
    assert Prior.jeffreys().alpha == pytest.approx(0.5)
    assert Prior.uniform().alpha == pytest.approx(1.0)
    with pytest.raises(StatsError):
        Prior(0.0, 10)
    with pytest.raises(StatsError):
        Prior(0.5, 0)
