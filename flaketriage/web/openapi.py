"""OpenAPI 3.0 description of the routes the server actually registers.

The path list is the route table, so a new page shows up here without a
second copy of the URL. Schemas describe the JSON objects. They are the
contract a client can read at ``/openapi.json``; the HTML pages are the
same data with a different content type.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .. import __version__


def build_openapi(routes: Sequence[Any]) -> dict[str, Any]:
    paths: dict[str, dict[str, Any]] = {}
    for route in routes:
        if route.method != "GET":
            continue
        operation: dict[str, Any] = {
            "operationId": route.name,
            "summary": route.summary,
            "tags": [route.tag],
            "parameters": [_parameter(param) for param in route.params],
            "responses": _responses(route.kind),
        }
        paths.setdefault(route.path, {})["get"] = operation
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "flaketriage",
            "version": __version__,
            "description": (
                "Read-only local view of a flake corpus. The server does not "
                "call GitHub and does not write the corpus, a quarantine file, "
                "or a report. Every GET also accepts HEAD. If-None-Match is "
                "compared to the SHA-256 ETag of the body. Bind address is "
                "loopback unless the process was started with --allow-remote."
            ),
        },
        "servers": [{"url": "/"}],
        "tags": [
            {"name": "meta", "description": "Health, discovery, and the spec."},
            {"name": "corpus", "description": "Runs, jobs, and flake occurrences."},
            {"name": "signatures", "description": "Signatures and suggested families."},
            {"name": "trends", "description": "Rolling-window classes from flaketriage trend."},
            {"name": "quarantine", "description": "Suggested skips and the audit of a local file."},
            {"name": "diffs", "description": "Attempt diffs from local logs only."},
            {"name": "proposals", "description": "Draft issue comments. Nothing is posted."},
            {"name": "ui", "description": "HTML pages. The same filters as the JSON routes."},
        ],
        "paths": paths,
        "components": {"schemas": _schemas()},
    }


def _parameter(param: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": param.kind}
    if param.kind == "integer":
        schema["minimum"] = 0
    return {
        "name": param.name,
        "in": param.where,
        "required": param.where == "path",
        "description": param.description,
        "schema": schema,
    }


def _responses(kind: str) -> dict[str, Any]:
    if kind == "html":
        success: dict[str, Any] = {
            "description": "HTML page",
            "content": {"text/html": {"schema": {"type": "string"}}},
        }
    elif kind == "asset":
        success = {"description": "Static file served by this process"}
    elif kind == "empty":
        success = {"description": "No content"}
    else:
        success = {
            "description": "JSON representation",
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    body = {
        "200": success,
        "304": {"description": "Not modified. The ETag matched If-None-Match."},
        "400": {"description": "The query, the path, or the Host header was rejected."},
        "404": {"description": "No such path or record."},
        "405": {"description": "Only GET, HEAD, and OPTIONS are accepted."},
    }
    if kind == "empty":
        body["200"] = {"description": "No content"}
    return body


def _schemas() -> dict[str, Any]:
    page = {
        "type": "object",
        "required": ["total", "limit", "offset", "items"],
        "properties": {
            "total": {"type": "integer"},
            "limit": {"type": "integer"},
            "offset": {"type": "integer"},
            "items": {"type": "array"},
        },
    }
    flake = {
        "type": "object",
        "required": [
            "job_id",
            "run_id",
            "job",
            "date",
            "oracle",
            "signature",
            "signature_id",
            "bucket",
            "extraction",
            "url",
        ],
        "properties": {
            "job_id": {"type": "string"},
            "run_id": {"type": "string"},
            "job": {"type": "string"},
            "date": {"type": "string"},
            "oracle": {"type": "string"},
            "signature": {"type": "string", "nullable": True},
            "signature_id": {"type": "string", "nullable": True},
            "bucket": {"type": "string"},
            "bucket_title": {"type": "string"},
            "why": {"type": "string"},
            "extraction": {"type": "string", "enum": ["pending", "no-log", "extracted"]},
            "no_log": {"type": "boolean"},
            "attempts": {"type": "integer", "nullable": True},
            "url": {"type": "string"},
            "model": {"type": "object", "nullable": True},
        },
    }
    error = {
        "type": "object",
        "required": ["error", "message"],
        "properties": {
            "error": {"type": "string"},
            "message": {"type": "string"},
        },
    }
    return {"Page": page, "Flake": flake, "Error": error}
