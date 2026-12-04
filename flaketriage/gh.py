"""Thin wrapper around the gh CLI. All GitHub access goes through here.

gh handles auth; this wrapper retries with backoff on rate limits and
transient errors. Read-only - nothing in this package writes to GitHub.

api() returns None ONLY for a hard 404/410 (the thing is gone). Auth
failures exit with gh's own message, and exhausted retries raise - a
caller must never mistake "the API was down" for "there were no jobs",
because recording a rerun as processed with zero flakes loses those
flakes forever.

NotFound, Forbidden, RateLimited and TransientError are the four ways a
call fails to return a body. api(), api_text() and api_bytes() turn
NotFound into None, because every caller already treats None as "gone".
A 403 that is not a rate limit raises Forbidden at once and names
PODMAN_READ_TOKEN: that response used to be stored as a missing log, and
retrying it cannot help. Rate limits and transient failures (5xx, a
dropped connection) wait, then raise, so a caller can save the work it
finished and exit.
"""

import json
import random
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import Any

# The first retry waits 5 seconds: long enough for a blip, and the same
# pause a single 502 has always cost. After that the wait doubles and
# equal jitter spreads it, so a row of clients does not retry together.
# `attempt` is 0 on the first retry. The cap stops a long outage from
# turning one command into an hour.
BACKOFF_BASE = 5.0
BACKOFF_CAP = 60.0
DEFAULT_TRIES = 3

_HTTP_STATUS = re.compile(r"\bhttp\s+(\d{3})\b", re.IGNORECASE)
_GONE = re.compile(r"\bgone\b", re.IGNORECASE)

Runner = Callable[..., Any]
Sleeper = Callable[[float], None]
Roll = Callable[[], float]


class ApiError(RuntimeError):
    """A GitHub request failed. Callers must not treat that as an empty result."""

    def __init__(self, message: str, *, status: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail or message


class NotFound(ApiError):
    """404 or 410. The resource is gone. The wrappers return None for this."""


class Forbidden(ApiError):
    """A 403 that is not a rate limit. Raised immediately, never retried."""


class RateLimited(ApiError):
    """The token is allowed, but GitHub asked us to slow down."""


class TransientError(ApiError):
    """A 5xx response or a dropped connection. Retried, then raised."""


def backoff(
    attempt: int,
    roll: float,
    *,
    base: float = BACKOFF_BASE,
    cap: float = BACKOFF_CAP,
) -> float:
    """Seconds to wait before retry number ``attempt``.

    Equal jitter over an exponential that starts at ``base`` and stops at
    ``cap``. ``roll`` is a uniform draw in [0, 1]. The first retry does not
    use it: that wait stays ``base`` so one 502 still costs five seconds.
    """
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    exponential = min(cap, base * (2.0**attempt))
    if attempt == 0:
        return exponential
    bounded = min(1.0, max(0.0, roll))
    return exponential / 2.0 + bounded * (exponential / 2.0)


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def classify_failure(path: str, stderr: str | bytes | None) -> BaseException:
    """Turn gh's stderr into the error the rest of the client branches on."""
    text = _as_text(stderr).strip()
    low = text.lower()
    first = text.splitlines()[0] if text else "unknown error"
    found = _HTTP_STATUS.search(low)
    status = int(found.group(1)) if found else None

    if "rate limit" in low or status == 429:
        return RateLimited(
            f"gh api {path} was rate limited: {first}",
            status=status or 429,
            detail=first,
        )
    if status in (404, 410) or "not found" in low or _GONE.search(low):
        return NotFound(
            f"gh api {path} failed: {first}",
            status=status or 404,
            detail=first,
        )
    if status == 401 or "bad credentials" in low or "gh auth login" in low:
        hint = first if text else "run gh auth login"
        return SystemExit(f"gh is not authenticated: {hint}")
    if status == 403 or "resource not accessible" in low:
        # same sentence the scheduled run already knows: the default
        # workflow token cannot read logs in another repository
        return Forbidden(
            f"gh api {path} failed: {first} "
            "(a 403 reading job logs means this token cannot read another "
            "repository; set PODMAN_READ_TOKEN to a read-only PAT with "
            "actions:read, GITHUB_TOKEN cannot)",
            status=403,
            detail=first,
        )
    return TransientError(
        f"gh api {path} failed: {first}",
        status=status,
        detail=first,
    )


class GitHubClient:
    """gh CLI caller whose runner, sleeper and jitter draw can be replaced.

    The defaults are subprocess.run, time.sleep and random.random, looked
    up on each call. A test can pass them in, or patch ``gh.subprocess.run``
    and ``gh.time.sleep`` after this client already exists.
    """

    def __init__(
        self,
        run: Runner | None = None,
        sleep: Sleeper | None = None,
        roll: Roll | None = None,
        tries: int = DEFAULT_TRIES,
    ) -> None:
        if tries < 1:
            raise ValueError("tries must be at least 1")
        self.run = run
        self.sleep = sleep
        self.roll = roll
        self.tries = tries

    def _runner(self) -> Runner:
        if self.run is not None:
            return self.run
        return subprocess.run

    def _sleeper(self) -> Sleeper:
        if self.sleep is not None:
            return self.sleep
        return time.sleep

    def _unit(self) -> float:
        if self.roll is not None:
            return self.roll()
        return random.random()

    def _pause(self, attempt: int) -> None:
        self._sleeper()(backoff(attempt, self._unit()))

    def _once(self, path: str, *, text: bool) -> Any:
        """One attempt. stdout on success, None if the resource is gone.

        Forbidden and SystemExit propagate. A missing ``gh`` binary does
        too. A rate limit, a 5xx, or a dropped connection is *returned*
        as an error so the retry loop stays in one place.
        """
        try:
            result = self._runner()(
                ["gh", "api", path],
                capture_output=True,
                text=text,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ApiError(
                "gh is not on PATH; install the GitHub CLI to read workflow runs"
            ) from exc
        except OSError as exc:
            return TransientError(f"gh api {path} failed: {exc}", detail=str(exc))
        if result.returncode == 0:
            return result.stdout
        err = classify_failure(path, result.stderr)
        if isinstance(err, NotFound):
            return None
        if isinstance(err, (Forbidden, SystemExit)):
            raise err
        return err

    def _exhausted(self, path: str, err: ApiError, tries: int) -> ApiError:
        message = f"gh api {path} failed after {tries} tries: {err.detail}"
        return type(err)(message, status=err.status, detail=err.detail)

    def _attempts(self, path: str, *, text: bool, tries: int) -> Any:
        if tries < 1:
            raise ValueError("tries must be at least 1")
        last: ApiError = TransientError(f"gh api {path} failed", detail="unknown error")
        for attempt in range(tries):
            got = self._once(path, text=text)
            if not isinstance(got, ApiError):
                return got
            last = got
            if attempt + 1 >= tries:
                break
            self._pause(attempt)
        raise self._exhausted(path, last, tries)

    def api(self, path: str, tries: int | None = None) -> Any:
        """GET a REST path, parsed. None only when the resource is gone."""
        tries = self.tries if tries is None else tries
        if tries < 1:
            raise ValueError("tries must be at least 1")
        last: ApiError = TransientError(f"gh api {path} failed", detail="unknown error")
        for attempt in range(tries):
            got = self._once(path, text=True)
            if isinstance(got, ApiError):
                last = got
            elif got is None or not _as_text(got).strip():
                return None
            else:
                try:
                    return json.loads(_as_text(got))
                except json.JSONDecodeError as exc:
                    last = TransientError(
                        f"gh api {path} returned non-JSON: {exc}",
                        detail=f"non-JSON response: {exc}",
                    )
            if attempt + 1 >= tries:
                break
            self._pause(attempt)
        raise self._exhausted(path, last, tries)

    def api_text(self, path: str, tries: int | None = None) -> str | None:
        """GET plain text (a job log). None if the log is gone.

        An empty body is ``""``, not None. Callers decide whether that, or
        a storage-error page, counts as a missing log. This wrapper only
        turns a real 404/410 into None.
        """
        tries = self.tries if tries is None else tries
        body = self._attempts(path, text=True, tries=tries)
        if body is None:
            return None
        return _as_text(body)

    def api_bytes(self, path: str, tries: int | None = None) -> bytes | None:
        """GET binary data (an artifact zip). None if it is gone."""
        tries = self.tries if tries is None else tries
        body = self._attempts(path, text=False, tries=tries)
        if body is None:
            return None
        if isinstance(body, bytes):
            return body
        return str(body).encode()

    def paginate(self, path: str, key: str) -> Iterator[Any]:
        """Yield items across all pages."""
        page = 1
        while True:
            sep = "&" if "?" in path else "?"
            data = self.api(f"{path}{sep}per_page=100&page={page}")
            items = (data or {}).get(key, [])
            if not items:
                return
            yield from items
            page += 1

    def workflow_id(self, repo: str, wf_file: str) -> int:
        """The Actions id of ``wf_file`` in ``repo``.

        scan and corroborate both need this. They each used to walk the
        workflow list, so a fix applied to one of them never reached the
        other.
        """
        data = self.api(f"repos/{repo}/actions/workflows") or {}
        for workflow in data.get("workflows", []):
            workflow_path = str(workflow.get("path", ""))
            if workflow_path.endswith("/" + wf_file):
                return int(workflow["id"])
        raise SystemExit(f"workflow {wf_file} not found in {repo}")


client = GitHubClient()


def api(path: str, tries: int = DEFAULT_TRIES) -> Any:
    return client.api(path, tries=tries)


def api_text(path: str, tries: int = DEFAULT_TRIES) -> str | None:
    return client.api_text(path, tries=tries)


def api_bytes(path: str, tries: int = DEFAULT_TRIES) -> bytes | None:
    return client.api_bytes(path, tries=tries)


def paginate(path: str, key: str) -> Iterator[Any]:
    yield from client.paginate(path, key)


def workflow_id(repo: str, wf_file: str) -> int:
    return client.workflow_id(repo, wf_file)
