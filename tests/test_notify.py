"""Notification sinks, dedup, digests, and the notify command.

The suite never lets a test open a socket. Webhook delivery is a fake
opener, and the real opener is asserted to trip the network guard.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes
from pathlib import Path
from typing import Any, Self

import pytest
from flaketriage import cli
from flaketriage.notify.config import load_config
from flaketriage.notify.deliver import format_report, run
from flaketriage.notify.send import NotifyError, _NoRedirect, post_json, redact_url
from flaketriage.notify.state import StateError, load_dedup, parse_duration
from flaketriage.policy import Tracked

TODAY = date(2026, 8, 27)
NOW = datetime(2026, 8, 27, 12, 0, tzinfo=UTC)
HEALTH = "not ok |N| podman healthcheck"
SECRET = "https://hooks.example/services/T00/SECRETTOKEN"


def _flake(run_id: str, job: str = "linux") -> dict[str, object]:
    return {
        "sig": HEALTH,
        "date": "2026-08-27",
        "job": job,
        "raw": HEALTH,
        "run_id": run_id,
        "job_id": run_id,
        "path": "test/system/healthcheck.bats",
    }


def _state() -> dict[str, object]:
    runs = {str(i): {"attempts": 1, "created": "2026-08-27"} for i in range(1, 6)}
    flakes = [_flake(str(i)) for i in range(1, 4)]
    return {"repo": "acme/widgets", "workflow": "ci.yml", "flakes": flakes, "runs": runs}


def _files(directory: Path, *, batch: str = "0s", mode: str = "each", extra: str = "") -> Path:
    policy = directory / "policy.toml"
    policy.write_text(
        """\
version = 1
[defaults]
min_count = 2
min_rate = 0.0
[[rules]]
name = "rate-gate"
action = "quarantine"
when = "rate"
severity = "high"
""",
        encoding="utf-8",
    )
    config = directory / "notify.toml"
    config.write_text(
        f"""\
version = 1
policy = "policy.toml"

[select]
actions = ["quarantine", "release", "notify"]
min_severity = "low"

[dedup]
window = "24h"
key = "{{{{ sink }}}}|{{{{ event.action }}}}|{{{{ event.signature }}}}"

[digest]
mode = "{mode}"
group_by = "owner"
max_items = 20
batch_window = "{batch}"

[[sinks]]
name = "oncall"
type = "slack"
url = "{SECRET}"
min_severity = "high"

[[sinks]]
name = "drafts"
type = "github"
output = "reports/notify-comments.md"

[[sinks]]
name = "mail"
type = "email"
from = "flaketriage@example.com"
to = ["triage@example.com"]
output_dir = "reports/notify-mail"

[[sinks]]
name = "card"
type = "teams"
url_env = "FLAKETRIAGE_TEAMS_WEBHOOK"
format = "messagecard"
{extra}
""",
        encoding="utf-8",
    )
    return config


class _Response:
    def __init__(self, status: int = 204, body: bytes = b"ok") -> None:
        self.status = status
        self._body = body

    def read(self, _limit: int) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


def test_duration_and_redaction() -> None:
    assert parse_duration("24h") == timedelta(hours=24)
    assert parse_duration("0s") == timedelta(0)
    with pytest.raises(StateError, match="12h"):
        parse_duration("12 hours")
    assert redact_url(SECRET) == "https://hooks.example/…"
    assert SECRET not in redact_url(SECRET)


def test_real_webhook_opener_is_blocked_by_the_suite_guard() -> None:
    with pytest.raises(AssertionError, match="network"):
        post_json("https://example.com/hook/SECRET", b"{}")


def test_insecure_url_and_redirects_are_refused() -> None:
    with pytest.raises(NotifyError, match="https"):
        post_json("http://hooks.example/SECRET", b"{}")
    with pytest.raises(NotifyError, match="redirect"):
        _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://elsewhere/SECRET")  # type: ignore[arg-type]
    with pytest.raises(NotifyError, match="username"):
        post_json("https://user:password@hooks.example/hook", b"{}")


def test_dry_run_renders_every_sink_and_writes_nothing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLAKETRIAGE_TEAMS_WEBHOOK", "https://teams.example/webhook/SECRET")
    config = load_config(_files(workspace))
    calls: list[object] = []

    def opener(*_args: object, **_kwargs: object) -> _Response:
        calls.append(_args)
        return _Response()

    report = run(config, _state(), today=TODAY, now=NOW, send=False, flush=False, opener=opener)
    text = format_report(report)
    assert report.dry_run
    assert report.ok
    assert calls == []
    assert "SECRET" not in text
    assert "https://hooks.example/" in text
    assert "$FLAKETRIAGE_TEAMS_WEBHOOK" not in text
    assert "https://teams.example/" in text
    assert "Drafts only" in text
    assert "does not" in text
    assert "create or edit issues" in text
    assert not (workspace / "data" / "notify-state.json").exists()
    assert not (workspace / "reports" / "notify-comments.md").exists()
    slack = next(item for item in report.outbound if item.sink == "oncall")
    payload = json.loads(slack.body)
    assert payload["blocks"][0]["type"] == "header"
    assert "rate-gate" in slack.body
    mail = next(item for item in report.outbound if item.sink == "mail")
    parsed = message_from_bytes(mail.body.encode("utf-8"))
    assert parsed["To"] == "triage@example.com"
    assert parsed["From"] == "flaketriage@example.com"
    assert "rate-gate" in mail.body
    assert parsed["Message-ID"].startswith("<flaketriage-")


def test_send_posts_once_and_dedup_suppresses_the_second(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLAKETRIAGE_TEAMS_WEBHOOK", "https://teams.example/webhook/SECRET")
    config = load_config(_files(workspace))
    seen: list[tuple[str, bytes]] = []

    def opener(request: Any, timeout: float = 0) -> _Response:
        seen.append((request.full_url, request.data))
        assert timeout == 10
        return _Response(status=204)

    first = run(config, _state(), today=TODAY, now=NOW, send=True, flush=False, opener=opener)
    assert first.ok
    assert len(seen) == 2
    assert all(item[0].startswith("https://") for item in seen)
    assert (workspace / "reports" / "notify-comments.md").is_file()
    assert "Nothing below has been posted" in (
        workspace / "reports" / "notify-comments.md"
    ).read_text(encoding="utf-8")
    assert list((workspace / "reports" / "notify-mail").glob("*.eml"))
    book = load_dedup(workspace / "data" / "notify-state.json")
    assert book.records
    seen.clear()
    second = run(
        config,
        _state(),
        today=TODAY,
        now=NOW + timedelta(hours=1),
        send=True,
        flush=False,
        opener=opener,
    )
    assert seen == []
    assert second.suppressed
    assert "last sent 2026-08-27T12:00:00Z" in second.suppressed[0]
    later = run(
        config,
        _state(),
        today=TODAY,
        now=NOW + timedelta(hours=24),
        send=True,
        flush=False,
        opener=opener,
    )
    assert later.outbound
    assert seen


def test_digest_holds_until_the_window_elapses_or_flush(workspace: Path) -> None:
    config = load_config(_files(workspace, batch="6h", mode="digest"))
    seen: list[int] = []

    def opener(request: object, timeout: float = 0) -> _Response:
        del request, timeout
        seen.append(1)
        return _Response()

    held = run(config, _state(), today=TODAY, now=NOW, send=True, flush=False, opener=opener)
    assert seen == []
    assert held.held
    assert (workspace / "data" / "notify-pending.json").is_file()
    flushed = run(
        config,
        _state(),
        today=TODAY,
        now=NOW + timedelta(hours=6),
        send=True,
        flush=False,
        opener=opener,
    )
    assert seen
    assert any(item.kind == "slack" and "events" in item.body for item in flushed.outbound)


def test_failed_post_does_not_record_dedup(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FLAKETRIAGE_TEAMS_WEBHOOK", raising=False)
    config = load_config(_files(workspace))

    def opener(request: object, timeout: float = 0) -> _Response:
        del request, timeout
        return _Response(status=500)

    report = run(
        config,
        _state(),
        today=TODAY,
        now=NOW,
        send=True,
        flush=False,
        only_sinks=frozenset({"oncall"}),
        opener=opener,
    )
    assert not report.ok
    assert "HTTP 500" in report.failures[0]
    book = load_dedup(workspace / "data" / "notify-state.json")
    assert book.records == {}


def test_unset_env_and_bad_mailbox(workspace: Path) -> None:
    config = load_config(_files(workspace))
    report = run(
        config,
        _state(),
        today=TODAY,
        now=NOW,
        send=True,
        flush=False,
        only_sinks=frozenset({"card"}),
        opener=lambda *_args, **_kwargs: _Response(),
    )
    assert not report.ok
    assert "FLAKETRIAGE_TEAMS_WEBHOOK" in report.failures[0]
    bad = workspace / "mail.toml"
    (workspace / "policy.toml").write_text(
        "version = 1\n[defaults]\nmin_count = 1\nmin_rate = 0.0\n"
        '[[rules]]\nname = "rate-gate"\naction = "quarantine"\n',
        encoding="utf-8",
    )
    bad.write_text(
        """\
version = 1
policy = "policy.toml"
[[sinks]]
name = "mail"
type = "email"
from = "flaketriage@example.com"
to = ["@oncall"]
output_dir = "reports/notify-mail"
""",
        encoding="utf-8",
    )
    mailed = load_config(bad)
    with pytest.raises(NotifyError, match="not a mailbox"):
        run(mailed, _state(), today=TODAY, now=NOW, send=True, flush=False)


def test_config_errors_are_collected(workspace: Path) -> None:
    path = workspace / "bad.toml"
    path.write_text(
        """\
version = 9
policy = "missing.toml"
[select]
actions = ["ship"]
[dedup]
window = "noon"
[[sinks]]
name = "oncall"
type = "pager"
""",
        encoding="utf-8",
    )
    with pytest.raises(NotifyError, match="version"):
        load_config(path)


def test_corrupt_dedup_file_is_kept(workspace: Path) -> None:
    path = workspace / "data" / "notify-state.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    config = load_config(_files(workspace))
    with pytest.raises(StateError, match="notify-state.json"):
        run(config, _state(), today=TODAY, now=NOW, send=False, flush=False)
    assert path.read_text(encoding="utf-8") == "{"


def test_release_is_notified_when_the_list_tracks_it(workspace: Path) -> None:
    policy = workspace / "policy.toml"
    policy.write_text(
        """\
version = 1
[defaults]
anchor = "today"
min_count = 1
min_rate = 0.0
clean_runs = 1
[[rules]]
name = "release-clean"
action = "release"
when = "clean"
""",
        encoding="utf-8",
    )
    config_path = workspace / "notify.toml"
    config_path.write_text(
        """\
version = 1
policy = "policy.toml"
[dedup]
window = "0s"
[[sinks]]
name = "drafts"
type = "github"
output = "reports/notify-comments.md"
""",
        encoding="utf-8",
    )
    state = {
        "repo": "acme/widgets",
        "workflow": "ci.yml",
        "flakes": [
            {
                "sig": HEALTH,
                "date": "2026-08-01",
                "job": "linux",
                "raw": HEALTH,
                "run_id": "1",
                "job_id": "1",
            }
        ],
        "runs": {
            "1": {"attempts": 1, "created": "2026-08-01"},
            "2": {"attempts": 1, "created": "2026-08-27"},
        },
    }
    report = run(
        load_config(config_path),
        state,
        today=TODAY,
        now=NOW,
        send=False,
        flush=False,
        tracked=(Tracked(HEALTH, ("linux",), "test"),),
    )
    assert report.considered == 1
    assert "release" in report.outbound[0].body


def test_cli_dry_run_is_the_default_and_send_is_explicit(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace)
    data = workspace / "data"
    data.mkdir(exist_ok=True)
    (data / "corpus.json").write_text(json.dumps(_state()), encoding="utf-8")
    monkeypatch.chdir(workspace)
    assert cli.main(["notify", "--today", "2026-08-27", "--now", "2026-08-27T12:00:00Z"]) == 0
    dry = capsys.readouterr().out
    assert dry.startswith("notify: dry-run")
    assert "SECRET" not in dry
    assert not (workspace / "reports" / "notify-comments.md").exists()

    def opener(request: object, timeout: float = 0) -> _Response:
        del request, timeout
        return _Response()

    monkeypatch.setattr("flaketriage.notify.deliver.post_json", opener)
    monkeypatch.setenv("FLAKETRIAGE_TEAMS_WEBHOOK", "https://teams.example/webhook/SECRET")
    assert (
        cli.main(
            [
                "notify",
                "--send",
                "--today",
                "2026-08-27",
                "--now",
                "2026-08-27T12:00:00Z",
                "--sink",
                "drafts",
            ]
        )
        == 0
    )
    sent = capsys.readouterr().out
    assert "notify: sent" in sent
    assert (workspace / "reports" / "notify-comments.md").is_file()
    assert cli.main(["notify", "--send", "--dry-run"]) == 2
    assert cli.main(["notify", "--now", "noon"]) == 2


def test_adaptive_card_and_webhook_body_and_local_http() -> None:
    from flaketriage.notify.sinks import context_for, render_teams, render_webhook

    event = {
        "job": "linux",
        "signature": HEALTH,
        "action": "quarantine",
        "rule": "rate-gate",
        "severity": "high",
        "bucket": "test",
        "owners": ["@oncall"],
        "owners_text": "@oncall",
        "paths": ["test/system/healthcheck.bats"],
        "count": 3,
        "runs": 10,
        "rate": 0.3,
        "rate_percent": "30.00",
        "clean_runs": 0,
        "window_start": "2026-08-27",
        "window_end": "2026-08-27",
        "first_seen": "2026-08-27",
        "last_seen": "2026-08-27",
        "reason": "3 flakes in 10 runs",
        "note": "",
        "repo": "acme/widgets",
        "workflow": "ci.yml",
        "rerun": 2,
        "corroborated": 1,
        "links": ["https://github.com/acme/widgets/actions/runs/1/job/1"],
        "ttl_days": 14,
    }
    context = context_for([event], sink="card", now=NOW)
    card = json.loads(
        render_teams(
            [event], context, title=None, text=None, digest_text=None, card="adaptive"
        ).body
    )
    assert card["attachments"][0]["content"]["type"] == "AdaptiveCard"
    body = render_webhook(
        [event],
        context,
        body='{"ok": true, "n": {{ count }}}',
    )
    assert json.loads(body.body)["n"] == 1
    with pytest.raises(NotifyError, match="not JSON"):
        render_webhook([event], context, body="not-json {{ count }}")

    def opener(request: Any, timeout: float = 0) -> _Response:
        assert request.full_url.startswith("http://127.0.0.1")
        assert timeout == 1
        return _Response(status=200)

    assert post_json("http://127.0.0.1:9/hook", b"{}", timeout=1, opener=opener) == 200
    with pytest.raises(NotifyError, match="greater than 0"):
        post_json("https://hooks.example/hook", b"{}", timeout=0, opener=opener)

    def boom(request: Any, timeout: float = 0) -> _Response:
        del request, timeout
        raise TimeoutError(f"timed out talking to {SECRET}")

    with pytest.raises(NotifyError, match="https://hooks.example/") as caught:
        post_json(SECRET, b"{}", opener=boom)
    assert "SECRETTOKEN" not in str(caught.value)


def test_cli_errors_name_the_file(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(workspace)
    assert cli.main(["policy", "explain"]) == 1
    assert "pass a policy file" in capsys.readouterr().err
    assert cli.main(["notify"]) == 1
    assert "pass --config" in capsys.readouterr().err
    _files(workspace)
    data = workspace / "data"
    data.mkdir(exist_ok=True)
    (data / "corpus.json").write_text("{", encoding="utf-8")
    assert cli.main(["policy", "check", "--today", "2026-08-01"]) == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert cli.main(["notify", "--today", "2026-08-27", "--now", "2026-08-28T00:00:00Z"]) == 1
    assert "different dates" in capsys.readouterr().err
    assert cli.main(["notify", "--today", "2026-08-27"]) == 1
    assert cli.main(["policy", "explain", "--quarantine", "missing.toml"]) == 1
    assert "no such file" in capsys.readouterr().err


def test_examples_load() -> None:
    root = Path(__file__).resolve().parents[1] / "examples"
    from flaketriage.notify.config import load_config
    from flaketriage.policy import load_policy

    load_policy(root / "policy.toml")
    load_config(root / "notify.toml")


def test_policy_command_exits_for_a_quarantine(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace)
    data = workspace / "data"
    data.mkdir(exist_ok=True)
    (data / "corpus.json").write_text(json.dumps(_state()), encoding="utf-8")
    monkeypatch.chdir(workspace)
    assert cli.main(["policy", "explain", "--today", "2026-08-27", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["quarantine"] == 1
    assert cli.main(["policy", "check", "--today", "2026-08-27"]) == 1
    text = capsys.readouterr().out
    assert "rule: rate-gate" in text
    assert "job linux" in text
    assert cli.main(["policy"]) == 2


def test_quarantine_policy_flag_writes_a_list_check_can_read(
    workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace)
    data = workspace / "data"
    data.mkdir(exist_ok=True)
    (data / "corpus.json").write_text(json.dumps(_state()), encoding="utf-8")
    monkeypatch.chdir(workspace)
    out = workspace / "list.toml"
    assert (
        cli.main(
            [
                "quarantine",
                "--policy",
                "policy.toml",
                "--no-issues",
                "--today",
                "2026-08-27",
                "-o",
                str(out),
            ]
        )
        == 0
    )
    text = out.read_text(encoding="utf-8")
    assert "rule rate-gate" in text
    assert HEALTH in text
    assert cli.main(["quarantine", "--policy", "policy.toml", "--since", "2026-08-01"]) == 1
    assert "do not combine" in capsys.readouterr().err
    assert (
        cli.main(
            ["quarantine", "check", str(out), "--today", "2026-08-27", "--policy", "policy.toml"]
        )
        == 0
    )
