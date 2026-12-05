"""The GitLab HTTP client: pagination, retries, redirects, and trace caps."""

from __future__ import annotations

import json
import ssl
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from flaketriage.gh import Forbidden, RateLimited, TransientError
from flaketriage.providers.gitlab.http import (
    TRACE_MARK,
    TraceBuffer,
    Transport,
    encode_params,
    next_page,
    redact,
    require_get,
    resolve_token,
    retry_after_seconds,
    ssl_context_from_env,
    timeout_from_env,
    trace_bounds,
    trace_max_from_env,
)
from flaketriage.providers.gitlab.url import parse_base_url

from tests.fakegitlab import FakeGitLab, json_response


def _transport(routes: dict[str, Any], **kwargs: Any) -> tuple[Transport, FakeGitLab]:
    instance = parse_base_url("https://gitlab.example.com")
    fake = FakeGitLab(routes)
    transport = Transport(
        instance.api_root,
        instance.origin,
        token="secret-token",
        urlopen=fake.urlopen,
        sleep=fake.sleep,
        now=lambda: fake.now,
        roll=lambda: 0.0,
        tries=3,
        ssl_context=ssl.create_default_context(),
        trace_max=kwargs.pop("trace_max", 200),
        **kwargs,
    )
    return transport, fake


def test_get_sends_the_token_as_a_header_and_not_in_the_url() -> None:
    transport, fake = _transport({"/projects/9": {"id": 9, "name": "widgets"}})
    assert transport.get_json("/projects/9") == {"id": 9, "name": "widgets"}
    assert fake.methods == ["GET"]
    assert "secret-token" not in fake.urls[0]
    sent = fake.header_log[0]
    assert sent.get("private-token") == "secret-token"
    assert "secret-token" not in sent.get("user-agent", "")


def test_a_missing_resource_is_none_and_is_not_retried() -> None:
    transport, fake = _transport({"/projects/9": None})
    assert transport.get_json("/projects/9") is None
    assert len(fake.urls) == 1
    assert fake.slept == []


def test_a_401_names_the_token_variable_and_does_not_retry() -> None:
    transport, fake = _transport({"/projects/9": 401})
    with pytest.raises(SystemExit, match="GITLAB_TOKEN"):
        transport.get_json("/projects/9")
    assert len(fake.urls) == 1


def test_a_403_names_the_scope_and_does_not_retry() -> None:
    transport, fake = _transport({"/projects/9": 403})
    with pytest.raises(Forbidden, match="read_api"):
        transport.get_json("/projects/9")
    assert len(fake.urls) == 1
    assert fake.slept == []


def test_a_502_is_retried_then_raised_with_the_try_count() -> None:
    transport, fake = _transport({"/projects/9": 502})
    with pytest.raises(TransientError, match="after 3 tries"):
        transport.get_json("/projects/9")
    assert len(fake.urls) == 3
    assert fake.slept == [5.0, 5.0]


def test_a_429_uses_retry_after_then_succeeds() -> None:
    calls = {"n": 0}

    def route(_url: str) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return json_response({"message": "rate limit"}, {"Retry-After": "2"}, status=429)
        return {"id": 9, "ok": True}

    transport, fake = _transport({"/projects/9": route})
    assert transport.get_json("/projects/9") == {"id": 9, "ok": True}
    assert fake.slept == [2.0]


def test_remaining_zero_waits_until_reset_before_the_next_request() -> None:
    def route(url: str) -> Any:
        if url.endswith("/projects/1"):
            return json_response(
                {"id": 1}, {"RateLimit-Remaining": "0", "RateLimit-Reset": "1700000030"}
            )
        return {"id": 2}

    transport, fake = _transport({"/projects/1": route, "/projects/2": route})
    assert transport.get_json("/projects/1") == {"id": 1}
    assert transport.get_json("/projects/2") == {"id": 2}
    assert fake.slept == [30.0]


def test_a_long_rate_limit_reset_is_not_waited_out() -> None:
    transport, _fake = _transport(
        {
            "/projects/1": json_response(
                {"id": 1},
                {"RateLimit-Remaining": "0", "RateLimit-Reset": "1700000500"},
            )
        }
    )
    transport.get_json("/projects/1")
    with pytest.raises(RateLimited, match="longer than"):
        transport.get_json("/projects/1")


def test_pagination_follows_a_link_header_and_stops() -> None:
    def route(url: str) -> Any:
        if "page=2" in url:
            return [{"id": 2}]
        return json_response(
            [{"id": 1}],
            {"Link": '<https://gitlab.example.com/api/v4/projects/9/pipelines?page=2>; rel="next"'},
        )

    transport, fake = _transport({"/projects/9/pipelines": route})
    assert list(transport.paginate("/projects/9/pipelines", {"per_page": 100})) == [
        {"id": 1},
        {"id": 2},
    ]
    assert len(fake.urls) == 2
    assert "secret-token" not in fake.urls[1]


def test_x_next_page_is_followed_when_there_is_no_link() -> None:
    def route(url: str) -> Any:
        page = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
        if page == "2":
            return [{"id": 2}]
        return json_response([{"id": 1}], {"X-Next-Page": "2"})

    transport, _fake = _transport({"/projects/9/pipelines": route})
    assert [item["id"] for item in transport.paginate("/projects/9/pipelines", {})] == [1, 2]


def test_a_next_link_on_another_host_is_refused() -> None:
    transport, fake = _transport(
        {
            "/projects/9/pipelines": json_response(
                [{"id": 1}],
                {"Link": '<https://evil.example/api/v4/projects/9/pipelines?page=2>; rel="next"'},
            )
        }
    )
    with pytest.raises(Forbidden, match="another host"):
        list(transport.paginate("/projects/9/pipelines", {}))
    assert len(fake.urls) == 1


def test_a_redirect_on_the_same_host_is_followed_and_one_off_host_is_not() -> None:
    def same(url: str) -> Any:
        if url.endswith("/final"):
            return {"id": 3}
        return json_response(
            {}, {"Location": "https://gitlab.example.com/api/v4/final"}, status=302
        )

    transport, _fake = _transport({"/start": same, "/final": same})
    assert transport.get_json("/start") == {"id": 3}

    def away(_url: str) -> Any:
        return json_response({}, {"Location": "https://evil.example/api/v4/projects/1"}, status=302)

    transport, fake = _transport({"/start": away})
    with pytest.raises(Forbidden, match="another host"):
        transport.get_json("/start")
    assert all("evil.example" not in url for url in fake.urls)


def test_an_object_where_a_page_list_was_required_is_an_error() -> None:
    transport, _fake = _transport({"/projects/9/pipelines": {"id": 1}})
    with pytest.raises(Exception, match="want a list"):
        list(transport.paginate("/projects/9/pipelines", {}))


def test_non_json_is_retried() -> None:
    transport, fake = _transport({"/projects/9": "not-json"})
    with pytest.raises(TransientError, match="non-JSON"):
        transport.get_json("/projects/9")
    assert len(fake.urls) == 3


def test_a_trace_over_the_cap_keeps_the_head_and_the_tail() -> None:
    body = b"H" * 40 + b"M" * 200 + b"TAIL-SUMMARY"
    transport, _fake = _transport({"/projects/9/jobs/3/trace": body}, trace_max=100)
    text = transport.get_text("/projects/9/jobs/3/trace")
    assert text is not None
    assert "flaketriage: trace truncated" in text
    assert text.startswith("H")
    assert text.endswith("TAIL-SUMMARY")
    assert "M" * 200 not in text


def test_a_short_trace_is_not_rewritten() -> None:
    transport, _fake = _transport({"/projects/9/jobs/3/trace": "FAILED tests/test_a.py::test_b\n"})
    assert transport.get_text("/projects/9/jobs/3/trace") == "FAILED tests/test_a.py::test_b\n"


def test_a_token_echoed_in_an_error_body_is_redacted() -> None:
    transport, _fake = _transport(
        {"/projects/9": json_response({"message": "bad secret-token"}, status=400)}
    )
    with pytest.raises(Exception, match="redacted") as raised:
        transport.get_json("/projects/9")
    assert "secret-token" not in str(raised.value)


def test_require_get_refuses_writes() -> None:
    require_get("GET")
    with pytest.raises(Exception, match="read-only"):
        require_get("POST")
    with pytest.raises(Exception, match="read-only"):
        require_get("DELETE")


def test_trace_buffer_and_header_helpers() -> None:
    buffer = TraceBuffer(10, 4, 3)
    buffer.add(b"abcdefghijklmnopqrstuvwxyz")
    assert buffer.truncated
    assert buffer.finish() == b"abcd" + TRACE_MARK + b"xyz"
    short = TraceBuffer(10, 4, 3)
    short.add(b"abcdef")
    assert short.finish() == b"abcdef"
    assert trace_bounds(100)[0] + trace_bounds(100)[1] <= 100
    assert encode_params({"include_retried": True, "page": 2, "skip": None}) == (
        "include_retried=true&page=2"
    )
    headers = {
        "link": '<https://gitlab.example.com/api/v4/p?page=2>; rel="next", '
        '<https://gitlab.example.com/api/v4/p?page=1>; rel="first"'
    }
    assert next_page(headers, "https://gitlab.example.com/api/v4/p") == (
        "https://gitlab.example.com/api/v4/p?page=2"
    )
    assert next_page({"x-next-page": "3"}, "https://gitlab.example.com/api/v4/p?per_page=100") == (
        "https://gitlab.example.com/api/v4/p?per_page=100&page=3"
    )
    assert next_page({}, "https://gitlab.example.com/api/v4/p") is None
    assert retry_after_seconds("4", 0) == 4
    assert retry_after_seconds("not-a-date", 0) is None
    assert redact("token secret", ["secret"]) == "token [redacted]"


def test_a_connection_error_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    def boom(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError("dropped")

    instance = parse_base_url("https://gitlab.example.com")
    slept: list[float] = []
    transport = Transport(
        instance.api_root,
        instance.origin,
        token="secret-token",
        urlopen=boom,
        sleep=slept.append,
        now=lambda: 0.0,
        roll=lambda: 0.0,
        tries=2,
        ssl_context=ssl.create_default_context(),
    )
    with pytest.raises(TransientError, match="dropped"):
        transport.get_json("/projects/1")
    assert slept == [5.0]


def test_token_resolution_uses_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_JOB_TOKEN", "job-secret")
    assert resolve_token(None, None) == ("JOB-TOKEN", "job-secret")
    monkeypatch.setenv("GITLAB_TOKEN", "oauth-token")
    monkeypatch.setenv("GITLAB_TOKEN_TYPE", "bearer")
    assert resolve_token(None, None) == ("Authorization", "Bearer oauth-token")
    monkeypatch.setenv("GITLAB_TOKEN_TYPE", "write")
    with pytest.raises(SystemExit, match="GITLAB_TOKEN_TYPE"):
        resolve_token(None, None)
    monkeypatch.delenv("GITLAB_TOKEN")
    monkeypatch.delenv("GITLAB_TOKEN_TYPE")
    monkeypatch.delenv("CI_JOB_TOKEN")
    with pytest.raises(SystemExit, match="GITLAB_TOKEN"):
        Transport(
            "https://gitlab.example.com/api/v4",
            "https://gitlab.example.com",
            token=None,
            urlopen=lambda *_a, **_k: None,
            sleep=lambda _s: None,
            now=lambda: 0.0,
            ssl_context=ssl.create_default_context(),
        ).get_json("/projects/1")


def test_timeout_and_ca_env_are_checked(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setenv("GITLAB_HTTP_TIMEOUT", "nope")
    with pytest.raises(SystemExit, match="GITLAB_HTTP_TIMEOUT"):
        timeout_from_env()
    monkeypatch.setenv("GITLAB_HTTP_TIMEOUT", "0")
    with pytest.raises(SystemExit, match="GITLAB_HTTP_TIMEOUT"):
        timeout_from_env()
    monkeypatch.setenv("GITLAB_TRACE_MAX_BYTES", "10")
    with pytest.raises(SystemExit, match="GITLAB_TRACE_MAX_BYTES"):
        trace_max_from_env()
    monkeypatch.setenv("GITLAB_CA_BUNDLE", str(tmp_path / "missing.pem"))
    with pytest.raises(SystemExit, match="not a file"):
        ssl_context_from_env()


def test_json_bytes_round_trip_helper() -> None:
    # Guard the helper the pagination tests return, so a header survives.
    response = json_response([1], {"X-Next-Page": "2"})
    assert json.loads(response.read()) == [1]
    assert response.headers["x-next-page"] == "2"
