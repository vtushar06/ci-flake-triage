"""The request pipeline above the socket.

Normalise the path, reject a body, check the Host header, then dispatch.
``HEAD`` runs the GET handler and drops the body so ``Content-Length`` and
``ETag`` still describe the representation. An unexpected exception becomes
a 500 and a traceback on stderr; it does not stop the process.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Mapping

from .catalog import Library
from .config import ServeConfig
from .errors import HttpError
from .respond import Request, Response, error_response
from .security import check_host, normalize_path, reject_body


class App:
    """One configured server. Safe to call from the threads ``ThreadingHTTPServer`` starts."""

    def __init__(self, config: ServeConfig) -> None:
        self.config = config
        self.library = Library(config)

    def handle(
        self,
        *,
        method: str,
        target: str,
        headers: Mapping[str, str],
        bound_host: str,
        bound_port: int,
    ) -> Response:
        head = method.upper() == "HEAD"
        path = _error_path(target)
        try:
            path, query = normalize_path(target)
            reject_body(dict(headers))
            check_host(
                headers.get("host"),
                bound_host=bound_host,
                bound_port=bound_port,
                loopback=self.config.loopback,
            )
            request = Request(
                method="GET" if head else method.upper(),
                path=path,
                query=query,
                headers=headers,
                bound_host=bound_host,
                bound_port=bound_port,
            )
            # Imported here so this module can be loaded by the route table.
            from .routes import dispatch

            response = dispatch(self, request)
        except HttpError as exc:
            response = error_response(path, exc, headers)
        except Exception:  # noqa: BLE001 - a request must not kill the process
            traceback.print_exc(file=sys.stderr)
            response = error_response(
                path,
                HttpError(500, "internal", "internal error"),
                headers,
            )
        if head and response.status not in (204, 304):
            return Response(response.status, response.headers, b"")
        return response


def _error_path(target: str) -> str:
    try:
        path, _query = normalize_path(target)
    except HttpError:
        path = target.split("?", 1)[0]
    if not path.startswith("/"):
        return "/"
    return path
