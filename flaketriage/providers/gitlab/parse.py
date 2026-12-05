"""Turn GitLab JSON objects into the records the provider walks.

A missing id or status is an error, not a skipped row. Skipping it would
let a scan record the pipeline as done and never look at that job again.
Extra keys are ignored. The shapes below are the v4 objects this client
reads; a field this tool does not use is not parsed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..model import Job
from .history import conclusion_of


class PayloadError(ValueError):
    """The response is not the object this endpoint returns."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ProjectInfo:
    id: int
    path: str
    config_path: str
    web_url: str


@dataclass(frozen=True)
class PipelineInfo:
    id: str
    status: str
    created_at: str
    updated_at: str
    sha: str
    ref: str
    source: str
    web_url: str
    project_id: str


def parse_project(payload: object, *, where: str) -> ProjectInfo:
    data = _object(payload, where)
    project_id = _int(data, "id", where)
    path = _text(data, "path_with_namespace", where)
    if "/" not in path:
        raise PayloadError(f"{where} path_with_namespace {path!r} is not namespace/project")
    config = data.get("ci_config_path")
    if config is None:
        # A null config path means the default file. The project endpoint
        # documents that, and a scan for .gitlab-ci.yml depends on it.
        config_path = ".gitlab-ci.yml"
    elif isinstance(config, str) and config.strip():
        config_path = config.strip()
    else:
        raise PayloadError(f"{where} ci_config_path is not a string or null")
    web = data.get("web_url")
    web_url = web if isinstance(web, str) else ""
    return ProjectInfo(id=project_id, path=path, config_path=config_path, web_url=web_url)


def parse_pipeline(payload: object, *, where: str) -> PipelineInfo:
    data = _object(payload, where)
    pipeline_id = _int(data, "id", where)
    status = _text(data, "status", where)
    created = _timestamp(data, "created_at", where)
    updated = data.get("updated_at")
    if updated is None:
        # Older listings sometimes omit it. The created time is then the
        # only change marker, and a later retry that does not bump
        # created_at is still visible because updated_at arrives on any
        # current server. When it is absent, refuse to invent one: the
        # incremental skip would hide the retry.
        raise PayloadError(f"{where} pipeline {pipeline_id} is missing updated_at")
    if not isinstance(updated, str) or len(updated) < 20:
        raise PayloadError(f"{where} pipeline {pipeline_id} updated_at is not a timestamp")
    return PipelineInfo(
        id=str(pipeline_id),
        status=status,
        created_at=created,
        updated_at=updated,
        sha=_optional_text(data.get("sha")),
        ref=_optional_text(data.get("ref")),
        source=_optional_text(data.get("source")),
        web_url=_optional_text(data.get("web_url")),
        project_id=str(data["project_id"]) if isinstance(data.get("project_id"), int) else "",
    )


def parse_job(payload: object, *, where: str) -> Job:
    data = _object(payload, where)
    job_id = _int(data, "id", where)
    name = _text(data, "name", where)
    status = _text(data, "status", where)
    stage = data.get("stage")
    if stage is None:
        stage_text = ""
    elif isinstance(stage, str):
        stage_text = stage
    else:
        raise PayloadError(f"{where} job {job_id} stage is not a string")
    allow = data.get("allow_failure", False)
    if not isinstance(allow, bool):
        raise PayloadError(f"{where} job {job_id} allow_failure is not a boolean")
    created = data.get("created_at")
    created_at = created if isinstance(created, str) else ""
    web = data.get("web_url")
    web_url = web if isinstance(web, str) else ""
    reason = data.get("failure_reason")
    failure_reason = reason if isinstance(reason, str) else ""
    return Job(
        id=str(job_id),
        name=name,
        conclusion=conclusion_of(status),
        attempt=0,
        stage=stage_text,
        allow_failure=allow,
        created_at=created_at,
        web_url=web_url,
        failure_reason=failure_reason,
    )


def parse_issue(payload: object, *, where: str) -> dict[str, Any]:
    """The ``number`` / ``title`` / ``body`` row the matcher already expects.

    GitLab calls the project-scoped number ``iid`` and the text
    ``description``. The global ``id`` is not what the issue URL uses.
    """
    data = _object(payload, where)
    number = data.get("iid")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise PayloadError(f"{where} issue iid is not a positive integer")
    title = data.get("title")
    if not isinstance(title, str):
        raise PayloadError(f"{where} issue {number} is missing a title")
    body = data.get("description")
    if body is None:
        body_text = ""
    elif isinstance(body, str):
        body_text = body
    else:
        raise PayloadError(f"{where} issue {number} description is not a string")
    return {"number": number, "title": title, "body": body_text}


def config_matches(configured: str, workflow: str) -> bool:
    """True when ``workflow`` names this project's CI config file.

    ``ci.yml`` matches ``ci.yml`` and ``.gitlab/ci.yml``. It does not
    match ``notci.yml``. A argument that itself contains a slash must be
    the config path or a suffix of it, so ``ci/child.yml`` can name an
    included file that is the project's ``ci_config_path``.
    """
    if workflow == "":
        return False
    if workflow == configured:
        return True
    return configured.endswith("/" + workflow)


def _object(payload: object, where: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PayloadError(f"{where} returned {type(payload).__name__}, want an object")
    return payload


def _int(data: dict[str, Any], key: str, where: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise PayloadError(f"{where} {key} is not a positive integer")
    return value


def _text(data: dict[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or value.strip() == "":
        raise PayloadError(f"{where} {key} is missing")
    return value


def _timestamp(data: dict[str, Any], key: str, where: str) -> str:
    value = _text(data, key, where)
    if len(value) < 20 or value[4] != "-" or value[7] != "-" or "T" not in value:
        raise PayloadError(f"{where} {key} is not a timestamp")
    return value


def _optional_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return ""
