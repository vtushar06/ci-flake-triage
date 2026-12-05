"""Errors for test-report parsing and ingestion.

``exit_code`` 2 is a usage problem (a bad date, a missing flag).
``exit_code`` 1 is a report, a ledger, or a download that failed.
A document that tries to expand entities is exit 1 as well: the file
was rejected, the invocation was fine.
"""

from __future__ import annotations


class ReportError(Exception):
    """A report could not be parsed, stored, or rendered."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class ReportLimitError(ReportError):
    """A report or one of its values exceeded a size cap."""


class UnrecognisedReport(ReportError):
    """The bytes are not a JUnit, go test, or pytest report."""


class ReportSecurityError(ReportError):
    """The document carried a DTD.

    JUnit, ``go test -json``, and pytest JSON do not need one. Rejecting
    every DOCTYPE is what keeps a crafted artifact from expanding
    entities into a stored failure message.
    """
