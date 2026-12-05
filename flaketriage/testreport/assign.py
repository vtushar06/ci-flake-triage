"""Pair artifacts with the attempt that uploaded them.

GitHub's artifact list is for the whole run. An artifact does not have
to carry ``run_attempt``, though some responses do, on the artifact or
on ``workflow_run``. When the field is there it wins. Otherwise:

- a run with one attempt owns every artifact (``solo``)
- ``created_at`` inside an attempt's job window, plus a grace period
  after the last job finished, is ``window``
- an artifact name that says ``attempt-2`` is ``name``, and only if
  that number is one of the run's attempts
- anything else is ``unknown`` and is stored with attempt 0 so it can
  be read in history but cannot form a failed-then-passed pair

Two artifacts with the same name in one attempt are different scopes
(``artifact:junit#0`` and ``#1``, in ``created_at`` order). A rerun
that uploads the same names in the same order pairs ``#0`` with ``#0``.
A run whose attempt has a single real job, or whose artifact name is
that job's name, uses ``job:<name>`` instead, so the report still pairs
when the artifact was renamed between attempts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

_MISSING_TIME = datetime.min.replace(tzinfo=UTC)

_ATTEMPT_IN_NAME = re.compile(
    r"(?:^|[^A-Za-z0-9])attempt[-_ ]?(?P<n>[1-9]\d*)(?:[^0-9]|\Z)",
    re.IGNORECASE,
)
_ATTEMPT_SUFFIX = re.compile(r"[-_ ]attempt[-_ ]?\d+\Z", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class JobSpan:
    """One job on one attempt. Times are UTC, or None when the API omitted them."""

    attempt: int
    job: str
    job_id: str
    started: datetime | None
    completed: datetime | None


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """The fields assignment needs. The download happens later."""

    artifact_id: str
    name: str
    created_at: datetime | None
    expired: bool
    size: int | None
    run_attempt: int | None


@dataclass(frozen=True, slots=True)
class Assignment:
    """Where one artifact sits relative to the run's attempts."""

    artifact: ArtifactRef
    attempt: int
    basis: str
    job: str
    job_id: str
    scope: str
    index: int
    index_count: int


def assign_artifacts(
    artifacts: list[ArtifactRef],
    jobs: list[JobSpan],
    *,
    attempt_count: int,
    grace: timedelta,
) -> list[Assignment]:
    """Assign every artifact. The result follows ``artifacts``'s order.

    ``attempt_count`` is the run's ``run_attempt`` (how many attempts
    exist), not how many job lists were fetched. A name that claims
    attempt 9 on a two-attempt run is not trusted.
    """
    if attempt_count < 1:
        raise ValueError("attempt_count must be >= 1")
    if grace < timedelta(0):
        raise ValueError("grace must not be negative")
    windows = _windows(jobs)
    by_attempt: dict[int, list[JobSpan]] = {}
    for job in jobs:
        by_attempt.setdefault(job.attempt, []).append(job)
    staged: list[tuple[ArtifactRef, int, str, str, str]] = []
    for artifact in artifacts:
        attempt, basis = _attempt_of(artifact, attempt_count, windows, grace)
        job_name = ""
        job_id = ""
        if attempt >= 1:
            matched = _match_job(artifact.name, by_attempt.get(attempt, []))
            if matched is not None:
                job_name = matched.job
                job_id = matched.job_id
        staged.append((artifact, attempt, basis, job_name, job_id))
    indexes = _indexes(staged)
    assigned: list[Assignment] = []
    for position, (artifact, attempt, basis, job_name, job_id) in enumerate(staged):
        index, count = indexes[position]
        assigned.append(
            Assignment(
                artifact=artifact,
                attempt=attempt,
                basis=basis,
                job=job_name,
                job_id=job_id,
                scope=_scope(job_name, artifact.name, index, count),
                index=index,
                index_count=count,
            )
        )
    return assigned


def scope_artifact_name(name: str) -> str:
    """Drop a trailing ``attempt-N`` so the two attempts share a scope."""
    stripped = _ATTEMPT_SUFFIX.sub("", name.strip())
    return stripped or name.strip() or "artifact"


def _attempt_of(
    artifact: ArtifactRef,
    attempt_count: int,
    windows: dict[int, tuple[datetime, datetime]],
    grace: timedelta,
) -> tuple[int, str]:
    field = artifact.run_attempt
    if field is not None and 1 <= field <= attempt_count:
        return field, "field"
    if attempt_count == 1:
        return 1, "solo"
    if artifact.created_at is not None and windows:
        found = _window_attempt(artifact.created_at, windows, grace)
        if found is not None:
            return found, "window"
    named = _attempt_from_name(artifact.name, attempt_count)
    if named is not None:
        return named, "name"
    return 0, "unknown"


def _window_attempt(
    created: datetime,
    windows: dict[int, tuple[datetime, datetime]],
    grace: timedelta,
) -> int | None:
    """The attempt whose jobs were running, or had just finished, at ``created``.

    Overlaps take the attempt that started latest while still starting
    at or before ``created``. An upload during attempt 2 must not be
    handed to attempt 1 just because attempt 1's grace is generous.
    """
    hits: list[tuple[datetime, int]] = []
    for attempt, (start, end) in windows.items():
        if start <= created <= end + grace:
            hits.append((start, attempt))
    if not hits:
        return None
    hits.sort()
    return hits[-1][1]


def _windows(jobs: list[JobSpan]) -> dict[int, tuple[datetime, datetime]]:
    grouped: dict[int, list[JobSpan]] = {}
    for job in jobs:
        if job.attempt < 1:
            continue
        grouped.setdefault(job.attempt, []).append(job)
    windows: dict[int, tuple[datetime, datetime]] = {}
    for attempt, rows in grouped.items():
        starts = [row.started for row in rows if row.started is not None]
        ends = [row.completed for row in rows if row.completed is not None]
        if not starts and not ends:
            continue
        start = min(starts or ends)
        end = max(ends or starts)
        windows[attempt] = (start, end)
    return windows


def _attempt_from_name(name: str, attempt_count: int) -> int | None:
    found = _ATTEMPT_IN_NAME.search(name)
    if found is None:
        return None
    number = int(found.group("n"))
    if number < 1 or number > attempt_count:
        return None
    return number


def _match_job(artifact_name: str, jobs: list[JobSpan]) -> JobSpan | None:
    real = [job for job in jobs if job.job and not job.job.lower().startswith("total ")]
    if len(real) == 1:
        return real[0]
    slug = _slug(artifact_name)
    matched = [job for job in real if job.job == artifact_name or _slug(job.job) == slug]
    if len(matched) == 1:
        return matched[0]
    return None


def _slug(name: str) -> str:
    base = name.split(" / ")[0].strip().lower()
    return re.sub(r"\s+", "-", base)


def _scope(job: str, artifact_name: str, index: int, count: int) -> str:
    if job:
        return "job:" + job
    base = scope_artifact_name(artifact_name)
    if count > 1:
        return f"artifact:{base}#{index}"
    return f"artifact:{base}"


def _indexes(
    staged: list[tuple[ArtifactRef, int, str, str, str]],
) -> list[tuple[int, int]]:
    """``(index, count)`` parallel to ``staged``.

    Job-scoped artifacts share one scope, so the index is not part of
    the key; they still get a stable index for the report. Artifact-scoped
    rows are numbered within ``(attempt, stripped name)`` by creation
    time, then id.
    """
    groups: dict[tuple[int, str, str], list[int]] = {}
    for position, (artifact, attempt, _basis, job_name, _job_id) in enumerate(staged):
        if job_name:
            group = (attempt, "job", job_name)
        else:
            group = (attempt, "artifact", scope_artifact_name(artifact.name))
        groups.setdefault(group, []).append(position)

    def sort_key(position: int) -> tuple[datetime, str]:
        artifact = staged[position][0]
        created = artifact.created_at or _MISSING_TIME
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        return (created, artifact.artifact_id)

    indexes = [(0, 1)] * len(staged)
    for positions in groups.values():
        ordered = sorted(positions, key=sort_key)
        count = len(ordered)
        for index, position in enumerate(ordered):
            indexes[position] = (index, count)
    return indexes
