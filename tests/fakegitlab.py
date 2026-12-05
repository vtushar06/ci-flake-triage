"""A GitLab stand-in driven by a route table.

A route table maps an API path, query string ignored, to a response. The
path is the part after ``/api/v4`` and uses the same percent-encoding the
client sends (``group/name`` is ``group%2Fname``).

- a dict or list is JSON, status 200
- a str is text, status 200
- bytes are the body, status 200
- None is a 404
- an int is that HTTP status
- a :class:`Steps` yields one response per request, then repeats the last
- a :class:`HTTPFailure` is raised as ``urllib.error.HTTPError``
- a callable is called with the full URL and returns one of the above

Page 2 and beyond of a dict route is ``{}`` and of a list route is ``[]``,
unless the route is a callable or :class:`Steps`. An unknown path raises.
It does not fall through to the network.

``install`` pins the process GitLab client at ``base`` and selects the
gitlab provider, so ``scan`` talks to this table.
"""

from __future__ import annotations

import json
import ssl
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from io import BytesIO
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit

from flaketriage.providers.gitlab.client import GitLabClient
from flaketriage.providers.select import configure, set_client


class Steps:
    """Responses consumed one per request. The last one repeats."""

    def __init__(self, *responses: Any) -> None:
        if not responses:
            raise ValueError("Steps needs at least one response")
        self._responses = list(responses)
        self.index = 0

    def next(self) -> Any:
        item = self._responses[min(self.index, len(self._responses) - 1)]
        self.index += 1
        return item


class HTTPFailure:
    """Raised from ``urlopen`` as ``urllib.error.HTTPError``."""

    def __init__(
        self, status: int, body: bytes | str = b"", headers: Mapping[str, str] | None = None
    ) -> None:
        self.status = status
        self.body = body.encode() if isinstance(body, str) else body
        self.headers = dict(headers or {})


def project_path(project: str, suffix: str = "") -> str:
    """The encoded path the client requests for ``project``."""
    return f"/projects/{quote(project, safe='')}{suffix}"


class _Response:
    def __init__(self, status: int, body: bytes, headers: Mapping[str, str] | None = None) -> None:
        self.status = status
        self.code = status
        self.headers = {key.lower(): value for key, value in (headers or {}).items()}
        self._body = body
        self._pos = 0

    def read(self, amount: int = -1) -> bytes:
        if amount is None or amount < 0:
            chunk = self._body[self._pos :]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos : self._pos + amount]
        self._pos += len(chunk)
        return chunk

    def close(self) -> None:
        return None


class FakeGitLab:
    def __init__(self, routes: Mapping[str, Any]) -> None:
        self.routes = dict(routes)
        self.urls: list[str] = []
        self.methods: list[str] = []
        self.header_log: list[dict[str, str]] = []
        self.slept: list[float] = []
        self.now = 1_700_000_000.0

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def urlopen(self, request: Any, timeout: float | None = None, context: Any = None) -> _Response:
        method = request.get_method()
        url = request.full_url
        self.methods.append(method)
        self.urls.append(url)
        self.header_log.append({key.lower(): value for key, value in request.header_items()})
        if method != "GET":
            raise AssertionError(f"gitlab fake saw {method} {url}")
        value = self._resolve(url)
        if isinstance(value, HTTPFailure):
            message = EmailMessage()
            for key, header in value.headers.items():
                message[key] = header
            raise HTTPError(url, value.status, "error", message, BytesIO(value.body))
        return value

    def _resolve(self, url: str) -> Any:
        parsed = urlsplit(url)
        path = parsed.path
        marker = "/api/v4"
        if marker in path:
            path = path[path.index(marker) + len(marker) :]
        if path not in self.routes:
            raise AssertionError(f"no fake gitlab route for {path} ({url})")
        route = self.routes[path]
        scripted = False
        if isinstance(route, Steps):
            scripted = True
            route = route.next()
        if isinstance(route, Callable):
            scripted = True
            route = route(url)
        if isinstance(route, HTTPFailure):
            return route
        page = _page(parsed.query)
        if not scripted and page > 1 and isinstance(route, dict):
            route = {}
        if not scripted and page > 1 and isinstance(route, list):
            route = []
        return _response(route)

    def paths(self) -> list[str]:
        found: list[str] = []
        for url in self.urls:
            parsed = urlsplit(url)
            path = parsed.path
            marker = "/api/v4"
            if marker in path:
                path = path[path.index(marker) + len(marker) :]
            found.append(path)
        return found


def install(
    routes: Mapping[str, Any],
    *,
    base: str = "https://gitlab.example.com",
    token: str = "test-token",
) -> FakeGitLab:
    """Point GitLab reads at ``routes`` and select the gitlab provider."""
    fake = FakeGitLab(routes)
    context = ssl.create_default_context()
    client = GitLabClient(
        base,
        token=token,
        urlopen=fake.urlopen,
        sleep=fake.sleep,
        now=lambda: fake.now,
        roll=lambda: 0.0,
        tries=3,
        ssl_context=context,
    )
    set_client(client)
    configure(provider="gitlab", gitlab_url=base, token=token)
    return fake


def _page(query: str) -> int:
    raw = parse_qs(query).get("page", ["1"])[0]
    try:
        return int(raw)
    except ValueError:
        return 1


def json_response(
    body: Any, headers: Mapping[str, str] | None = None, status: int = 200
) -> _Response:
    """A JSON response, used when a route needs a Link header."""
    return _Response(status, json.dumps(body).encode(), headers)


def _response(value: Any) -> _Response:
    if value is None:
        return _Response(404, b"not found")
    if isinstance(value, int):
        return _Response(value, f"HTTP {value}".encode())
    if isinstance(value, bytes):
        return _Response(200, value)
    if isinstance(value, str):
        return _Response(200, value.encode())
    if isinstance(value, _Response):
        return value
    raw = json.dumps(value).encode()
    return _Response(200, raw, {"content-type": "application/json"})
