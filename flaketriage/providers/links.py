"""Job and issue URLs built from ids the corpus already holds.

A report is opened in a browser. The only URLs it may contain are the
ones this module builds, or a ``web_url`` the provider stored that
matches that shape on the same host. Log text never becomes a link.
"""

from __future__ import annotations

from urllib.parse import urlsplit

_GITHUB = "https://github.com"
_SEGMENT = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.+-")


def job_url(
    repo: str,
    run_id: object,
    job_id: object,
    *,
    provider: str = "github",
    endpoint: str | None = None,
    web_url: str | None = None,
) -> str:
    """A link to the failing job, or ``""`` when the ids cannot make one."""
    if provider == "gitlab":
        accepted = gitlab_job_url(repo, job_id, endpoint, remembered=web_url)
        return accepted or ""
    if not repo:
        return ""
    return f"{_GITHUB}/{repo}/actions/runs/{run_id}/job/{job_id}"


def issue_url(
    repo: str | None,
    number: int,
    *,
    provider: str = "github",
    endpoint: str | None = None,
) -> str | None:
    """A link to a flake issue, or None when the repo is not safe to use."""
    if provider == "gitlab":
        return _gitlab_issue(repo, number, endpoint)
    return _github_issue(repo, number)


def gitlab_job_url(
    repo: str,
    job_id: object,
    endpoint: str | None,
    *,
    remembered: str | None = None,
) -> str | None:
    """The GitLab job URL, preferring a stored ``web_url`` of the same shape.

    The stored URL wins only when it is http(s), has no query or fragment,
    sits on the configured host, and names this project and this numeric
    job. Anything else is rebuilt from the endpoint, or dropped.
    """
    built = _build_gitlab_job(repo, job_id, endpoint)
    if built is None:
        return None
    if remembered and _same_gitlab_job(remembered, built):
        return remembered
    return built


def gitlab_origin(endpoint: str | None) -> str | None:
    """``scheme://host[:port]`` for a GitLab base URL, without a path."""
    if not endpoint:
        return None
    parsed = urlsplit(endpoint)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def _build_gitlab_job(repo: str, job_id: object, endpoint: str | None) -> str | None:
    origin, prefix = _gitlab_root(endpoint)
    project = _project_path(repo)
    number = _digits(job_id)
    if origin is None or project is None or number is None:
        return None
    base = origin + prefix
    return f"{base}/{project}/-/jobs/{number}"


def _gitlab_issue(repo: str | None, number: int, endpoint: str | None) -> str | None:
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return None
    origin, prefix = _gitlab_root(endpoint)
    project = _project_path(repo or "")
    if origin is None or project is None:
        return None
    return f"{origin}{prefix}/{project}/-/issues/{number}"


def _github_issue(repo: str | None, number: int) -> str | None:
    if not repo or repo.count("/") != 1:
        return None
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return None
    owner, name = repo.split("/", 1)
    if not owner or not name or not _segments(owner) or not _segments(name):
        return None
    return f"{_GITHUB}/{owner}/{name}/issues/{number}"


def _gitlab_root(endpoint: str | None) -> tuple[str | None, str]:
    """Return ``(origin, path prefix)``. The prefix is ``""`` or ``/gitlab``."""
    if not endpoint:
        return None, ""
    parsed = urlsplit(endpoint.strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return None, ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None, ""
    prefix = parsed.path.rstrip("/")
    if prefix == "/api/v4" or prefix.endswith("/api/v4"):
        prefix = prefix[: -len("/api/v4")].rstrip("/")
    # "/gitlab".split("/") starts with an empty segment. A host with no
    # path is the normal gitlab.com shape and has an empty prefix.
    body = prefix.strip("/")
    if body and any(segment in ("", ".", "..") for segment in body.split("/")):
        return None, ""
    prefix = f"/{body}" if body else ""
    return f"{parsed.scheme}://{parsed.netloc}", prefix


def _same_gitlab_job(remembered: str, built: str) -> bool:
    left = urlsplit(remembered)
    right = urlsplit(built)
    if left.scheme not in ("https", "http"):
        return False
    if left.query or left.fragment or right.query or right.fragment:
        return False
    return (
        left.scheme == right.scheme
        and left.netloc == right.netloc
        and left.path.rstrip("/") == right.path.rstrip("/")
    )


def _project_path(repo: str) -> str | None:
    """A GitLab ``namespace/project`` path, with at least two segments."""
    if not repo or repo.startswith("/") or repo.endswith("/"):
        return None
    parts = repo.split("/")
    if len(parts) < 2 or any(not _segments(part) for part in parts):
        return None
    if any(part in (".", "..") for part in parts):
        return None
    return "/".join(parts)


def _segments(text: str) -> bool:
    return bool(text) and all(char in _SEGMENT for char in text)


def _digits(value: object) -> str | None:
    """A positive integer id. Leading zeros are not an id."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        if value < 1:
            return None
        return str(value)
    if not isinstance(value, str):
        return None
    if not value.isdigit() or value == "0":
        return None
    if len(value) > 1 and value.startswith("0"):
        return None
    return value
