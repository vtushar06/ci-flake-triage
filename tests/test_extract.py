"""The "no retrievable log" marker is terminal, so only a real absence earns it.

Every flake recorded between 2026-08-14 and 2026-08-26 got this marker from a
token error, not from a missing log, and the marker is what stopped them ever
being read again.
"""

import json
import unittest

import pytest
from flaketriage import extract, gh
from flaketriage.paths import corpus_path
from flaketriage.store import load_state, save_state

from tests import fakegh


class StateOnDisk(unittest.TestCase):
    def state(self, flakes: list[dict[str, object]]) -> None:
        save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": flakes})

    def read(self) -> list[dict[str, object]]:
        with corpus_path().open(encoding="utf-8") as handle:
            return json.load(handle)["flakes"]

    def stub_api_text(self, fn: object) -> None:
        real = gh.api_text
        self.addCleanup(setattr, gh, "api_text", real)
        gh.api_text = fn  # type: ignore[assignment]


class TestExtractOnFetchFailure(StateOnDisk):
    def test_unreadable_log_is_not_recorded_as_missing(self) -> None:
        self.state([{"run_id": "1", "job_id": 2, "job": "sys local", "date": "2026-08-24"}])

        def boom(_: str) -> None:
            raise gh.ApiError(
                "gh api ... failed: gh: Resource not accessible by integration (HTTP 403)"
            )

        self.stub_api_text(boom)
        with self.assertRaises(gh.ApiError):
            extract.extract_all(log=lambda *_a: None)
        flake = self.read()[0]
        self.assertNotIn("no_log", flake)
        self.assertNotIn("sig", flake)

    def test_missing_log_is_still_recorded_as_missing(self) -> None:
        self.state([{"run_id": "1", "job_id": 2, "job": "sys local", "date": "2026-08-24"}])
        self.stub_api_text(lambda _: None)
        extract.extract_all(log=lambda *_a: None)
        flake = self.read()[0]
        self.assertTrue(flake["no_log"])


class TestRetryNoLog(StateOnDisk):
    def test_marked_flakes_are_queued_again(self) -> None:
        self.state([{"run_id": "1", "job_id": 2, "sig": None, "no_log": True}])
        count = extract.retry_no_log(log=lambda *_a: None)
        flake = self.read()[0]
        self.assertEqual(count, 1)
        self.assertNotIn("no_log", flake)
        self.assertNotIn("sig", flake)

    def test_extracted_flakes_are_left_alone(self) -> None:
        self.state(
            [
                {
                    "run_id": "1",
                    "job_id": 2,
                    "sig": "not ok |N| podman healthcheck",
                    "raw": "not ok 212 |220| podman healthcheck",
                }
            ]
        )
        extract.retry_no_log(log=lambda *_a: None)
        flake = self.read()[0]
        self.assertEqual(flake["sig"], "not ok |N| podman healthcheck")


def test_extract_stores_the_normalised_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [{"run_id": "1", "job_id": 2, "job": "sys", "date": "2026-08-01"}],
        }
    )
    line = "not ok 212 |220| podman healthcheck in 15635ms\n"
    body = ("noise\n" * 200) + line + ("tail\n" * 20)
    assert len(body) >= 1000
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/2/logs": body})
    extract.extract_all(log=lambda *_a: None)
    flake = load_state()["flakes"][0]
    assert flake["sig"] == "not ok |N| podman healthcheck"
    assert "podman healthcheck" in flake["raw"]
    assert "context" in flake
    assert "no_log" not in flake
