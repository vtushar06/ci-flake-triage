"""Pins the log-fetch contract.

The corpus lost two weeks of signatures because a 403 from the log endpoint
was recorded as "no retrievable log". A log we are not allowed to read and a
log that does not exist are different facts and must not share a return value.
A 502 or a dropped connection is neither of those: it is retried, the same
way api() retries, and only a log that never comes back fails the run.
"""

import json
import unittest

from flaketriage import gh


class _Result:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class GhStub(unittest.TestCase):
    def setUp(self) -> None:
        self.slept: list[float] = []
        real_sleep = gh.time.sleep
        self.addCleanup(setattr, gh.time, "sleep", real_sleep)
        gh.time.sleep = lambda seconds: self.slept.append(seconds)

    def stub(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.stub_results([_Result(returncode, stdout, stderr)] * 5)

    def stub_results(self, results: list[_Result]) -> None:
        real = gh.subprocess.run
        self.addCleanup(setattr, gh.subprocess, "run", real)
        pending = list(results)
        self.calls: list[object] = []

        def run(*args: object, **_kwargs: object) -> _Result:
            self.calls.append(args)
            if len(pending) == 1:
                return pending[0]
            return pending.pop(0)

        gh.subprocess.run = run  # type: ignore[assignment]


class TestApiText(GhStub):
    PATH = "repos/o/r/actions/jobs/1/logs"

    def test_success_returns_the_log(self) -> None:
        self.stub(0, stdout="not ok 212 |220| podman healthcheck\n")
        self.assertIn("not ok 212", gh.api_text(self.PATH))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.slept, [])

    def test_missing_log_returns_none(self) -> None:
        # a superseded attempt really does have no log - that is a fact, keep it
        self.stub(1, stderr="gh: Not Found (HTTP 404)")
        self.assertIsNone(gh.api_text(self.PATH))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.slept, [])

    def test_expired_log_returns_none(self) -> None:
        self.stub(1, stderr="gh: Gone (HTTP 410)")
        self.assertIsNone(gh.api_text(self.PATH))
        self.assertEqual(len(self.calls), 1)

    def test_permission_failure_raises(self) -> None:
        # what CI actually hit: the workflow token cannot read another repo's
        # job logs, and the whole corpus quietly filled up with "no log"
        self.stub(1, stderr="gh: Resource not accessible by integration (HTTP 403)")
        with self.assertRaises(gh.ApiError) as caught:
            gh.api_text(self.PATH)
        self.assertIn("403", str(caught.exception))
        self.assertIn("PODMAN_READ_TOKEN", str(caught.exception))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.slept, [])

    def test_server_error_then_success(self) -> None:
        self.stub_results(
            [
                _Result(1, stderr="gh: Server Error (HTTP 502)"),
                _Result(0, stdout="not ok 212 |220| podman healthcheck\n"),
            ]
        )
        self.assertIn("not ok 212", gh.api_text(self.PATH))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.slept, [5])

    def test_dropped_connection_then_success(self) -> None:
        self.stub_results(
            [
                _Result(1, stderr="error connecting to api.github.com"),
                _Result(0, stdout="not ok 12 |220| podman inspect\n"),
            ]
        )
        self.assertIn("podman inspect", gh.api_text(self.PATH))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.slept, [5])

    def test_server_error_raises_when_it_persists(self) -> None:
        self.stub(1, stderr="gh: Server Error (HTTP 502)")
        with self.assertRaises(gh.TransientError) as caught:
            gh.api_text(self.PATH)
        self.assertIn("502", str(caught.exception))
        self.assertIn("after 3 tries", str(caught.exception))
        self.assertEqual(len(self.calls), 3)
        # first retry is a flat 5s; the next one is equal-jitter over 10s.
        # there is no sleep after the attempt that gives up.
        self.assertEqual(len(self.slept), 2)
        self.assertEqual(self.slept[0], 5)
        self.assertGreaterEqual(self.slept[1], 5)
        self.assertLessEqual(self.slept[1], 10)


class TestClient(unittest.TestCase):
    def test_runner_and_sleeper_are_swappable(self) -> None:
        calls: list[list[str]] = []

        def run(args: list[str], **_kwargs: object) -> _Result:
            calls.append(list(args))
            if len(calls) == 1:
                return _Result(1, stderr="gh: Server Error (HTTP 502)")
            return _Result(0, stdout='{"ok": true}')

        slept: list[float] = []
        client = gh.GitHubClient(run=run, sleep=slept.append, roll=lambda: 0.0, tries=3)
        self.assertEqual(client.api("repos/o/r"), {"ok": True})
        self.assertEqual(calls[0], ["gh", "api", "repos/o/r"])
        self.assertEqual(slept, [5.0])

    def test_later_retry_jitters_inside_the_band(self) -> None:
        self.assertEqual(gh.backoff(0, 0.0), 5.0)
        self.assertEqual(gh.backoff(0, 1.0), 5.0)
        self.assertEqual(gh.backoff(1, 0.0), 5.0)
        self.assertEqual(gh.backoff(1, 1.0), 10.0)
        self.assertEqual(gh.backoff(2, 0.0), 10.0)
        self.assertEqual(gh.backoff(3, 1.0), 40.0)
        # base * 2**4 is 80, the cap is 60, so the band is 30..60
        self.assertEqual(gh.backoff(4, 0.0), 30.0)
        self.assertEqual(gh.backoff(4, 1.0), 60.0)

    def test_rate_limit_is_retried_and_does_not_blame_the_token(self) -> None:
        slept: list[float] = []
        replies = [
            _Result(1, stderr="gh: API rate limit exceeded (HTTP 403)"),
            _Result(1, stderr="gh: API rate limit exceeded (HTTP 403)"),
            _Result(1, stderr="gh: API rate limit exceeded (HTTP 403)"),
        ]

        def run(*_args: object, **_kwargs: object) -> _Result:
            return replies.pop(0)

        client = gh.GitHubClient(run=run, sleep=slept.append, roll=lambda: 0.0, tries=3)
        with self.assertRaises(gh.RateLimited) as caught:
            client.api_text("repos/o/r/actions/jobs/1/logs")
        self.assertNotIn("PODMAN_READ_TOKEN", str(caught.exception))
        self.assertIn("rate limit", str(caught.exception).lower())
        self.assertEqual(slept, [5.0, 5.0])

    def test_auth_failure_exits_without_a_retry(self) -> None:
        def run(*_args: object, **_kwargs: object) -> _Result:
            return _Result(1, stderr="HTTP 401: Bad credentials")

        client = gh.GitHubClient(run=run, sleep=lambda _seconds: self.fail("slept"), tries=3)
        with self.assertRaises(SystemExit) as caught:
            client.api("repos/o/r")
        self.assertIn("not authenticated", str(caught.exception))

    def test_missing_binary_is_not_retried(self) -> None:
        def run(*_args: object, **_kwargs: object) -> _Result:
            raise FileNotFoundError("gh")

        client = gh.GitHubClient(run=run, sleep=lambda _seconds: self.fail("slept"), tries=3)
        with self.assertRaises(gh.ApiError) as caught:
            client.api("repos/o/r")
        self.assertNotIsInstance(caught.exception, gh.TransientError)
        self.assertIn("not on PATH", str(caught.exception))

    def test_dropped_socket_is_retried(self) -> None:
        calls = {"n": 0}

        def run(*_args: object, **_kwargs: object) -> _Result:
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("reset")
            return _Result(0, stdout=b"PK\x03\x04")

        slept: list[float] = []
        client = gh.GitHubClient(run=run, sleep=slept.append, roll=lambda: 1.0, tries=3)
        self.assertEqual(client.api_bytes("repos/o/r/zip"), b"PK\x03\x04")
        self.assertEqual(slept, [5.0])

    def test_empty_log_is_empty_string(self) -> None:
        def run(*_args: object, **_kwargs: object) -> _Result:
            return _Result(0, stdout="")

        client = gh.GitHubClient(run=run, sleep=lambda _seconds: None, tries=1)
        self.assertEqual(client.api_text("logs"), "")

    def test_bad_json_is_retried(self) -> None:
        replies = [_Result(0, stdout="{not json"), _Result(0, stdout='{"a": 1}')]

        def run(*_args: object, **_kwargs: object) -> _Result:
            return replies.pop(0)

        client = gh.GitHubClient(run=run, sleep=lambda _seconds: None, roll=lambda: 0.0, tries=2)
        self.assertEqual(client.api("p"), {"a": 1})

    def test_workflow_id_is_shared(self) -> None:
        body = json.dumps(
            {
                "workflows": [
                    {"id": 7, "path": ".github/workflows/other.yml"},
                    {"id": 10, "path": ".github/workflows/ci.yml"},
                ]
            }
        )

        def run(*_args: object, **_kwargs: object) -> _Result:
            return _Result(0, stdout=body)

        client = gh.GitHubClient(run=run, sleep=lambda _seconds: None, tries=1)
        self.assertEqual(client.workflow_id("o/r", "ci.yml"), 10)
        with self.assertRaises(SystemExit) as caught:
            client.workflow_id("o/r", "missing.yml")
        self.assertIn("missing.yml", str(caught.exception))


def test_real_gh_is_refused() -> None:
    import pytest

    with pytest.raises(AssertionError, match="gh"):
        gh.api("repos/o/r")
