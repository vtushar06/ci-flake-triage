"""Pins the log-fetch contract.

The corpus lost two weeks of signatures because a 403 from the log endpoint
was recorded as "no retrievable log". A log we are not allowed to read and a
log that does not exist are different facts and must not share a return value.
A 502 or a dropped connection is neither of those: it is retried, the same
way api() retries, and only a log that never comes back fails the run.
"""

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
        with self.assertRaises(gh.ApiError) as caught:
            gh.api_text(self.PATH)
        self.assertIn("502", str(caught.exception))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.slept, [5, 10, 15])


def test_real_gh_is_refused() -> None:
    import pytest

    with pytest.raises(AssertionError, match="gh"):
        gh.api("repos/o/r")
