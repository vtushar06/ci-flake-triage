"""Estimated CI minutes spent on confirmed flakes.

The corpus does not store job durations. The estimate is a minutes-per-
failure the caller supplies, defaulting to 15, with an optional override
per job name. Each flake record is one failed job execution. Counting the
retry as well (the default) adds the same number of minutes for the
passing attempt that proved the flake. A run that was retried more than
once costs more than that; ``attempts`` is a property of the whole
workflow run, not of this job, so it is not multiplied in. Using it would
bill every other job on that run for retries it did not do.

Per-signature waste and per-job waste are two partitions of the same
flake records. They are not added together.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import StatsError
from .series import Occurrence
from .validate import require_real


@dataclass(frozen=True, slots=True)
class DurationModel:
    """Minutes charged for one failed job, and whether the retry counts too."""

    minutes: float = 15.0
    per_job: tuple[tuple[str, float], ...] = ()
    count_retry: bool = True

    def __post_init__(self) -> None:
        minutes = require_real("minutes", self.minutes)
        if minutes < 0.0:
            raise StatsError("minutes must be >= 0")
        checked: list[tuple[str, float]] = []
        for name, value in self.per_job:
            if not isinstance(name, str) or not name:
                raise StatsError("job minute overrides need a job name")
            amount = require_real(f"minutes for {name}", value)
            if amount < 0.0:
                raise StatsError(f"minutes for {name} must be >= 0")
            checked.append((name, amount))
        if not isinstance(self.count_retry, bool):
            raise StatsError("count_retry must be a bool")
        object.__setattr__(self, "minutes", minutes)
        object.__setattr__(self, "per_job", tuple(checked))

    def minutes_for(self, job: str) -> float:
        for name, value in self.per_job:
            if name == job:
                return value
        return self.minutes

    def cost(self, job: str) -> float:
        factor = 2.0 if self.count_retry else 1.0
        return self.minutes_for(job) * factor


def wasted_minutes(
    occurrences: tuple[Occurrence, ...] | list[Occurrence], model: DurationModel
) -> float:
    """Sum of ``model.cost`` over flake records. An empty job uses the default."""
    total = 0.0
    for item in occurrences:
        total += model.cost(item.job)
    return total
