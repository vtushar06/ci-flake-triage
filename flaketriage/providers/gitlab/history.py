"""Retried jobs on one GitLab pipeline.

GitLab does not re-run a pipeline the way Actions re-runs a workflow.
Retrying a job adds a new job with a higher id and marks the old one
``retried``. The jobs API hides those unless ``include_retried=true``.

A confirmed flake is a chain whose latest job succeeded and an earlier
job in the same stage and name failed. The id stored on the flake is
the latest failure, which is the log extract should read. A chain whose
latest job is still failing is not confirmed: nobody has a passing twin
yet. Cancelled and skipped attempts are neither the failure nor the pass.

Two stages that reuse a job name are different chains. One stage that
retries a job is one chain, ordered by job id. GitLab assigns those ids
in creation order, so the sort does not trust the order of the page.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..model import Confirmed, Job

# Actions words, so the scan loop can share its comparisons. GitLab says
# "failed" and "canceled"; the rest of this tool says "failure" and
# "cancelled".
_CONCLUSIONS = {
    "failed": "failure",
    "success": "success",
    "canceled": "cancelled",
    "canceling": "cancelled",
    "skipped": "skipped",
    "manual": "manual",
}


class JobHistoryError(ValueError):
    """A job payload cannot be placed on a chain."""


def conclusion_of(status: str) -> str:
    """Map a GitLab job status onto the conclusion words scan already uses."""
    return _CONCLUSIONS.get(status, status)


def pipeline_conclusion(status: str) -> str:
    """Map a pipeline status the same way."""
    return _CONCLUSIONS.get(status, status)


def terminal(status: str) -> bool:
    """A pipeline that will not gain jobs unless someone retries it.

    ``manual`` and ``running`` are left out. Recording them would hide a
    later retry, because the incremental check would see an unchanged
    update time only after the pipeline actually finishes.
    """
    return status in ("success", "failed", "canceled", "skipped")


def chains_of(jobs: Sequence[Job]) -> dict[str, tuple[Job, ...]]:
    """Group jobs by the name the corpus should store, oldest id first.

    The stored name is the GitLab name when it occurs in one stage. When
    two stages share it, each chain is ``name (stage)`` so a retry in one
    stage cannot confirm a failure in the other.
    """
    stages: dict[str, set[str]] = {}
    for job in jobs:
        stages.setdefault(job.name, set()).add(job.stage)
    grouped: dict[str, list[Job]] = {}
    for job in jobs:
        label = job.name
        if len(stages.get(job.name, ())) > 1:
            label = f"{job.name} ({job.stage})"
        grouped.setdefault(label, []).append(job)
    ordered: dict[str, tuple[Job, ...]] = {}
    for label, chain in grouped.items():
        ordered[label] = tuple(_sorted(label, chain))
    return ordered


def attempt_count(grouped: dict[str, tuple[Job, ...]]) -> int:
    """The longest chain, at least 1 when the pipeline has no jobs."""
    if not grouped:
        return 1
    return max(len(chain) for chain in grouped.values())


def with_attempts(grouped: dict[str, tuple[Job, ...]]) -> dict[str, tuple[Job, ...]]:
    """Renumber each chain so attempt 1 is the oldest job."""
    out: dict[str, tuple[Job, ...]] = {}
    for label, chain in grouped.items():
        numbered: list[Job] = []
        for index, job in enumerate(chain, start=1):
            numbered.append(
                Job(
                    id=job.id,
                    name=label,
                    conclusion=job.conclusion,
                    attempt=index,
                    stage=job.stage,
                    allow_failure=job.allow_failure,
                    created_at=job.created_at,
                    web_url=job.web_url,
                    failure_reason=job.failure_reason,
                )
            )
        out[label] = tuple(numbered)
    return out


def failed_then_passed(grouped: dict[str, tuple[Job, ...]]) -> list[Confirmed]:
    """Chains whose latest job passed and an earlier one failed.

    The failing id is the latest failure before that pass. A cancelled
    job between them does not erase the failure and does not count as
    the pass. ``allow_failure`` does not matter: a person retried the
    job, and the retry went green.
    """
    found: list[Confirmed] = []
    for name, chain in grouped.items():
        if len(chain) < 2:
            continue
        latest = chain[-1]
        if latest.conclusion != "success":
            continue
        failure = ""
        failure_url = ""
        for job in chain[:-1]:
            if job.conclusion == "failure":
                failure = job.id
                failure_url = job.web_url
        if not failure:
            continue
        found.append(Confirmed(name=name, job_id=failure, web_url=failure_url))
    return found


def failed_only(grouped: dict[str, tuple[Job, ...]]) -> list[Job]:
    """The single job of each chain that was never retried and failed.

    Corroboration looks at pipelines nobody retried. A chain longer than
    one job belongs to the rerun oracle instead.
    """
    out: list[Job] = []
    for chain in grouped.values():
        if len(chain) != 1:
            continue
        job = chain[0]
        if job.conclusion == "failure":
            out.append(job)
    return out


def passing_twin(grouped: dict[str, tuple[Job, ...]], name: str, failing_id: str) -> Job | None:
    """The successful latest job of ``name``, when it is not the failure."""
    chain = grouped.get(name)
    if not chain:
        return None
    latest = chain[-1]
    if latest.conclusion != "success" or latest.id == failing_id:
        return None
    return latest


def _sorted(label: str, chain: list[Job]) -> list[Job]:
    try:
        return sorted(chain, key=lambda job: int(job.id))
    except ValueError:
        raise JobHistoryError(f"job {label!r} has a non-numeric id") from None
