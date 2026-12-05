"""The shared argument checks in flaketriage.stats.validate."""

from __future__ import annotations

import math
from datetime import date, datetime

import pytest
from flaketriage.stats.errors import StatsError
from flaketriage.stats.validate import (
    require_count,
    require_day,
    require_positive,
    require_real,
    require_trials,
    require_unit_interval,
)


@pytest.mark.parametrize("value", [0, 1, 250])
def test_require_count_accepts_whole_numbers(value: int) -> None:
    assert require_count("n", value) == value


@pytest.mark.parametrize("value", [True, False, -1, 1.0, "3", None])
def test_require_count_rejects_bools_negatives_and_non_integers(value: object) -> None:
    with pytest.raises(StatsError, match="n must be an integer >= 0"):
        require_count("n", value)


@pytest.mark.parametrize("value", [0, -2, 0.5, 3])
def test_require_real_accepts_finite_numbers(value: float) -> None:
    assert require_real("x", value) == float(value)


@pytest.mark.parametrize("value", [True, "1", None, [1]])
def test_require_real_rejects_non_numbers_and_bools(value: object) -> None:
    with pytest.raises(StatsError, match="x must be a real number"):
        require_real("x", value)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_require_real_rejects_nan_and_infinity(value: float) -> None:
    with pytest.raises(StatsError, match="x must be finite"):
        require_real("x", value)


def test_require_positive_accepts_a_small_positive_number() -> None:
    assert require_positive("minutes", 0.001) == 0.001


@pytest.mark.parametrize("value", [0, 0.0, -1])
def test_require_positive_rejects_zero_and_negatives(value: float) -> None:
    with pytest.raises(StatsError, match="minutes must be > 0"):
        require_positive("minutes", value)


def test_require_positive_still_rejects_a_bool() -> None:
    with pytest.raises(StatsError, match="minutes must be a real number"):
        require_positive("minutes", True)


@pytest.mark.parametrize("value", [0, 0.5, 1])
def test_inclusive_unit_interval_allows_both_endpoints(value: float) -> None:
    assert require_unit_interval("p", value, inclusive=True) == float(value)


@pytest.mark.parametrize("value", [-0.01, 1.01])
def test_inclusive_unit_interval_rejects_outside_values(value: float) -> None:
    with pytest.raises(StatsError, match="p must be between 0 and 1$"):
        require_unit_interval("p", value, inclusive=True)


def test_exclusive_unit_interval_allows_the_inside() -> None:
    assert require_unit_interval("p", 0.95, inclusive=False) == 0.95


@pytest.mark.parametrize("value", [0, 1, -0.5, 2])
def test_exclusive_unit_interval_rejects_the_endpoints(value: float) -> None:
    with pytest.raises(StatsError, match="p must be between 0 and 1, exclusive"):
        require_unit_interval("p", value, inclusive=False)


def test_require_day_returns_a_date_unchanged() -> None:
    day = date(2026, 12, 5)
    assert require_day("today", day) == day


def test_require_day_reduces_a_datetime_to_its_date() -> None:
    assert require_day("today", datetime(2026, 12, 5, 23, 59)) == date(2026, 12, 5)


@pytest.mark.parametrize("value", ["2026-12-05", 20261205, None])
def test_require_day_rejects_anything_else(value: object) -> None:
    with pytest.raises(StatsError, match="today must be a datetime.date"):
        require_day("today", value)


def test_require_trials_accepts_a_valid_split() -> None:
    require_trials(0, 0, what="runs")
    require_trials(3, 10, what="runs")
    require_trials(10, 10, what="runs")


def test_require_trials_rejects_more_successes_than_trials() -> None:
    with pytest.raises(StatsError, match="runs has 4 successes in 3 trials"):
        require_trials(4, 3, what="runs")


@pytest.mark.parametrize(("successes", "trials"), [(-1, 3), (1, -3), (-1, -1)])
def test_require_trials_rejects_negative_counts(successes: int, trials: int) -> None:
    with pytest.raises(StatsError, match="runs counts must be >= 0"):
        require_trials(successes, trials, what="runs")
