"""Records shared by every CI provider.

These are not the on-disk corpus. They are the in-memory view a scan
walks: one completed run, the jobs on one attempt of it, and a
failed-then-passed pair. GitHub fills them from workflow runs. GitLab
fills them from pipelines and retried jobs.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Workflow:
    """A resolved workflow file on one project.

    ``repo`` is the canonical project name the corpus stores. On GitHub
    that is the ``owner/name`` argument. On GitLab it is
    ``path_with_namespace``, even when the user passed a numeric id.
    ``workflow_id`` is the Actions workflow id, or the GitLab project id.
    """

    provider: str
    repo: str
    name: str
    workflow_id: str
    config_path: str = ""


@dataclass(frozen=True)
class Run:
    """One completed workflow run or pipeline, newest attempt included.

    ``attempts`` is the GitHub ``run_attempt``, or the longest GitLab job
    chain. ``0`` means the provider has not loaded jobs yet and does not
    know. ``conclusion`` uses the Actions words: ``success``, ``failure``,
    ``cancelled``, ``skipped``. ``updated_at`` is empty when the listing
    has no such field; GitLab incremental scans compare it.
    """

    id: str
    attempts: int
    created_at: str
    conclusion: str
    updated_at: str = ""
    sha: str = ""
    ref: str = ""
    source: str = ""
    web_url: str = ""
    project: str = ""


@dataclass(frozen=True)
class Job:
    """One job attempt.

    ``attempt`` is 1-based and oldest-first. ``conclusion`` uses the same
    words as :class:`Run`. ``name`` is the name the corpus stores, which
    is the CI name unless two stages in one pipeline share it.
    """

    id: str
    name: str
    conclusion: str
    attempt: int = 1
    stage: str = ""
    allow_failure: bool = False
    created_at: str = ""
    web_url: str = ""
    failure_reason: str = ""


@dataclass(frozen=True)
class Confirmed:
    """A job that failed and then passed on a later attempt of one run."""

    name: str
    job_id: str
    web_url: str = ""
