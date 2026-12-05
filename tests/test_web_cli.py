"""``flaketriage serve`` flags. The serving loop is not left running."""

from __future__ import annotations

import json

import pytest
from flaketriage import cli
from flaketriage.commands import serve as serve_cmd
from flaketriage.paths import corpus_path
from flaketriage.web.server import serve_until_signal

from tests.webutil import TODAY, install_mini


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["serve", "-h"]) == 0
    text = capsys.readouterr().out
    assert "does not call GitHub" in text
    assert "--today" in text
    assert "--allow-remote" in text


def test_bad_flags_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["serve", "--today", "nope"]) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2
    assert cli.main(["serve", "--host", "192.0.2.10"]) == 2
    assert cli.main(["serve", "--port", "-1"]) == 2
    assert cli.main(["serve", "--port", "nope"]) == 2
    assert cli.main(["serve", "--quarantine", "missing.toml"]) == 2
    assert cli.main(["serve", "--logs", "missing-dir"]) == 2


def test_bad_corpus_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    corpus_path().parent.mkdir(parents=True, exist_ok=True)
    corpus_path().write_text("{", encoding="utf-8")
    assert cli.main(["serve", "--today", "2026-12-04", "--port", "0"]) == 1
    assert "corpus" in capsys.readouterr().err


def test_bad_issues_file_exits_1(capsys: pytest.CaptureFixture[str], tmp_path) -> None:
    install_mini()
    path = tmp_path / "issues.json"
    path.write_text('{"not": "a list"}', encoding="utf-8")
    code = cli.main(["serve", "--today", "2026-12-04", "--port", "0", "--issues", str(path)])
    assert code == 1
    assert "issues" in capsys.readouterr().err


def test_run_prints_the_bound_url(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    install_mini()
    seen: dict[str, object] = {}

    def stop(server: object) -> None:
        seen["server"] = server
        server.server_close()  # type: ignore[attr-defined]

    monkeypatch.setattr(serve_cmd, "serve_until_signal", stop)
    assert cli.main(["serve", "--port", "0", "--today", TODAY.isoformat()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("serving http://127.0.0.1:")
    assert seen["server"] is not None


def test_remote_bind_failure_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    install_mini()
    code = cli.main(
        ["serve", "--host", "203.0.113.9", "--allow-remote", "--today", "2026-12-04", "--port", "9"]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "203.0.113.9" in err


def test_keyboard_interrupt_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    install_mini()
    from flaketriage.store import load_state
    from flaketriage.web.config import ServeConfig
    from flaketriage.web.server import make_server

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
            load_state=load_state,
        )
    )

    def interrupt(poll_interval: float = 0.5) -> None:
        del poll_interval
        raise KeyboardInterrupt

    monkeypatch.setattr(server, "serve_forever", interrupt)
    serve_until_signal(server)


def test_serve_until_signal_restores_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    install_mini()
    from flaketriage.store import load_state
    from flaketriage.web.config import ServeConfig
    from flaketriage.web.server import make_server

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
            load_state=load_state,
        )
    )
    monkeypatch.setattr(server, "serve_forever", lambda poll_interval=0.5: None)
    serve_until_signal(server)


def test_quarantine_file_is_audited(tmp_path) -> None:
    install_mini()
    path = tmp_path / "quarantine.toml"
    path.write_text(
        'version = 1\nquiet_days = 21\n\n[[entry]]\nsignature = "not ok |N| podman healthcheck"\n'
        "expires = 2020-01-01\n",
        encoding="utf-8",
    )
    from tests.webutil import call, json_body, make_app

    body = json_body(call(make_app(quarantine_path=path), "/api/quarantine"))
    assert body["audit"]["loaded"] is True
    assert body["audit"]["ok"] is False
    assert body["audit"]["findings"][0]["expired"] is True


def test_empty_window_is_reported_not_a_crash() -> None:
    from flaketriage.store import empty_state, save_state

    from tests.webutil import call, json_body, make_app

    save_state(empty_state())
    body = json_body(call(make_app(), "/api/quarantine"))
    assert body["suggestion"]["available"] is False
    assert "no runs" in body["suggestion"]["error"]


def test_internal_error_stays_a_response(monkeypatch: pytest.MonkeyPatch) -> None:
    install_mini()
    from flaketriage.web import routes

    from tests.webutil import call, make_app

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(routes, "dispatch", boom)
    response = call(make_app(), "/api/health")
    assert response.status == 500
    assert json.loads(response.body)["error"] == "internal"
