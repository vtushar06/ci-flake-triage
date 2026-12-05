"""HTTP for the GitLab API, using urllib and nothing else.

Reads only. A response of 404 or 410 is ``None``. A 401 or a 403 that is
not a rate limit is raised at once. 429 and 5xx and a dropped connection
wait and then raise, so a caller can save the pipelines it already
recorded instead of treating an outage as an empty history.

The clock and the sleeper are arguments. Corpus dates come from the
payloads, not from here; ``now`` only decides how long a rate-limit
reset still has to run.
"""

from __future__ import annotations

import json
import os
import random
import re
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from ... import __version__
from ...gh import ApiError, Forbidden, RateLimited, TransientError, backoff

DEFAULT_TIMEOUT = 30.0
DEFAULT_TRIES = 3
DEFAULT_TRACE_MAX = 8 * 1024 * 1024
DEFAULT_JSON_MAX = 8 * 1024 * 1024
DEFAULT_BYTES_MAX = 64 * 1024 * 1024
MAX_PAGES = 500
MAX_REDIRECTS = 5
MAX_SLEEP = 120.0
_CHUNK = 64 * 1024
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_LINK = re.compile(r"<([^>]+)>\s*;\s*rel=\"?([^\"<>,;]+)\"?")
TRACE_MARK = b"\n[flaketriage: trace truncated]\n"

UrlOpen = Callable[..., Any]
Sleeper = Callable[[float], None]
Clock = Callable[[], float]
Roll = Callable[[], float]


class GitLabHTTPError(ApiError):
    """A GitLab response this client will not turn into an empty result."""


def user_agent() -> str:
    return f"flaketriage/{__version__} (gitlab; +https://github.com/vtushar06/ci-flake-triage)"


def require_get(method: str) -> None:
    """Refuse every verb except GET.

    Retrying a pipeline or posting a note would change the CI this tool
    is only allowed to read. The check sits on the request path so a
    later edit cannot add a write by calling the opener directly.
    """
    if method.upper() != "GET":
        raise GitLabHTTPError(f"gitlab client is read-only; refusing {method}")


def timeout_from_env() -> float:
    raw = os.environ.get("GITLAB_HTTP_TIMEOUT", "").strip()
    if raw == "":
        return DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        raise SystemExit(f"GITLAB_HTTP_TIMEOUT {raw!r} is not a number") from None
    if not 0 < value <= 300:
        raise SystemExit("GITLAB_HTTP_TIMEOUT must be greater than 0 and at most 300")
    return value


def trace_max_from_env() -> int:
    raw = os.environ.get("GITLAB_TRACE_MAX_BYTES", "").strip()
    if raw == "":
        return DEFAULT_TRACE_MAX
    try:
        value = int(raw)
    except ValueError:
        raise SystemExit(f"GITLAB_TRACE_MAX_BYTES {raw!r} is not an integer") from None
    if value < 1024:
        raise SystemExit("GITLAB_TRACE_MAX_BYTES must be at least 1024")
    return value


def ssl_context_from_env() -> ssl.SSLContext:
    cafile = os.environ.get("GITLAB_CA_BUNDLE", "").strip()
    if cafile == "":
        return ssl.create_default_context()
    if not os.path.isfile(cafile):
        raise SystemExit(f"GITLAB_CA_BUNDLE is not a file: {cafile}")
    return ssl.create_default_context(cafile=cafile)


def encode_params(params: Mapping[str, object]) -> str:
    """Query string. Booleans become ``true`` and ``false``. None is omitted."""
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        else:
            text = str(value)
        pairs.append((str(key), text))
    return urlencode(pairs)


def header_map(source: object) -> dict[str, str]:
    """Lower-cased response headers. Repeated headers are joined."""
    info = source
    if not isinstance(source, dict) and hasattr(source, "headers"):
        info = source.headers
    elif not isinstance(source, dict) and hasattr(source, "info"):
        info = source.info()
    if info is None:
        return {}
    items = info.items() if hasattr(info, "items") else ()
    out: dict[str, str] = {}
    for key, value in items:
        lower = str(key).lower()
        text = str(value).strip()
        if lower in out:
            out[lower] = out[lower] + ", " + text
        else:
            out[lower] = text
    return out


def next_page(headers: Mapping[str, str], current: str) -> str | None:
    """The next page URL, from ``Link: rel=next`` or ``X-Next-Page``.

    ``Link`` wins. A keyset response puts the cursor in that URL, and
    rebuilding it from the page number would drop the cursor. A next link
    is resolved against the current URL so a relative ``Location`` works.
    """
    for target, rel in _LINK.findall(headers.get("link", "")):
        if rel.strip() == "next":
            return urljoin(current, str(target).strip())
    raw = headers.get("x-next-page", "").strip()
    if raw == "":
        return None
    if not raw.isdigit() or raw == "0":
        raise GitLabHTTPError(f"gitlab X-Next-Page is {raw!r}")
    parts = urlsplit(current)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["page"] = raw
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def retry_after_seconds(value: str, now: float) -> float | None:
    """Seconds from a ``Retry-After`` header, or None when it is unreadable.

    The header is either a delay in seconds or an HTTP date. A date in
    the past is zero, not a reason to fail the parse.
    """
    text = value.strip()
    if text == "":
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, parsed.timestamp() - now)


def redact(text: str, secrets: list[str]) -> str:
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


class TraceBuffer:
    """Keep the head and the tail of a job trace that exceeds ``limit``.

    Test summaries are at the end of a GitLab trace and the runner banner
    is at the start. The middle of a multi-megabyte log is not worth
    holding. Under the limit the bytes are returned unchanged, with no
    marker, so a normal log is not rewritten.
    """

    def __init__(self, limit: int, head: int, tail: int) -> None:
        if limit < 1 or head < 0 or tail < 0 or head > limit or tail > limit:
            raise ValueError("trace buffer bounds must sit inside the limit")
        if head + tail > limit:
            raise ValueError("trace head and tail overlap the limit")
        self.limit = limit
        self.head_len = head
        self.tail_len = tail
        self.total = 0
        self.truncated = False
        self._head = bytearray()
        self._tail = bytearray()

    def add(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.total += len(chunk)
        if not self.truncated:
            self._head.extend(chunk)
            if len(self._head) <= self.limit:
                return
            self.truncated = True
            overflow = bytes(self._head[self.head_len :])
            del self._head[self.head_len :]
            self._append_tail(overflow)
            return
        self._append_tail(chunk)

    def finish(self) -> bytes:
        if not self.truncated:
            return bytes(self._head)
        return bytes(self._head) + TRACE_MARK + bytes(self._tail)

    def _append_tail(self, data: bytes) -> None:
        if self.tail_len == 0 or not data:
            return
        self._tail.extend(data)
        extra = len(self._tail) - self.tail_len
        if extra > 0:
            del self._tail[:extra]


def trace_bounds(limit: int) -> tuple[int, int]:
    """Head and tail sizes that fit inside ``limit``."""
    head = min(1024 * 1024, max(1, limit // 4))
    tail = min(2 * 1024 * 1024, max(1, limit // 2))
    if head + tail > limit:
        head = limit // 3
        tail = limit // 2
        if head + tail > limit:
            tail = limit - head
    return head, tail


@dataclass
class _Open:
    status: int
    headers: dict[str, str]
    raw: Any
    url: str

    def close(self) -> None:
        raw = self.raw
        self.raw = None
        closer = getattr(raw, "close", None)
        if closer is not None:
            closer()


@dataclass
class _AttemptFailure:
    error: ApiError
    headers: dict[str, str]


class Transport:
    """One GitLab instance. The opener, sleeper, clock and jitter are replaceable."""

    def __init__(
        self,
        api_root: str,
        origin: str,
        *,
        token: str | None = None,
        token_header: str | None = None,
        urlopen: UrlOpen | None = None,
        sleep: Sleeper | None = None,
        now: Clock | None = None,
        roll: Roll | None = None,
        tries: int = DEFAULT_TRIES,
        timeout: float | None = None,
        trace_max: int | None = None,
        json_max: int = DEFAULT_JSON_MAX,
        bytes_max: int = DEFAULT_BYTES_MAX,
        max_pages: int = MAX_PAGES,
        max_sleep: float = MAX_SLEEP,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if tries < 1:
            raise ValueError("tries must be at least 1")
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        if max_sleep <= 0:
            raise ValueError("max_sleep must be greater than 0")
        self.api_root = api_root.rstrip("/")
        self.origin = origin
        self._token = token
        self._token_header = token_header
        self._urlopen = urlopen
        self._sleep = sleep
        self._now = now
        self._roll = roll
        self.tries = tries
        self.timeout = timeout if timeout is not None else timeout_from_env()
        self.trace_max = trace_max if trace_max is not None else trace_max_from_env()
        self.json_max = json_max
        self.bytes_max = bytes_max
        self.max_pages = max_pages
        self.max_sleep = max_sleep
        self._ssl = ssl_context
        self._resume_at: float | None = None

    def get_json(self, path: str, params: Mapping[str, object] | None = None) -> Any:
        """Parsed JSON, or None when the resource is gone."""
        url = self._url(path, params)
        loaded = self._request(url, accept="application/json", kind="json")
        if loaded is None:
            return None
        return loaded

    def get_text(self, path: str, params: Mapping[str, object] | None = None) -> str | None:
        """A job trace. None when it is gone. Empty string when the body is empty.

        A trace over the size cap is the head, a marker line, and the tail.
        The marker is how a reader can see the cut. The tail is kept because
        that is where a test summary is written.
        """
        url = self._url(path, params)
        loaded = self._request(url, accept="text/plain", kind="trace")
        if loaded is None:
            return None
        if isinstance(loaded, str):
            return loaded
        return bytes(loaded).decode("utf-8", "replace")

    def get_bytes(self, path: str, params: Mapping[str, object] | None = None) -> bytes | None:
        """An artifact archive. None when it is gone."""
        url = self._url(path, params)
        loaded = self._request(url, accept="application/octet-stream", kind="bytes")
        if loaded is None:
            return None
        if isinstance(loaded, bytes):
            return loaded
        return bytes(loaded)

    def paginate(self, path: str, params: Mapping[str, object] | None = None) -> Iterator[Any]:
        """Yield objects across ``Link`` or ``X-Next-Page`` pages.

        The first request uses ``params``. Later requests use the next URL
        as the server sent it. A repeated URL or a next link on another
        host stops the walk. The page cap is a backstop so a broken link
        header cannot loop.
        """
        url = self._url(path, params)
        seen: set[str] = set()
        pages = 0
        while url:
            if url in seen:
                raise GitLabHTTPError(f"gitlab pagination repeated {self._display(url)}")
            seen.add(url)
            pages += 1
            if pages > self.max_pages:
                raise GitLabHTTPError(
                    f"gitlab stopped after {self.max_pages} pages of {path}; "
                    "narrow the window with --created"
                )
            if not self._on_origin(url):
                raise Forbidden(
                    f"gitlab next page {self._display(url)} is on another host; "
                    "the token was not sent"
                )
            loaded, headers = self._request_with_headers(
                url, accept="application/json", kind="json"
            )
            if loaded is None:
                return
            if not isinstance(loaded, list):
                raise GitLabHTTPError(
                    f"gitlab GET {path} returned {type(loaded).__name__}, want a list"
                )
            yield from loaded
            following = next_page(headers, url)
            if following is not None and not self._on_origin(following):
                raise Forbidden(
                    f"gitlab next page {self._display(following)} is on another host; "
                    "the token was not sent"
                )
            url = following or ""

    def _url(self, path: str, params: Mapping[str, object] | None) -> str:
        if not path.startswith("/"):
            raise GitLabHTTPError(f"api path must start with /: {path!r}")
        url = self.api_root + path
        if params:
            encoded = encode_params(params)
            if encoded:
                url += ("&" if "?" in url else "?") + encoded
        return url

    def _request(self, url: str, *, accept: str, kind: str) -> Any:
        loaded, _headers = self._request_with_headers(url, accept=accept, kind=kind)
        return loaded

    def _request_with_headers(
        self, url: str, *, accept: str, kind: str
    ) -> tuple[Any, dict[str, str]]:
        self._await_budget()
        last = _AttemptFailure(
            TransientError(f"gitlab GET {self._display(url)} failed", detail="unknown error"),
            {},
        )
        for attempt in range(self.tries):
            failure, opened = self._attempt(url, accept=accept)
            if failure is not None:
                if not isinstance(failure.error, (TransientError, RateLimited)):
                    raise failure.error
                last = failure
            elif opened is None:
                last = _AttemptFailure(
                    TransientError(
                        f"gitlab GET {self._display(url)} failed",
                        detail="empty response",
                    ),
                    {},
                )
            elif opened.status in (404, 410):
                headers = opened.headers
                opened.close()
                return None, headers
            elif opened.status == 429 or opened.status >= 500:
                last = self._failed_response(opened, url)
                opened.close()
            elif opened.status >= 400:
                error = self._permanent(opened, url)
                headers = opened.headers
                opened.close()
                if isinstance(error, RateLimited):
                    last = _AttemptFailure(error, headers)
                else:
                    raise error
            else:
                try:
                    body = self._read(opened, kind)
                    self._note_budget(opened.headers)
                    parsed: Any = self._parse(body, kind, url)
                except TransientError as exc:
                    last = _AttemptFailure(exc, opened.headers)
                else:
                    headers = opened.headers
                    return parsed, headers
                finally:
                    opened.close()
            if attempt + 1 >= self.tries:
                break
            self._pause(last, attempt)
        message = (
            f"gitlab GET {self._display(url)} failed after {self.tries} tries: {last.error.detail}"
        )
        raise type(last.error)(message, status=last.error.status, detail=last.error.detail)

    def _attempt(self, url: str, *, accept: str) -> tuple[_AttemptFailure | None, _Open | None]:
        try:
            opened = self._follow(url, accept)
        except TransientError as exc:
            return _AttemptFailure(exc, {}), None
        except (Forbidden, SystemExit, GitLabHTTPError):
            raise
        return None, opened

    def _follow(self, url: str, accept: str) -> _Open:
        current = url
        for _hop in range(MAX_REDIRECTS):
            opened = self._once(current, accept)
            if opened.status not in _REDIRECTS:
                return opened
            location = opened.headers.get("location", "")
            opened.close()
            if location == "":
                raise GitLabHTTPError(
                    f"gitlab GET {self._display(current)} redirected without a Location"
                )
            nxt = urljoin(current, location)
            if not self._on_origin(nxt):
                raise Forbidden(
                    f"gitlab redirected {self._display(current)} to another host; "
                    "the token was not sent"
                )
            current = nxt
        raise TransientError(
            f"gitlab GET {self._display(url)} redirected more than {MAX_REDIRECTS} times",
            detail=f"more than {MAX_REDIRECTS} redirects",
        )

    def _once(self, url: str, accept: str) -> _Open:
        require_get("GET")
        header, secret = self._credentials()
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept": accept,
                "User-Agent": user_agent(),
                header: secret,
            },
        )
        opener = self._urlopen if self._urlopen is not None else urllib.request.urlopen
        context = self._ssl if self._ssl is not None else ssl_context_from_env()
        try:
            raw = opener(request, timeout=self.timeout, context=context)
        except urllib.error.HTTPError as exc:
            raw = exc
        except (
            urllib.error.URLError,
            TimeoutError,
            IncompleteRead,
            ConnectionError,
            OSError,
        ) as exc:
            detail = redact(str(exc), self._secrets())
            raise TransientError(
                f"gitlab GET {self._display(url)} failed: {detail}",
                detail=detail or "connection failed",
            ) from exc
        status = int(getattr(raw, "status", None) or getattr(raw, "code", None) or 0)
        return _Open(status=status, headers=header_map(raw), raw=raw, url=url)

    def _read(self, opened: _Open, kind: str) -> bytes:
        limit = self._limit(kind)
        if kind == "trace":
            head, tail = trace_bounds(self.trace_max)
            buffer = TraceBuffer(self.trace_max, head, tail)
        else:
            buffer = None
        collected = bytearray()
        while True:
            try:
                chunk = opened.raw.read(_CHUNK)
            except (IncompleteRead, TimeoutError, OSError) as exc:
                detail = redact(str(exc), self._secrets())
                raise TransientError(
                    f"gitlab GET {self._display(opened.url)} failed: {detail}",
                    detail=detail or "connection failed",
                ) from exc
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                chunk = str(chunk).encode()
            if buffer is not None:
                buffer.add(chunk)
                continue
            collected.extend(chunk)
            if len(collected) > limit:
                raise GitLabHTTPError(
                    f"gitlab GET {self._display(opened.url)} exceeded {limit} bytes"
                )
        if buffer is not None:
            return buffer.finish()
        return bytes(collected)

    def _parse(self, body: bytes, kind: str, url: str) -> Any:
        if kind == "json":
            if body.strip() == b"":
                raise TransientError(
                    f"gitlab GET {self._display(url)} returned an empty body",
                    detail="empty body",
                )
            try:
                return json.loads(body.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                detail = f"non-JSON response: {exc}"
                raise TransientError(
                    f"gitlab GET {self._display(url)} returned non-JSON: {exc}",
                    detail=detail,
                ) from exc
        return body

    def _failed_response(self, opened: _Open, url: str) -> _AttemptFailure:
        snippet = self._snippet(opened)
        if opened.status == 429 or _looks_limited(opened.headers, snippet):
            error: ApiError = RateLimited(
                f"gitlab GET {self._display(url)} was rate limited: HTTP {opened.status} {snippet}",
                status=opened.status,
                detail=snippet or f"HTTP {opened.status}",
            )
        else:
            error = TransientError(
                f"gitlab GET {self._display(url)} failed: HTTP {opened.status} {snippet}",
                status=opened.status,
                detail=snippet or f"HTTP {opened.status}",
            )
        return _AttemptFailure(error, opened.headers)

    def _permanent(self, opened: _Open, url: str) -> BaseException:
        snippet = self._snippet(opened)
        if opened.status == 401:
            detail = f": {snippet}" if snippet else ""
            return SystemExit(
                "gitlab is not authenticated: set GITLAB_TOKEN to a token with "
                f"read_api (HTTP 401{detail})"
            )
        if opened.status == 403 and _looks_limited(opened.headers, snippet):
            return RateLimited(
                f"gitlab GET {self._display(url)} was rate limited: HTTP 403 {snippet}",
                status=403,
                detail=snippet or "HTTP 403",
            )
        if opened.status == 403:
            return Forbidden(
                f"gitlab GET {self._display(url)} failed: HTTP 403 {snippet} "
                "(the token needs the read_api scope; this client only sends GET)",
                status=403,
                detail=snippet or "HTTP 403",
            )
        return GitLabHTTPError(
            f"gitlab GET {self._display(url)} failed: HTTP {opened.status} {snippet}".rstrip()
        )

    def _snippet(self, opened: _Open) -> str:
        try:
            raw = opened.raw.read(600)
        except (IncompleteRead, OSError):
            return ""
        if not isinstance(raw, bytes):
            raw = str(raw).encode()
        text = raw.decode("utf-8", "replace").strip().splitlines()
        line = text[0] if text else ""
        return redact(line, self._secrets())[:300]

    def _pause(self, failure: _AttemptFailure, attempt: int) -> None:
        waited = None
        if isinstance(failure.error, RateLimited):
            header = failure.headers.get("retry-after", "")
            waited = retry_after_seconds(header, self._clock()) if header else None
            if waited is None:
                reset = failure.headers.get("ratelimit-reset", "")
                if reset:
                    try:
                        waited = float(reset) - self._clock()
                    except ValueError:
                        waited = None
        delay = backoff(attempt, self._unit()) if waited is None else max(0.0, waited)
        delay = min(delay, self.max_sleep)
        self._sleeper()(delay)

    def _await_budget(self) -> None:
        if self._resume_at is None:
            return
        wait = self._resume_at - self._clock()
        self._resume_at = None
        if wait <= 0:
            return
        if wait > self.max_sleep:
            raise RateLimited(
                "gitlab rate limit resets in "
                f"{int(wait)}s, longer than the {int(self.max_sleep)}s this command will wait",
                status=429,
                detail=f"resets in {int(wait)}s",
            )
        self._sleeper()(wait)

    def _note_budget(self, headers: Mapping[str, str]) -> None:
        remaining = headers.get("ratelimit-remaining", "")
        if remaining == "":
            return
        try:
            left = int(remaining)
        except ValueError:
            return
        if left > 0:
            return
        reset = headers.get("ratelimit-reset", "")
        if reset == "":
            return
        try:
            self._resume_at = float(reset)
        except ValueError:
            self._resume_at = None

    def _credentials(self) -> tuple[str, str]:
        header, secret = resolve_token(self._token, self._token_header)
        if secret == "":
            raise SystemExit(
                "gitlab is not authenticated: set GITLAB_TOKEN to a token with "
                "read_api. The token is read from the environment, not from a flag."
            )
        return header, secret

    def _secrets(self) -> list[str]:
        try:
            _header, secret = self._credentials()
        except SystemExit:
            return []
        values = [secret]
        if secret.lower().startswith("bearer "):
            values.append(secret[7:])
        else:
            values.append(f"Bearer {secret}")
        return [item for item in values if item]

    def _limit(self, kind: str) -> int:
        if kind == "trace":
            return self.trace_max
        if kind == "bytes":
            return self.bytes_max
        return self.json_max

    def _on_origin(self, url: str) -> bool:
        from .url import same_origin

        return same_origin(self.origin + "/", url)

    def _display(self, url: str) -> str:
        return urlsplit(url).path or url

    def _clock(self) -> float:
        if self._now is not None:
            return self._now()
        return time.time()

    def _unit(self) -> float:
        if self._roll is not None:
            return self._roll()
        return random.random()

    def _sleeper(self) -> Sleeper:
        if self._sleep is not None:
            return self._sleep
        return time.sleep


def resolve_token(token: str | None, header: str | None) -> tuple[str, str]:
    """The header name and value for this process.

    ``GITLAB_TOKEN`` is a personal or project access token sent as
    ``PRIVATE-TOKEN``. ``CI_JOB_TOKEN`` is a job token, and only used when
    the other two are unset. ``GITLAB_TOKEN_TYPE=bearer`` sends
    ``Authorization: Bearer`` for an OAuth token. The value is never read
    from a command-line flag.
    """
    if token is not None and token != "":
        name = header or "PRIVATE-TOKEN"
        if name == "Authorization" and not token.lower().startswith("bearer "):
            return name, f"Bearer {token}"
        return name, token
    kind = os.environ.get("GITLAB_TOKEN_TYPE", "").strip().lower()
    if kind not in ("", "private", "bearer", "job"):
        raise SystemExit("GITLAB_TOKEN_TYPE must be private, bearer, or job")
    chosen = os.environ.get("GITLAB_TOKEN", "").strip()
    name = "PRIVATE-TOKEN"
    if chosen == "":
        chosen = os.environ.get("GITLAB_PRIVATE_TOKEN", "").strip()
    if chosen == "":
        chosen = os.environ.get("CI_JOB_TOKEN", "").strip()
        name = "JOB-TOKEN"
    if kind == "bearer":
        name = "Authorization"
    elif kind == "job":
        name = "JOB-TOKEN"
    elif kind == "private":
        name = "PRIVATE-TOKEN"
    if name == "Authorization" and chosen and not chosen.lower().startswith("bearer "):
        return name, f"Bearer {chosen}"
    return name, chosen


def _looks_limited(headers: Mapping[str, str], snippet: str) -> bool:
    if headers.get("retry-after", "") or headers.get("ratelimit-remaining", "") == "0":
        return True
    text = snippet.lower()
    return "rate limit" in text or "retry later" in text
