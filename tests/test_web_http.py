"""Protocol, host check, escaping, and the bound server."""

from __future__ import annotations

import signal
import socket
import threading
from io import BytesIO
from pathlib import Path

import pytest
from flaketriage.web.config import ServeConfig, parse_bind_host, parse_port
from flaketriage.web.errors import ConfigError, HttpError
from flaketriage.web.query import QueryError, parse_items
from flaketriage.web.security import check_host, normalize_path
from flaketriage.web.server import FlakeHandler, _bind_stop_signals, make_server

from tests.webutil import TODAY, call, install_mini, json_body, make_app


def test_parse_bind_host_and_port() -> None:
    assert parse_bind_host("127.0.0.1") == ("127.0.0.1", True)
    assert parse_bind_host("localhost") == ("localhost", True)
    assert parse_bind_host("::1") == ("::1", True)
    assert parse_bind_host("192.0.2.10") == ("192.0.2.10", False)
    with pytest.raises(ConfigError):
        parse_bind_host("0.0.0.0")
    with pytest.raises(ConfigError):
        parse_bind_host("example.com")
    with pytest.raises(ConfigError):
        parse_port(70000)
    with pytest.raises(ConfigError):
        parse_port(True)  # type: ignore[arg-type]
    assert parse_port(0) == 0


def test_host_header_and_path_rules() -> None:
    check_host("localhost:8765", bound_host="127.0.0.1", bound_port=8765, loopback=True)
    check_host("[::1]:8765", bound_host="::1", bound_port=8765, loopback=True)
    with pytest.raises(HttpError) as caught:
        check_host("evil.example:8765", bound_host="127.0.0.1", bound_port=8765, loopback=True)
    assert caught.value.status == 400
    with pytest.raises(HttpError):
        check_host("127.0.0.1:1", bound_host="127.0.0.1", bound_port=8765, loopback=True)
    with pytest.raises(HttpError):
        check_host(None, bound_host="127.0.0.1", bound_port=8765, loopback=True)
    with pytest.raises(HttpError):
        check_host("192.0.2.10:9", bound_host="192.0.2.11", bound_port=9, loopback=False)
    check_host("192.0.2.10", bound_host="192.0.2.10", bound_port=9, loopback=False)
    assert normalize_path("/flakes/") == ("/flakes", "")
    assert normalize_path("*") == ("*", "")
    with pytest.raises(HttpError):
        normalize_path("/static/../serve.css")
    with pytest.raises(HttpError):
        normalize_path("/static/%2e%2e/serve.css")
    with pytest.raises(HttpError):
        normalize_path("http://evil/api")
    with pytest.raises(QueryError):
        parse_items("a=1&a=2", frozenset({"a"}))
    with pytest.raises(QueryError):
        parse_items("nope=1", frozenset({"limit"}))


def test_security_headers_etag_and_methods() -> None:
    install_mini()
    app = make_app()
    ok = call(app, "/api/health")
    assert ok.status == 200
    headers = dict(ok.headers)
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    assert "unsafe-inline" not in policy
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    etag = headers["ETag"]
    cached = call(app, "/api/health", headers={"if-none-match": etag})
    assert cached.status == 304
    assert cached.body == b""
    weak = call(app, "/api/health", headers={"if-none-match": f"W/{etag}"})
    assert weak.status == 304
    star = call(app, "/api/health", headers={"if-none-match": "*"})
    assert star.status == 304
    again = call(app, "/api/health", headers={"if-none-match": '"nope"'})
    assert again.status == 200
    denied = call(app, "/api/health", method="POST")
    assert denied.status == 405
    assert dict(denied.headers)["Allow"] == "GET, HEAD, OPTIONS"
    # The corpus is unchanged by a rejected write.
    from flaketriage.paths import corpus_path

    before = corpus_path().read_bytes()
    assert call(app, "/api/flakes", method="PUT").status == 405
    assert corpus_path().read_bytes() == before
    assert call(app, "/api/health", method="OPTIONS").status == 204
    assert call(app, "/nope").status == 404
    hostile = call(app, "/api/health", headers={"host": "evil.example:8765"})
    assert hostile.status == 400
    assert call(app, "/static/%2e%2e/serve.css").status == 400
    assert call(app, "/api/health", headers={"content-length": "5"}).status == 400
    head = call(app, "/api/health", method="HEAD")
    assert head.status == 200
    assert head.body == b""
    assert dict(head.headers)["Content-Length"] == dict(ok.headers)["Content-Length"]


def test_html_escapes_signature_text(tmp_path: Path) -> None:
    state = install_mini()
    state["flakes"].append(
        {
            "run_id": "400",
            "job_id": "4001",
            "job": "escape",
            "date": "2026-11-02",
            "sig": "<script>alert(1)</script> price is $5",
            "raw": "<script>alert(1)</script> price is $5",
        }
    )
    state["runs"]["400"] = {"attempts": 2, "created": "2026-11-02"}
    from flaketriage.store import save_state

    save_state(state)
    app = make_app()
    page = call(app, "/flakes/4001")
    assert page.status == 200
    text = page.body.decode("utf-8")
    assert "<script>alert" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "price is $5" in text
    assert 'src="/static/serve.js"' in text
    assert "unsafe-inline" not in dict(page.headers)["Content-Security-Policy"]
    style = call(app, "/static/serve.css")
    assert style.status == 200
    assert dict(style.headers)["Content-Type"].startswith("text/css")
    assert call(app, "/static/missing.css").status == 404
    assert call(app, "/favicon.ico").status == 204


def test_workspace_override_cannot_escape(tmp_path: Path) -> None:
    install_mini()
    secret = tmp_path.parent / "flaketriage-outside-secret.txt"
    secret.write_text("SECRET-CSS", encoding="utf-8")
    (tmp_path / "serve.css").symlink_to(secret)
    app = make_app()
    response = call(app, "/static/serve.css")
    assert response.status == 403
    assert b"SECRET-CSS" not in response.body
    huge = tmp_path / "serve.js"
    huge.write_bytes(b"a" * (256 * 1024 + 10))
    # The css symlink is still there; js is a regular oversized file.
    blocked = call(app, "/static/serve.js")
    assert blocked.status == 500


def test_broken_template_still_returns_a_page(tmp_path: Path) -> None:
    install_mini()
    (tmp_path / "serve.html.tmpl").write_text("<html>$title only</html>", encoding="utf-8")
    page = call(make_app(), "/")
    assert page.status == 200
    assert b"example/repo" in page.body


def test_tail_of_a_long_log_is_what_gets_diffed(tmp_path: Path) -> None:
    install_mini()
    logs = tmp_path / "logs"
    logs.mkdir()
    filler = b"x" * (1_048_576 + 100)
    fail = b"ONLY_AT_START\n" + filler + b"\nnot ok 1 | marker\nunique tail failed here\n"
    (logs / "9401.fail.log").write_bytes(fail)
    (logs / "9401.pass.log").write_text("ok\n", encoding="utf-8")
    body = json_body(call(make_app(logs_path=logs), "/api/diffs/9401"))
    assert body["truncated"] is True
    assert any("unique tail" in line for line in body["lines"])
    assert not any("ONLY_AT_START" in line for line in body["lines"])


def test_handler_parses_a_real_request() -> None:
    install_mini()
    app = make_app()

    class _Server:
        def __init__(self) -> None:
            self.app = app
            self.server_address = ("127.0.0.1", 8765)

    handler = FlakeHandler.__new__(FlakeHandler)
    handler.server = _Server()  # type: ignore[assignment]
    handler.client_address = ("127.0.0.1", 9)
    handler.rfile = BytesIO(
        b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:8765\r\nConnection: close\r\n\r\n"
    )
    handler.wfile = BytesIO()
    handler.handle_one_request()
    raw = handler.wfile.getvalue()
    assert raw.startswith(b"HTTP/1.1 200 ")
    assert b'"read_only": true' in raw
    posted = FlakeHandler.__new__(FlakeHandler)
    posted.server = handler.server
    posted.client_address = ("127.0.0.1", 9)
    posted.rfile = BytesIO(b"POST /api/flakes HTTP/1.1\r\nHost: 127.0.0.1:8765\r\n\r\n")
    posted.wfile = BytesIO()
    posted.handle_one_request()
    assert posted.wfile.getvalue().startswith(b"HTTP/1.1 405 ")


def test_loopback_server_accepts_one_connection() -> None:
    install_mini()
    config = ServeConfig(
        host="127.0.0.1",
        port=0,
        today=TODAY,
        allow_remote=False,
        loopback=True,
        quarantine_path=None,
        issues_path=None,
        logs_path=None,
        load_state=__import__("flaketriage.store", fromlist=["load_state"]).load_state,
    )
    server = make_server(config)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        host, port = server.server_address[:2]
        assert host == "127.0.0.1"
        sock = socket.socket()
        sock.settimeout(5)
        sock.connect((host, port))
        sock.sendall(
            f"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
        )
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        sock.close()
        assert data.startswith(b"HTTP/1.1 200 ")
        assert b'"read_only": true' in data
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def test_stop_signal_calls_shutdown() -> None:
    install_mini()
    server = make_server(
        ServeConfig(
            host="127.0.0.1",
            port=0,
            today=TODAY,
            allow_remote=False,
            loopback=True,
            quarantine_path=None,
            issues_path=None,
            logs_path=None,
            load_state=__import__("flaketriage.store", fromlist=["load_state"]).load_state,
        )
    )
    calls: list[str] = []
    server.shutdown = lambda: calls.append("stop")  # type: ignore[method-assign]
    previous = signal.getsignal(signal.SIGINT)
    restore = _bind_stop_signals(server)
    try:
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)
        handler(signal.SIGINT, None)
        assert calls == ["stop"]
    finally:
        restore()
        server.server_close()
        assert signal.getsignal(signal.SIGINT) == previous
