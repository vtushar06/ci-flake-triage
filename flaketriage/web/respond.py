"""Responses: JSON, HTML, status codes, and ETags.

The ETag is the SHA-256 of the body. ``If-None-Match`` uses the weak
comparison from RFC 9110, so a ``W/`` prefix still matches. Conditional
requests are only answered for 200s. An error is small and must not be
cached as the representation of a path that might exist after the corpus
is re-read.

``HEAD`` is handled by the caller, which drops the body after the ETag and
``Content-Length`` have been computed from the GET representation.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .errors import HttpError
from .htmlview import render_error
from .security import security_headers


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    query: str
    headers: Mapping[str, str]
    bound_host: str
    bound_port: int


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


def json_response(
    request: Request,
    payload: object,
    *,
    status: int = 200,
    link: str | None = None,
) -> Response:
    body = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    extra = (("Link", link),) if link else ()
    return finish(request, status, "application/json; charset=utf-8", body, extra)


def html_response(request: Request, text: str, *, status: int = 200) -> Response:
    return finish(request, status, "text/html; charset=utf-8", text.encode("utf-8"), ())


def bytes_response(request: Request, content_type: str, body: bytes) -> Response:
    return finish(request, 200, content_type, body, ())


def empty_response(status: int, *, allow: str | None = None) -> Response:
    """204 or 304 with no body. 304 still carries an ETag when the caller adds one."""
    headers = list(security_headers())
    if allow:
        headers.append(("Allow", allow))
    return Response(status, tuple(headers), b"")


def error_response(path: str, exc: HttpError, headers: Mapping[str, str] | None = None) -> Response:
    """JSON under ``/api`` and for the spec. HTML everywhere else."""
    payload: dict[str, Any] = {"error": exc.code, "message": exc.message}
    if exc.details:
        payload["details"] = exc.details
    if _wants_json(path):
        body = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        content_type = "application/json; charset=utf-8"
    else:
        body = render_error(exc.status, exc.message).encode("utf-8")
        content_type = "text/html; charset=utf-8"
    base = list(security_headers())
    base.append(("Content-Type", content_type))
    base.append(("Content-Length", str(len(body))))
    for key, value in exc.headers.items():
        base.append((key, value))
    # A conditional request must not turn an error into 304.
    del headers
    return Response(exc.status, tuple(base), body)


def finish(
    request: Request,
    status: int,
    content_type: str,
    body: bytes,
    extra: tuple[tuple[str, str], ...],
) -> Response:
    headers = list(security_headers())
    if status == 200:
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        if not_modified(request.headers.get("if-none-match"), etag):
            headers.append(("ETag", etag))
            return Response(304, tuple(headers), b"")
        headers.append(("ETag", etag))
    headers.append(("Content-Type", content_type))
    headers.append(("Content-Length", str(len(body))))
    for key, value in extra:
        if value:
            headers.append((key, value))
    return Response(status, tuple(headers), body)


def not_modified(header: str | None, etag: str) -> bool:
    """True when ``If-None-Match`` names this representation (weak comparison)."""
    if not header:
        return False
    for part in header.split(","):
        item = part.strip()
        if item == "*":
            return True
        if item.startswith("W/"):
            item = item[2:].strip()
        if item == etag:
            return True
    return False


def _wants_json(path: str) -> bool:
    return path.startswith("/api") or path == "/openapi.json"
