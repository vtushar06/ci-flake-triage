"""A gh stand-in driven by a route table.

A route table maps a URL path, query string ignored, to a response:

- a dict or list is returned as JSON, exit 0
- a str is returned as text, exit 0
- bytes are returned as-is, exit 0
- None is a 404
- an int is that HTTP status, with a gh-shaped line on stderr
- a :class:`Fail` is an arbitrary stderr and return code (a dropped connection)
- a :class:`Steps` yields one response per request, then repeats the last
- a callable is called with the full path and returns one of the above

Page 2 and beyond of a dict route is ``{}`` and of a list route is ``[]``,
which stops :func:`flaketriage.gh.paginate`. A callable or a :class:`Steps`
is not rewritten, so a test that needs a real second page can script it.

An unknown path raises. It does not fall through to the network.

``install`` also replaces ``gh.time.sleep`` with a recorder, so a retry does
not actually wait. ``calls`` is every argv, ``paths`` is every API path, and
``slept`` is every delay the client asked for.
"""

import json
import subprocess
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qs

from flaketriage import gh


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


class Fail:
    """A failed ``gh`` invocation with the given stderr."""

    def __init__(self, stderr: str, returncode: int = 1) -> None:
        self.stderr = stderr
        self.returncode = returncode


_STATUS = {
    401: "gh: Bad credentials (HTTP 401)",
    403: "gh: Resource not accessible by integration (HTTP 403)",
    404: "gh: Not Found (HTTP 404)",
    410: "gh: Gone (HTTP 410)",
    502: "gh: Server Error (HTTP 502)",
}


def _page(path: str) -> int:
    query = path.split("?", 1)[1] if "?" in path else ""
    raw = parse_qs(query).get("page", ["1"])[0]
    try:
        return int(raw)
    except ValueError:
        return 1


class FakeGh:
    def __init__(self, routes: Mapping[str, Any]) -> None:
        self.routes = dict(routes)
        self.calls: list[list[str]] = []
        self.paths: list[str] = []
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def run(
        self,
        args: list[str] | str,
        capture_output: bool = False,
        text: bool = False,
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess[Any]:
        if (
            isinstance(args, str)
            or not args
            or args[0] != "gh"
            or len(args) < 3
            or args[1] != "api"
        ):
            raise AssertionError(f"fake gh expected `gh api <path>`, got {args!r}")
        self.calls.append(list(args))
        path = args[2]
        self.paths.append(path)
        return _complete(args, self._resolve(path), text)

    def _resolve(self, path: str) -> Any:
        if path in self.routes:
            route: Any = self.routes[path]
            scripted = False
        else:
            base = path.split("?", 1)[0]
            if base not in self.routes:
                raise AssertionError(f"no fake gh route for {path}")
            route = self.routes[base]
            scripted = False
        if isinstance(route, Steps):
            scripted = True
            route = route.next()
        if isinstance(route, Callable):
            return route(path)
        page = _page(path)
        if not scripted and page > 1 and isinstance(route, dict):
            return {}
        if not scripted and page > 1 and isinstance(route, list):
            return []
        return route


def _error(
    args: list[str], stderr: str, returncode: int, text: bool
) -> subprocess.CompletedProcess[Any]:
    if text:
        return subprocess.CompletedProcess(args, returncode, "", stderr)
    return subprocess.CompletedProcess(args, returncode, b"", stderr.encode())


def _complete(args: list[str], value: Any, text: bool) -> subprocess.CompletedProcess[Any]:
    if isinstance(value, Fail):
        return _error(args, value.stderr, value.returncode, text)
    if value is None:
        return _error(args, _STATUS[404], 1, text)
    if isinstance(value, int):
        return _error(args, _STATUS.get(value, f"gh: HTTP {value}"), 1, text)
    if isinstance(value, bytes):
        stdout: Any = value.decode() if text else value
        return subprocess.CompletedProcess(args, 0, stdout, "" if text else b"")
    if isinstance(value, str):
        stdout = value if text else value.encode()
        return subprocess.CompletedProcess(args, 0, stdout, "" if text else b"")
    raw = json.dumps(value)
    return subprocess.CompletedProcess(args, 0, raw if text else raw.encode(), "" if text else b"")


def install(monkeypatch: Any, routes: Mapping[str, Any]) -> FakeGh:
    """Point ``gh`` at ``routes`` for the rest of this test."""
    fake = FakeGh(routes)
    monkeypatch.setattr(gh.subprocess, "run", fake.run)
    monkeypatch.setattr(gh.time, "sleep", fake.sleep)
    return fake
