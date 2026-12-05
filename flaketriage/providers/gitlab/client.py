"""The GitLab endpoints this tool reads.

Pipelines, retried jobs, job traces, artifact archives, and open issues.
Every call is a GET. A missing project, job, or trace is ``None``. A
payload that is missing the id it is supposed to have is an error, so a
scan does not record that pipeline as finished.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

from ..model import Job
from ..window import parse_created
from .history import terminal
from .http import GitLabHTTPError, Transport
from .parse import (
    PayloadError,
    PipelineInfo,
    ProjectInfo,
    parse_issue,
    parse_job,
    parse_pipeline,
    parse_project,
)
from .url import DEFAULT_BASE, parse_base_url, quote_project

_T = TypeVar("_T")


class GitLabClient:
    """REST v4 client. ``transport`` is replaced in tests."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str | None = None,
        token_header: str | None = None,
        transport: Transport | None = None,
        **transport_kwargs: Any,
    ) -> None:
        if base_url is None or base_url.strip() == "":
            base_url = (
                os.environ.get("GITLAB_URL", "").strip()
                or os.environ.get("GITLAB_HOST", "").strip()
                or DEFAULT_BASE
            )
        self.instance = parse_base_url(base_url)
        if transport is None:
            self.transport = Transport(
                self.instance.api_root,
                self.instance.origin,
                token=token,
                token_header=token_header,
                **transport_kwargs,
            )
        else:
            self.transport = transport

    @property
    def web_base(self) -> str:
        """Browser origin plus any path prefix, without ``/api/v4``."""
        return self.instance.browser_base

    def project(self, project: str) -> ProjectInfo | None:
        path = f"/projects/{quote_project(project)}"
        data = self.transport.get_json(path)
        if data is None:
            return None
        return _parse(path, parse_project, data)

    def pipelines(
        self,
        project: str,
        *,
        created: str | None = None,
        source: str | None = None,
        ref: str | None = None,
    ) -> Iterator[PipelineInfo]:
        """Completed pipelines, newest id first.

        ``created`` is the same window text ``scan --created`` accepts.
        In-progress pipelines are not yielded: recording one would hide
        the retry that finishes it.
        """
        after, before = parse_created(created)
        params: dict[str, object] = {"order_by": "id", "sort": "desc", "per_page": 100}
        if after is not None:
            params["created_after"] = after
        if before is not None:
            params["created_before"] = before
        if source:
            params["source"] = source
        if ref:
            params["ref"] = ref
        path = f"/projects/{quote_project(project)}/pipelines"
        for item in self.transport.paginate(path, params):
            info = _parse(path, parse_pipeline, item)
            if terminal(info.status):
                yield info

    def jobs(self, project: str, pipeline_id: str, *, include_retried: bool = True) -> list[Job]:
        """Every job on a pipeline.

        ``include_retried`` is what makes a failed-then-passed pair
        visible. Without it the API returns only the latest attempt, and
        a green retry looks like a job that never failed.
        """
        pipeline = _numeric("pipeline", pipeline_id)
        path = f"/projects/{quote_project(project)}/pipelines/{pipeline}/jobs"
        params: dict[str, object] = {"include_retried": include_retried, "per_page": 100}
        found: list[Job] = []
        for item in self.transport.paginate(path, params):
            found.append(_parse(path, parse_job, item))
        return found

    def trace(self, project: str, job_id: str) -> str | None:
        """The job log. None when GitLab has deleted it."""
        job = _numeric("job", job_id)
        path = f"/projects/{quote_project(project)}/jobs/{job}/trace"
        return self.transport.get_text(path)

    def artifacts(self, project: str, job_id: str) -> bytes | None:
        """The job's artifact archive. None when it is gone or was not kept.

        This is the archive of that job id, so a retried job's archive is
        not the passing attempt's archive.
        """
        job = _numeric("job", job_id)
        path = f"/projects/{quote_project(project)}/jobs/{job}/artifacts"
        return self.transport.get_bytes(path)

    def issues(self, project: str, label: str) -> list[dict[str, Any]]:
        """Open issues carrying ``label``, as number / title / body rows."""
        if label == "" or any(ord(char) < 32 for char in label):
            raise GitLabHTTPError(f"issue label {label!r} is empty or contains a control character")
        path = f"/projects/{quote_project(project)}/issues"
        params: dict[str, object] = {
            "state": "opened",
            "labels": label,
            "per_page": 100,
        }
        rows: list[dict[str, Any]] = []
        for item in self.transport.paginate(path, params):
            rows.append(_parse(path, parse_issue, item))
        return rows


def _numeric(kind: str, value: str) -> str:
    if not value.isdigit() or value == "0" or (len(value) > 1 and value.startswith("0")):
        raise GitLabHTTPError(f"{kind} id {value!r} is not a positive integer")
    return value


def _parse(path: str, parser: Callable[..., _T], payload: object) -> _T:
    try:
        return parser(payload, where=path)
    except PayloadError as exc:
        raise GitLabHTTPError(f"gitlab GET {path} {exc}") from exc
