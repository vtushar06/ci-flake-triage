"""GitLab base URLs and project ids.

A self-hosted install may live at the origin (``https://gitlab.example.com``)
or under a path (``https://example.com/gitlab``). The API is always
``{base}/api/v4``. A base that already ends in ``/api/v4`` is accepted and
not doubled.

The token is a header, never part of the URL. A URL with a username, a
password, a query, or a fragment is rejected so a copy-paste of a logged
request cannot become the base.
"""

from __future__ import annotations

from urllib.parse import quote, urlsplit, urlunsplit

DEFAULT_BASE = "https://gitlab.com"
_API_SUFFIX = "/api/v4"


class GitLabURLError(ValueError):
    """The base URL or the project id cannot be used."""


class InstanceURL:
    """One GitLab instance, split into the browser origin and the API root."""

    def __init__(self, api_root: str, browser_base: str) -> None:
        self.api_root = api_root
        self.browser_base = browser_base

    def api(self, path: str) -> str:
        if not path.startswith("/"):
            raise GitLabURLError(f"api path must start with /: {path!r}")
        return self.api_root + path

    @property
    def origin(self) -> str:
        parsed = urlsplit(self.browser_base)
        return f"{parsed.scheme}://{parsed.netloc}"


def parse_base_url(value: str) -> InstanceURL:
    """Normalise a user-supplied GitLab URL.

    ``https://gitlab.example.com/api/v4/`` and
    ``https://gitlab.example.com`` are the same instance. A trailing slash
    is removed. ``http`` is allowed because some lab installs have no TLS
    on the private network; every other scheme is rejected.
    """
    text = value.strip()
    if text == "":
        raise GitLabURLError("is empty")
    if any(char.isspace() for char in text) or "\\" in text:
        raise GitLabURLError("contains whitespace or a backslash")
    parsed = urlsplit(text)
    if parsed.scheme not in ("https", "http"):
        raise GitLabURLError("must start with https:// or http://")
    if not parsed.hostname:
        raise GitLabURLError("is missing a host")
    if parsed.username or parsed.password:
        raise GitLabURLError("must not contain a username or password")
    if parsed.query or parsed.fragment:
        raise GitLabURLError("must not contain a query or a fragment")
    path = parsed.path.rstrip("/")
    if path.endswith(_API_SUFFIX):
        path = path[: -len(_API_SUFFIX)]
        path = path.rstrip("/")
    # split("/") on "/gitlab" yields a leading empty segment because of the
    # slash. An origin with no path is the normal gitlab.com shape.
    body = path.strip("/")
    if body and any(segment in ("", ".", "..") for segment in body.split("/")):
        raise GitLabURLError("has an empty or dot path segment")
    browser = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    api_root = browser + _API_SUFFIX
    return InstanceURL(api_root, browser or f"{parsed.scheme}://{parsed.netloc}")


def quote_project(project: str) -> str:
    """Encode ``group/sub/name`` the way the projects API requires.

    A numeric id is left as digits. Anything else is percent-encoded,
    including the slashes, because the id is one path segment.
    """
    text = project.strip()
    if text == "":
        raise GitLabURLError("project id is empty")
    if text.isdigit():
        if text == "0" or (len(text) > 1 and text.startswith("0")):
            raise GitLabURLError(f"project id {project!r} is not a positive integer")
        return text
    if text.startswith(("http://", "https://")):
        raise GitLabURLError("project id is a URL; pass group/project")
    if any(ord(char) < 32 or char in " ?#\\@" for char in text):
        raise GitLabURLError(f"project id {project!r} contains a character the API rejects")
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise GitLabURLError(f"project id {project!r} has an empty or dot segment")
    return quote(text, safe="")


def project_from_argument(argument: str, instance: InstanceURL) -> str:
    """The project id a scan argument names.

    ``group/name`` is returned unchanged. ``https://host/group/name`` is
    accepted when the host is this instance, and a ``/-/`` tail (a pipeline
    or job URL) is removed. A URL for a different host is rejected rather
    than scanned against the configured instance.
    """
    text = argument.strip()
    if not text.startswith(("http://", "https://")):
        quote_project(text)
        return text
    parsed = urlsplit(text)
    base = urlsplit(instance.browser_base)
    if parsed.scheme != base.scheme or parsed.netloc != base.netloc:
        raise GitLabURLError(f"project URL host is {parsed.netloc or '(none)'}, not {base.netloc}")
    if parsed.username or parsed.query or parsed.fragment:
        raise GitLabURLError("project URL must not contain a user, query, or fragment")
    path = parsed.path.strip("/")
    prefix = base.path.strip("/")
    if prefix:
        if path == prefix or not path.startswith(prefix + "/"):
            raise GitLabURLError(f"project URL is not under {instance.browser_base}")
        path = path[len(prefix) + 1 :]
    if "/-/" in path:
        path = path.split("/-/", 1)[0]
    quote_project(path)
    return path


def same_origin(left: str, right: str) -> bool:
    """True when both URLs share scheme, host, and port.

    The default port is implied, so ``https://host`` and
    ``https://host:443`` are the same origin. A redirect off this origin
    is refused because the token would otherwise follow it.
    """
    a = urlsplit(left)
    b = urlsplit(right)
    if a.scheme != b.scheme or a.scheme not in ("https", "http"):
        return False
    if (a.hostname or "").lower() != (b.hostname or "").lower():
        return False
    return _port(a.scheme, a.port) == _port(b.scheme, b.port)


def _port(scheme: str, port: int | None) -> int:
    if port is not None:
        return port
    return 443 if scheme == "https" else 80
