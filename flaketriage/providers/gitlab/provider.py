"""GitLab as a CI provider.

A pipeline is a run. A retried job is a later attempt of that run. The
attempt count is the longest chain of the same job name, not a property
of the pipeline itself, because GitLab retries one job at a time.

``updated_at`` is how a later scan knows the pipeline has not grown a new
attempt. The runs listing does not include the attempt count, so the first
look fetches jobs and the next look skips that fetch when the timestamp
matches.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

from ...types import RunRecord
from ..model import Confirmed, Job, Run, Workflow
from .client import GitLabClient
from .history import (
    attempt_count,
    failed_only,
    failed_then_passed,
    passing_twin,
    pipeline_conclusion,
    with_attempts,
)
from .history import chains_of as group_jobs
from .parse import config_matches
from .url import GitLabURLError, project_from_argument

_SOURCE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_REF_SEGMENT = re.compile(r"[A-Za-z0-9._+\-]{1,200}\Z")


def check_source(value: str) -> str:
    """A pipeline ``source`` query value, such as ``push`` or ``schedule``."""
    if not _SOURCE.fullmatch(value):
        raise SystemExit(f"gitlab source {value!r} is not a pipeline source name")
    return value


def check_ref(value: str) -> str:
    """A branch or tag. ``refs/heads/main`` and ``release/1.2`` are both names."""
    if len(value) > 255:
        raise SystemExit("gitlab ref is longer than 255 characters")
    parts = value.split("/")
    if any(part in ("", ".", "..") or _REF_SEGMENT.fullmatch(part) is None for part in parts):
        raise SystemExit(f"gitlab ref {value!r} is not a branch or tag name")
    return value


class GitLabProvider:
    """Read-only view of one GitLab instance."""

    name = "gitlab"

    def __init__(
        self,
        client: GitLabClient,
        *,
        source: str | None = None,
        ref: str | None = None,
    ) -> None:
        self.client = client
        self.source = check_source(source) if source else None
        self.ref = check_ref(ref) if ref else None
        self.endpoint = client.web_base
        self._chains: dict[str, dict[str, tuple[Job, ...]]] = {}

    def resolve_workflow(self, repo: str, workflow: str) -> Workflow:
        try:
            argument = project_from_argument(repo, self.client.instance)
        except GitLabURLError as exc:
            raise SystemExit(f"gitlab project {repo!r} {exc}") from exc
        try:
            project = self.client.project(argument)
        except GitLabURLError as exc:
            raise SystemExit(f"gitlab project {repo!r} {exc}") from exc
        if project is None:
            raise SystemExit(f"project {repo} not found on {self.endpoint}")
        if not config_matches(project.config_path, workflow):
            raise SystemExit(
                f"workflow {workflow} not found in {project.path} "
                f"(GitLab CI config is {project.config_path})"
            )
        return Workflow(
            provider=self.name,
            repo=project.path,
            name=workflow,
            workflow_id=str(project.id),
            config_path=project.config_path,
        )

    def completed_runs(self, workflow: Workflow, *, created: str | None) -> Iterator[Run]:
        for pipeline in self.client.pipelines(
            workflow.repo,
            created=created,
            source=self.source,
            ref=self.ref,
        ):
            yield Run(
                id=pipeline.id,
                attempts=0,
                created_at=pipeline.created_at,
                conclusion=pipeline_conclusion(pipeline.status),
                updated_at=pipeline.updated_at,
                sha=pipeline.sha,
                ref=pipeline.ref,
                source=pipeline.source,
                web_url=pipeline.web_url,
                project=workflow.repo,
            )

    def already_scanned(self, previous: Mapping[str, Any] | None, run: Run) -> bool:
        if not previous:
            return False
        updated = previous.get("updated")
        return isinstance(updated, str) and updated != "" and updated == run.updated_at

    def with_jobs(self, run: Run) -> Run:
        grouped = self._load(run)
        return Run(
            id=run.id,
            attempts=attempt_count(grouped),
            created_at=run.created_at,
            conclusion=run.conclusion,
            updated_at=run.updated_at,
            sha=run.sha,
            ref=run.ref,
            source=run.source,
            web_url=run.web_url,
            project=run.project,
        )

    def run_record(self, run: Run) -> RunRecord:
        record: RunRecord = {"attempts": run.attempts, "created": run.created_at[:10]}
        if run.updated_at:
            record["updated"] = run.updated_at
        return record

    def failed_then_passed(self, run: Run) -> list[Confirmed]:
        return failed_then_passed(self._load(run))

    def failed_jobs(self, run: Run) -> list[Job]:
        return failed_only(self._load(run))

    def job_log(self, repo: str, job_id: str) -> str | None:
        return self.client.trace(repo, job_id)

    def logs_for_diff(self, repo: str, flake: Mapping[str, Any]) -> tuple[str | None, str | None]:
        failing_id = str(flake["job_id"])
        fail = self.job_log(repo, failing_id)
        run = Run(
            id=str(flake["run_id"]),
            attempts=0,
            created_at="",
            conclusion="",
            project=repo,
        )
        twin = passing_twin(self._load(run), str(flake["job"]), failing_id)
        ok = self.job_log(repo, twin.id) if twin is not None else None
        return fail, ok

    def issues(self, repo: str | None, label: str) -> list[dict[str, Any]]:
        if not repo:
            return []
        return self.client.issues(repo, label)

    def artifact_zip(self, repo: str, job_id: str) -> bytes | None:
        return self.client.artifacts(repo, job_id)

    def _load(self, run: Run) -> dict[str, tuple[Job, ...]]:
        cached = self._chains.get(run.id)
        if cached is not None:
            return cached
        if not run.project:
            raise SystemExit("gitlab job lookup is missing the project path")
        jobs = self.client.jobs(run.project, run.id, include_retried=True)
        grouped = with_attempts(group_jobs(jobs))
        self._chains[run.id] = grouped
        return grouped
