"""Thin wrapper around the gh CLI. All GitHub access goes through here.

gh handles auth; this wrapper retries with backoff on rate limits and
transient errors. Read-only - nothing in this package writes to GitHub.

api() returns None ONLY for a hard 404/410 (the thing is gone). Auth
failures exit with gh's own message, and exhausted retries raise - a
caller must never mistake "the API was down" for "there were no jobs",
because recording a rerun as processed with zero flakes loses those
flakes forever.
"""

import json
import subprocess
import time
from collections.abc import Iterator
from typing import Any


class ApiError(RuntimeError):
    pass


def api(path: str, tries: int = 3) -> Any:
    """GET a REST path, parsed. None only when the resource is gone."""
    err = ""
    for i in range(tries):
        result = subprocess.run(
            ["gh", "api", path],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return json.loads(result.stdout) if result.stdout.strip() else None
        err = result.stderr.strip()
        low = err.lower()
        if "404" in low or "410" in low or "gone" in low:
            return None
        if "401" in low or "bad credentials" in low or "gh auth login" in low:
            first = err.splitlines()[0] if err else "run gh auth login"
            raise SystemExit(f"gh is not authenticated: {first}")
        # rate limit or transient - back off and retry
        time.sleep(5 * (i + 1))
    first = err.splitlines()[0] if err else "unknown error"
    raise ApiError(f"gh api {path} failed after {tries} tries: {first}")


def api_text(path: str, tries: int = 3) -> str | None:
    """GET a path that returns plain text (job logs). None if the log is gone.

    None means gone (404/410) - a superseded attempt genuinely has no log.
    A 403 raises at once. The default workflow token cannot read job logs in
    another repository, and returning None for that used to file every new
    flake as "no retrievable log". The message names PODMAN_READ_TOKEN so the
    scheduled run says which token can.

    A 5xx or a dropped connection is retried with the same backoff as api(),
    so one bad gateway does not fail the daily run and is not stored as a
    missing log either.
    """
    err = ""
    for i in range(tries):
        result = subprocess.run(
            ["gh", "api", path],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout
        err = (result.stderr or "").strip()
        low = err.lower()
        if "404" in low or "410" in low or "not found" in low or "gone" in low:
            return None
        # a rate limit is also a 403, and that one is transient, same as api()
        if ("403" in low or "resource not accessible" in low) and "rate limit" not in low:
            first = err.splitlines()[0] if err else "HTTP 403"
            raise ApiError(
                f"gh api {path} failed: {first} "
                "(a 403 reading job logs means this token cannot read another "
                "repository; set PODMAN_READ_TOKEN to a read-only PAT with "
                "actions:read, GITHUB_TOKEN cannot)"
            )
        time.sleep(5 * (i + 1))
    first = err.splitlines()[0] if err else "unknown error"
    raise ApiError(f"gh api {path} failed after {tries} tries: {first}")


def api_bytes(path: str) -> bytes | None:
    """GET a path that returns binary data (artifact zips)."""
    result = subprocess.run(["gh", "api", path], capture_output=True, check=False)
    return result.stdout if result.returncode == 0 else None


def paginate(path: str, key: str) -> Iterator[Any]:
    """Yield items across all pages."""
    page = 1
    while True:
        sep = "&" if "?" in path else "?"
        data = api(f"{path}{sep}per_page=100&page={page}")
        items = (data or {}).get(key, [])
        if not items:
            return
        yield from items
        page += 1
