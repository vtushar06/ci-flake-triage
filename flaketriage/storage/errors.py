"""Failures a caller can print.

A :class:`StoreError` is a corpus that cannot be read, written, or
configured. The command prints the message and exits 1. It is not a
programming error and it is not an :exc:`OSError` from the host, though
a store method may chain one.
"""

from __future__ import annotations


class StoreError(Exception):
    """The corpus backend cannot do what was asked."""
