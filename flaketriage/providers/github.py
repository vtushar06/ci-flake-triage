"""GitHub Actions as a CI provider.

The HTTP work stays in :mod:`flaketriage.gh`, which shells out to ``gh``.
This module is the shape the rest of the pipeline calls, so a GitLab
scan walks the same steps. Paths and the order of calls match the
previous direct use of ``gh``, which is what the recorded fixtures drive.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from .. import gh
from ..types import RunRecord
from .model import Confirmed, Job, Run, Workflow


class GitHubProvider:
    """Read-only view of one repository's Actions runs."""

    name = "github"
    endpoint = ""
    source: str | None = None
    ref: str | None = None

    def resolve_workflow(self, repo: str, workflow: str) -> Workflow:
        workflow_id = gh.workflow_id(repo, workflow)
        return Workflow(
            provider=self.name,
            repo=repo,
            name=workflow,
            workflow_id=str(workflow_id),
        )

    def completed_runs(self, workflow: Workflow, *, created: str | None) -> Iterator[Run]:
        path = (
            f"repos/{workflow.repo}/actions/workflows/{workflow.workflow_id}/runs?status=completed"
        )
        if created:
            path += f"&created={created}"
        for raw in gh.paginate(path, "workflow_runs"):
            conclusion = raw.get("conclusion") or ""
            yield Run(
                id=str(raw["id"]),
                attempts=int(raw["run_attempt"]),
                created_at=str(raw["created_at"]),
                conclusion=str(conclusion),
                project=workflow.repo,
            )

    def already_scanned(self, previous: Mapping[str, Any] | None, run: Run) -> bool:
        if not previous:
            return False
        return int(previous["attempts"]) >= run.attempts

    def with_jobs(self, run: Run) -> Run:
        # run_attempt is already on the listing. Jobs are fetched only for
        # a run that was actually re-run, and only by failed_then_passed.
        return run

    def run_record(self, run: Run) -> RunRecord:
        return {"attempts": run.attempts, "created": run.created_at[:10]}

    def failed_then_passed(self, run: Run) -> list[Confirmed]:
        failed: dict[str, str] = {}
        for attempt in range(1, run.attempts):
            for job in self._attempt_jobs(run, attempt):
                if job["conclusion"] == "failure":
                    failed[str(job["name"])] = str(job["id"])
        if not failed:
            return []
        final = {
            str(job["name"]): job["conclusion"] for job in self._attempt_jobs(run, run.attempts)
        }
        return [
            Confirmed(name=name, job_id=job_id)
            for name, job_id in failed.items()
            if final.get(name) == "success"
        ]

    def failed_jobs(self, run: Run) -> list[Job]:
        # The latest attempt, which for a run that was never re-run is the
        # only one. Corroborate uses this path, not the per-attempt path.
        path = f"repos/{run.project}/actions/runs/{run.id}/jobs"
        found: list[Job] = []
        for raw in gh.paginate(path, "jobs"):
            if raw["conclusion"] != "failure":
                continue
            found.append(Job(id=str(raw["id"]), name=str(raw["name"]), conclusion="failure"))
        return found

    def job_log(self, repo: str, job_id: str) -> str | None:
        return gh.api_text(f"repos/{repo}/actions/jobs/{job_id}/logs")

    def logs_for_diff(self, repo: str, flake: Mapping[str, Any]) -> tuple[str | None, str | None]:
        fail = gh.api_text(f"repos/{repo}/actions/jobs/{flake['job_id']}/logs")
        run = gh.api(f"repos/{repo}/actions/runs/{flake['run_id']}")
        if not run:
            return fail, None
        final = run["run_attempt"]
        jobs = list(
            gh.paginate(
                f"repos/{repo}/actions/runs/{flake['run_id']}/attempts/{final}/jobs",
                "jobs",
            )
        )
        twin = next((job for job in jobs if job["name"] == flake["job"]), None)
        ok = gh.api_text(f"repos/{repo}/actions/jobs/{twin['id']}/logs") if twin else None
        return fail, ok

    def issues(self, repo: str | None, label: str) -> list[dict[str, Any]]:
        # The issues endpoint returns a bare list, so page it here rather
        # than through paginate(), which expects an object with a key.
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            data = gh.api(f"repos/{repo}/issues?state=open&labels={label}&per_page=100&page={page}")
            if not data:
                break
            for issue in data:
                if "pull_request" not in issue:
                    out.append(
                        {
                            "number": issue["number"],
                            "title": issue["title"],
                            "body": issue.get("body") or "",
                        }
                    )
            if len(data) < 100:
                break
            page += 1
        return out

    def _attempt_jobs(self, run: Run, attempt: int) -> list[dict[str, Any]]:
        path = f"repos/{run.project}/actions/runs/{run.id}/attempts/{attempt}/jobs"
        return list(gh.paginate(path, "jobs"))
