"""Errors for calculations the inputs cannot support.

A bad count, a probability outside (0, 1), or a corpus that is not the
shape the other commands already require. Callers turn this into an exit
code. It is not a bug in the arithmetic.
"""

from __future__ import annotations


class StatsError(ValueError):
    """The inputs cannot support this calculation."""
