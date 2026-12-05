"""Flake-rate estimates, intervals, scores, and change points.

The public functions take a corpus mapping and a date. They do not read
the clock and they do not call GitHub. ``docs/statistics.md`` is the
description of the methods; the command that prints them is ``flaketriage
stats``.
"""

from __future__ import annotations

from .analysis import Analysis, Comparison, RateEstimate, analyze, compare_group, detect_changes
from .hypothesis import compare_proportions, fisher_exact
from .intervals import beta_interval, wilson_interval
from .prior import Prior

__all__ = [
    "Analysis",
    "Comparison",
    "Prior",
    "RateEstimate",
    "analyze",
    "beta_interval",
    "compare_group",
    "compare_proportions",
    "detect_changes",
    "fisher_exact",
    "wilson_interval",
]
