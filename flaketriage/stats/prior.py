"""Beta prior on a flake rate.

Flake rates sit near zero. A uniform prior, or Jeffreys' Beta(0.5, 0.5),
has mean one half, so a handful of observations is pulled toward "this
fails half the time". The default is a weak belief that a signature shows
up on about one run in a hundred, with ten runs of pseudo-data: strong
enough that one flake does not look like a chronic failure, weak enough
that a few dozen runs move the posterior to the data.

``strength`` is the sum of the beta parameters, in units of trials.
``mean * strength`` is alpha and ``(1 - mean) * strength`` is beta.
"""

from __future__ import annotations

from dataclasses import dataclass

from .validate import require_positive, require_unit_interval


@dataclass(frozen=True, slots=True)
class Prior:
    """Beta(mean * strength, (1 - mean) * strength)."""

    mean: float = 0.01
    strength: float = 10.0

    def __post_init__(self) -> None:
        mean = require_unit_interval("prior mean", self.mean, inclusive=False)
        strength = require_positive("prior strength", self.strength)
        object.__setattr__(self, "mean", mean)
        object.__setattr__(self, "strength", strength)

    @property
    def alpha(self) -> float:
        return self.mean * self.strength

    @property
    def beta(self) -> float:
        return (1.0 - self.mean) * self.strength

    @staticmethod
    def jeffreys() -> Prior:
        """Beta(0.5, 0.5). The reference prior for a single binomial rate.

        Change-point detection uses this. It is deliberately not the
        default for the flakiness score: a score pulled toward one half
        would rank every new signature as badly flaky.
        """
        return Prior(0.5, 1.0)

    @staticmethod
    def uniform() -> Prior:
        """Beta(1, 1)."""
        return Prior(0.5, 2.0)


DEFAULT_PRIOR = Prior()
