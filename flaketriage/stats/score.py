"""Flakiness score: a lower posterior bound with exponential decay.

The lower end of a credible interval already punishes a small sample. One
flake in one run has a posterior that still reaches down near the prior;
fifty flakes in a thousand runs do not. Decay adds the other half of the
requirement. A signature that burned a week in June and has been quiet
through a summer of green runs should not outrank one that failed this
morning.

Weights are ``0.5 ** (age_days / half_life)``. Age is measured back from
the ``as_of`` date the caller passes in; this module does not read the
clock. A day of ``n`` runs and ``k`` events contributes ``w * k`` to the
effective successes and ``w * n`` to the effective trials, including days
where ``k`` is zero. Dropping the quiet days would score every signature
that ever fired as if the runs in between had not happened.

The score is the ``quantile`` point of
``Beta(alpha + k_eff, beta + n_eff - k_eff)``. The default quantile is
0.05: a lower bound, not the posterior mean. Ranking on the mean puts a
single recent flake above a modest chronic one. Ranking on the lower
bound does not.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

from .errors import StatsError
from .prior import Prior
from .special import betaincinv
from .validate import require_positive, require_unit_interval


@dataclass(frozen=True, slots=True)
class WeightedRate:
    """Decay-weighted posterior for one series.

    ``k_eff`` and ``n_eff`` are in units of trials, not in units of days.
    A day with twenty runs and weight one contributes twenty, same as
    twenty days with one run and weight one.     ``weight_sum`` is the sum of the day weights and is only there so a
    caller can see whether the effective sample is one heavy day or many
    light ones. ``recent_share`` is the fraction of ``weight_sum`` that
    sits inside the most recent half-life, including the ``as_of`` day.
    """

    k_eff: float
    n_eff: float
    weight_sum: float
    recent_share: float
    posterior_mean: float
    score: float
    quantile: float
    alpha: float
    beta: float
    half_life_days: float


def decay_weight(age_days: int, half_life_days: float) -> float:
    """Weight of one day, ``age_days`` before the anchor. Age 0 weighs 1."""
    if isinstance(age_days, bool) or not isinstance(age_days, int) or age_days < 0:
        raise StatsError("age_days must be an integer >= 0")
    half_life = require_positive("half_life_days", half_life_days)
    if age_days == 0:
        return 1.0
    return math.exp(-math.log(2.0) * age_days / half_life)


def weighted_rate(
    days: list[tuple[date, int, int]],
    *,
    as_of: date,
    half_life_days: float,
    prior: Prior | None = None,
    quantile: float = 0.05,
) -> WeightedRate:
    """Score ``days`` of ``(day, events, trials)`` as of ``as_of``.

    ``trials`` must be positive and ``events`` must lie in ``0..trials``.
    A day after ``as_of`` is rejected: the caller said that day has not
    happened yet, and giving it a negative age would invent a weight
    above one. Days before ``as_of`` all contribute, however old. A very
    old day weighs nearly nothing and that is the point of the half-life.
    """
    if isinstance(as_of, datetime) or not isinstance(as_of, date):
        raise StatsError("as_of must be a datetime.date")
    half_life = require_positive("half_life_days", half_life_days)
    level = require_unit_interval("quantile", quantile, inclusive=False)
    chosen = prior if prior is not None else Prior()
    k_eff = 0.0
    n_eff = 0.0
    weight_sum = 0.0
    recent_weight = 0.0
    for day, events, trials in days:
        _check_day(day, events, trials, as_of)
        age = (as_of - day).days
        weight = decay_weight(age, half_life)
        k_eff += weight * events
        n_eff += weight * trials
        weight_sum += weight
        if age <= half_life:
            recent_weight += weight
    alpha = chosen.alpha + k_eff
    beta = chosen.beta + (n_eff - k_eff)
    mean = alpha / (alpha + beta)
    score = betaincinv(alpha, beta, level)
    recent_share = recent_weight / weight_sum if weight_sum > 0.0 else 0.0
    return WeightedRate(
        k_eff=k_eff,
        n_eff=n_eff,
        weight_sum=weight_sum,
        recent_share=recent_share,
        posterior_mean=mean,
        score=score,
        quantile=level,
        alpha=alpha,
        beta=beta,
        half_life_days=half_life,
    )


def _check_day(day: date, events: int, trials: int, as_of: date) -> None:
    if isinstance(day, datetime) or not isinstance(day, date):
        raise StatsError("day must be a datetime.date")
    if isinstance(events, bool) or not isinstance(events, int):
        raise StatsError("events must be an integer")
    if isinstance(trials, bool) or not isinstance(trials, int):
        raise StatsError("trials must be an integer")
    if trials < 1:
        raise StatsError("trials must be >= 1")
    if events < 0 or events > trials:
        raise StatsError(f"events must be between 0 and {trials}")
    if day > as_of:
        raise StatsError(f"{day.isoformat()} is after {as_of.isoformat()}")
