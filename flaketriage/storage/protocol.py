"""The store interface both backends implement.

``load`` and ``save`` are the whole corpus. The other methods are the
reads the commands actually do, so a backend can answer them without
parsing every document:

- :meth:`Store.trend_points` is the occurrence list ``trend`` buckets
  into rolling windows.
- :meth:`Store.quarantine_hits` and :meth:`Store.run_days` are the
  numerator and the denominator of a quarantine rate.
- :meth:`Store.signature_groups` is the per-signature rollup ``report``
  prints, and :meth:`Store.flakes_with_signature` is one row of it.

JSON answers these by scanning the file. Sqlite answers them from the
indexes in :mod:`flaketriage.storage.schema`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..types import Corpus, Flake


@dataclass(frozen=True, slots=True)
class TrendPoint:
    """One occurrence trend would count. The same day may appear twice."""

    signature: str
    day: str


@dataclass(frozen=True, slots=True)
class QuarantineHit:
    """One confirmed flake a quarantine scan can rate."""

    signature: str
    day: str
    job: str
    raw: str


@dataclass(frozen=True, slots=True)
class RunDay:
    """A workflow run whose ``created`` day falls in a window."""

    run_id: str
    created: str
    day: str


@dataclass(frozen=True, slots=True)
class SignatureGroup:
    """Every flake that stored this signature, including the empty one.

    ``signature`` is None for a missing signature. ``jobs`` are the full
    job names, sorted. Dates are the stored text, so the earliest
    ``YYYY-MM-DD`` is the minimum string.
    """

    signature: str | None
    count: int
    rerun: int
    corroborated: int
    other: int
    first_date: str
    last_date: str
    jobs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CheckResult:
    """What ``store check`` found. ``ok`` is the absence of problems."""

    backend: str
    path: str
    corpus_schema: int | None
    storage_schema: int | None
    runs: int
    flakes: int
    canonical: bool | None
    problems: tuple[str, ...]
    plans: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True, slots=True)
class VacuumResult:
    """Bytes before and after a compact. ``skipped`` means there was no file."""

    backend: str
    path: str
    bytes_before: int
    bytes_after: int
    skipped: bool


class Store(Protocol):
    """A corpus backend. Instances do not hold a connection between calls."""

    backend: str

    @property
    def path(self) -> Path:
        """File the backend reads. Evaluated on each access for the JSON file."""

    def exists(self) -> bool:
        """True when the file is present. A missing file is an empty corpus."""

    def load(self) -> Corpus:
        """The whole corpus. A missing file is an empty schema-2 corpus."""

    def save(self, state: Corpus) -> None:
        """Replace the corpus. The write commits completely or not at all."""

    def migrate_schema(self) -> tuple[int, ...]:
        """Apply pending storage migrations. JSON has none and returns ()."""

    def row_counts(self) -> tuple[int, int]:
        """``(runs, flakes)`` after the schema-2 fold. A missing file is (0, 0)."""

    def trend_points(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[TrendPoint, ...]:
        """Occurrences trend counts, optionally bounded by inclusive days."""

    def quarantine_hits(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[QuarantineHit, ...]:
        """Non-empty signatures quarantine can rate inside the window."""

    def run_days(self, start: str | None = None, end: str | None = None) -> tuple[RunDay, ...]:
        """Runs with a calendar-day ``created`` inside the window."""

    def signature_groups(self) -> tuple[SignatureGroup, ...]:
        """Report's per-signature rollup, largest group first."""

    def flakes_with_signature(self, signature: str | None) -> tuple[Flake, ...]:
        """Flakes in one group, in corpus order. None is the missing signature."""

    def check(self) -> CheckResult:
        """Integrity, schema, and agreement between indexes and documents."""

    def vacuum(self) -> VacuumResult:
        """Compact the file. A missing file is skipped, not created."""
