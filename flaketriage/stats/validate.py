"""Shared checks for counts, probabilities, and dates.

``bool`` is an ``int`` subclass. A flag that leaked into a count would
silently become 0 or 1, so every numeric check rejects it first.
"""

from __future__ import annotations

import math
from datetime import date, datetime

from .errors import StatsError


def require_count(name: str, value: object) -> int:
    """A non-negative integer. Bool is rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise StatsError(f"{name} must be an integer >= 0")
    if value < 0:
        raise StatsError(f"{name} must be an integer >= 0")
    return value


def require_real(name: str, value: object) -> float:
    """A finite real number. Bool is rejected."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StatsError(f"{name} must be a real number")
    number = float(value)
    if not math.isfinite(number):
        raise StatsError(f"{name} must be finite")
    return number


def require_positive(name: str, value: object) -> float:
    """A finite number strictly greater than zero."""
    number = require_real(name, value)
    if number <= 0:
        raise StatsError(f"{name} must be > 0")
    return number


def require_unit_interval(name: str, value: object, *, inclusive: bool) -> float:
    """A probability. ``inclusive`` allows the endpoints 0 and 1."""
    number = require_real(name, value)
    if inclusive:
        if not 0.0 <= number <= 1.0:
            raise StatsError(f"{name} must be between 0 and 1")
        return number
    if not 0.0 < number < 1.0:
        raise StatsError(f"{name} must be between 0 and 1, exclusive")
    return number


def require_day(name: str, value: object) -> date:
    """A calendar date. Datetimes are reduced to their date; the clock is not read."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise StatsError(f"{name} must be a datetime.date")


def require_trials(successes: int, trials: int, *, what: str) -> None:
    """``successes`` successes in ``trials`` trials, both already type-checked."""
    if trials < 0 or successes < 0:
        raise StatsError(f"{what} counts must be >= 0")
    if successes > trials:
        raise StatsError(f"{what} has {successes} successes in {trials} trials")
