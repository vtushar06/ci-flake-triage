"""``ThreadingHTTPServer`` bound to one address, read-only.

``HTTPServer.server_bind`` calls ``socket.getfqdn``. That can block on DNS
and, in a test or a container with no network, it is the wrong name to
print. The bind here keeps the address we asked for.

SIGINT and SIGTERM call ``shutdown`` so ``serve_forever`` returns and the
socket is closed. The handler threads are daemons: a request still running
at shutdown does not keep the process alive.
"""

from __future__ import annotations

import signal
import socket
import socketserver
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .. import __version__
from ..quarantine import QuarantineError, parse_toml
from .app import App
from .config import ServeConfig
from .errors import HttpError, StartupError
from .respond import Response, error_response
from .security import header_map


class FlakeServer(ThreadingHTTPServer):
    """The app is the only state. The corpus cache lives on it."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: App) -> None:
        self.app = app
        if ":" in server_address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, FlakeHandler)

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class FlakeHandler(BaseHTTPRequestHandler):
    """One HTTP/1.1 request. The body is never stored."""

    protocol_version = "HTTP/1.1"
    timeout = 10
    server: FlakeServer

    def version_string(self) -> str:
        return f"flaketriage/{__version__}"

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        path = getattr(self, "path", "").split("?", 1)[0]
        command = getattr(self, "command", "-")
        self.log_message("%s %s %s", command, path or "/", str(code))

    def handle_expect_100(self) -> bool:
        self.send_error(HTTPStatus.BAD_REQUEST, "this server does not accept a request body")
        return False

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        text = message or explain or "bad request"
        path = getattr(self, "path", "/") or "/"
        response = error_response(path.split("?", 1)[0], HttpError(int(code), "bad_request", text))
        self._write(response, head=getattr(self, "command", "") == "HEAD")

    def do_GET(self) -> None:
        self._respond(head=False)

    def do_HEAD(self) -> None:
        self._respond(head=True)

    def do_OPTIONS(self) -> None:
        self._respond(head=False)

    def do_POST(self) -> None:
        self._respond(head=False)

    def do_PUT(self) -> None:
        self._respond(head=False)

    def do_PATCH(self) -> None:
        self._respond(head=False)

    def do_DELETE(self) -> None:
        self._respond(head=False)

    def _respond(self, *, head: bool) -> None:
        try:
            headers = header_map(list(self.headers.items()))
        except HttpError as exc:
            path = self.path.split("?", 1)[0]
            self._write(error_response(path, exc), head=head)
            return
        host, port = self.server.server_address[:2]
        response = self.server.app.handle(
            method="HEAD" if head else self.command,
            target=self.path,
            headers=headers,
            bound_host=str(host),
            bound_port=int(port),
        )
        self._write(response, head=head)

    def _write(self, response: Response, *, head: bool) -> None:
        self.close_connection = True
        self.send_response(response.status)
        for key, value in response.headers:
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        if not head and response.body:
            self.wfile.write(response.body)


def make_server(config: ServeConfig) -> FlakeServer:
    """Bind and load the corpus once. A bad file fails before ``serve_forever``."""
    if config.quarantine_path is not None:
        try:
            parse_toml(config.quarantine_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, QuarantineError) as exc:
            raise StartupError(f"quarantine file: {exc}") from exc
    app = App(config)
    try:
        app.library.snapshot()
    except HttpError as exc:
        raise StartupError(exc.message) from exc
    return FlakeServer((config.host, config.port), app)


def serve_until_signal(server: FlakeServer) -> None:
    """Serve until SIGINT, SIGTERM, or ``shutdown``. Always closes the socket."""
    restore = _bind_stop_signals(server)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        return
    finally:
        restore()
        server.server_close()


def _bind_stop_signals(server: socketserver.BaseServer) -> Callable[[], None]:
    def _stop(signum: int, _frame: object) -> None:
        del signum, _frame
        server.shutdown()

    previous: list[tuple[int, Any]] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous.append((sig, signal.getsignal(sig)))
        signal.signal(sig, _stop)

    def restore() -> None:
        for sig, handler in previous:
            signal.signal(sig, handler)

    return restore
