import unittest

import pytest
from flaketriage.corroborate import (
    CORROBORATED,
    RERUN,
    confirmed_signatures,
    corroborate,
    oracle_of,
    signature_of,
    summary,
)
from flaketriage.store import load_state, save_state

from tests import fakegh

HEALTHCHECK = "not ok |N| podman healthcheck"
MAKE_GATE = "make: *** [TARGET] Error 1"


def flake(
    sig: object, run_id: str = "1", oracle: str | None = None, raw: str = ""
) -> dict[str, object]:
    record: dict[str, object] = {
        "run_id": run_id,
        "job_id": "j",
        "job": "sys",
        "date": "2026-08-01",
        "sig": sig,
        "raw": raw,
    }
    if oracle:
        record["oracle"] = oracle
    return record


class TestOracleOf(unittest.TestCase):
    def test_missing_field_means_rerun(self) -> None:
        # corpora written before this module have no oracle field at all
        self.assertEqual(oracle_of({"sig": HEALTHCHECK}), RERUN)  # type: ignore[arg-type]

    def test_explicit_field_wins(self) -> None:
        self.assertEqual(oracle_of(flake(HEALTHCHECK, oracle=CORROBORATED)), CORROBORATED)  # type: ignore[arg-type]


class TestConfirmedSignatures(unittest.TestCase):
    def test_counts_distinct_runs_not_instances(self) -> None:
        state = {
            "flakes": [
                flake(HEALTHCHECK, "1"),
                flake(HEALTHCHECK, "1"),
                flake(HEALTHCHECK, "2"),
            ]
        }
        self.assertEqual(confirmed_signatures(state), {HEALTHCHECK: 2})  # type: ignore[arg-type]

    def test_designed_failures_are_excluded(self) -> None:
        # the tests-included gate fails on purpose; it is the most frequent
        # signature in the corpus and must never seed a corroboration
        state = {"flakes": [flake(MAKE_GATE, "1"), flake(HEALTHCHECK, "2")]}
        self.assertEqual(confirmed_signatures(state), {HEALTHCHECK: 1})  # type: ignore[arg-type]

    def test_corroborated_flakes_do_not_seed(self) -> None:
        # otherwise one wrong match spreads through the corpus
        state = {"flakes": [flake(HEALTHCHECK, "1", oracle=CORROBORATED)]}
        self.assertEqual(confirmed_signatures(state), {})  # type: ignore[arg-type]

    def test_signature_less_flakes_are_skipped(self) -> None:
        state = {"flakes": [flake(None, "1"), flake("", "2")]}
        self.assertEqual(confirmed_signatures(state), {})  # type: ignore[arg-type]


class TestSignatureOf(unittest.TestCase):
    def test_bats_marker(self) -> None:
        _raw, sig = signature_of("some noise\nnot ok 212 |220| podman healthcheck in 15635ms\nmore")
        self.assertIn("podman healthcheck", sig)
        self.assertNotIn("212", sig)

    def test_ginkgo_marker(self) -> None:
        _raw, sig = signature_of("[FAIL] Podman rmi [It] podman image rm - concurrent")
        self.assertTrue(sig.startswith("[FAIL] Podman rmi"))

    def test_no_marker_yields_nothing(self) -> None:
        # a log with only an expected error from a negative test must not
        # produce a signature - that was a real bug in an earlier version
        self.assertEqual(signature_of("Error: container not known\nError: no such image"), ("", ""))


class TestSummary(unittest.TestCase):
    def test_counts_are_kept_separate(self) -> None:
        state = {
            "flakes": [
                flake(HEALTHCHECK, "1"),
                flake(HEALTHCHECK, "2", oracle=CORROBORATED),
                flake(HEALTHCHECK, "3", oracle=CORROBORATED),
            ]
        }
        self.assertEqual(summary(state), {RERUN: 1, CORROBORATED: 2})  # type: ignore[arg-type]


def test_nothing_eligible_does_not_call_github() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [flake(MAKE_GATE, "1", raw=MAKE_GATE)],
        }
    )
    # the gate is designed, so nothing may seed, and gh must not be touched
    assert corroborate(log=lambda *_args: None)["repo"] == "o/r"


def test_limit_created_and_the_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {
                "1": {"attempts": 2, "created": "2026-08-01"},
                "30": {"attempts": 1, "created": "2026-08-01", "corr": True},
            },
            "flakes": [
                flake(HEALTHCHECK, "1", raw="not ok 1 |220| podman healthcheck"),
                {
                    "run_id": "40",
                    "job_id": "8",
                    "job": "sys",
                    "date": "2026-08-02",
                    "sig": HEALTHCHECK,
                    "raw": HEALTHCHECK,
                    "oracle": RERUN,
                },
            ],
        }
    )
    noise = "Error: container not known\n"
    fake = fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/workflows": {
                "workflows": [{"path": ".github/workflows/ci.yml", "id": 7}]
            },
            "repos/o/r/actions/workflows/7/runs": {
                "workflow_runs": [
                    {
                        "id": 30,
                        "run_attempt": 1,
                        "conclusion": "failure",
                        "created_at": "2026-08-02T00:00:00Z",
                    },
                    {
                        "id": 31,
                        "run_attempt": 2,
                        "conclusion": "failure",
                        "created_at": "2026-08-02T00:00:00Z",
                    },
                    {
                        "id": 32,
                        "run_attempt": 1,
                        "conclusion": "success",
                        "created_at": "2026-08-02T00:00:00Z",
                    },
                    {
                        "id": 40,
                        "run_attempt": 1,
                        "conclusion": "failure",
                        "created_at": "2026-08-03T00:00:00Z",
                    },
                    {
                        "id": 41,
                        "run_attempt": 1,
                        "conclusion": "failure",
                        "created_at": "2026-08-04T00:00:00Z",
                    },
                ]
            },
            "repos/o/r/actions/runs/40/jobs": {
                "jobs": [
                    {"id": 1, "name": "sys", "conclusion": "success"},
                    {"id": 2, "name": "Total Success", "conclusion": "failure"},
                    {"id": 8, "name": "sys", "conclusion": "failure"},
                    {"id": 9, "name": "int", "conclusion": "failure"},
                    {"id": 10, "name": "win", "conclusion": "failure"},
                ]
            },
            "repos/o/r/actions/jobs/9/logs": None,
            "repos/o/r/actions/jobs/10/logs": noise,
            "repos/o/r/actions/runs/41/jobs": {
                "jobs": [{"id": 11, "name": "sys", "conclusion": "failure"}]
            },
            "repos/o/r/actions/jobs/11/logs": "not ok 9 |220| podman healthcheck in 5ms\n",
        },
    )
    corroborate(limit=1, created="2026-08-01..2026-08-31", log=lambda *_args: None)
    assert any("created=2026-08-01..2026-08-31" in path for path in fake.paths)
    assert not any("/runs/41/" in path for path in fake.paths)
    added = [item for item in load_state()["flakes"] if item.get("oracle") == CORROBORATED]
    assert added == []
    assert load_state()["runs"]["40"]["corr"] is True
    assert "41" not in load_state()["runs"]


def test_checkpoint_saves_every_ten_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-08-01"}},
            "flakes": [flake(HEALTHCHECK, "1", raw=HEALTHCHECK)],
        }
    )
    runs = [
        {
            "id": 100 + index,
            "run_attempt": 1,
            "conclusion": "failure",
            "created_at": "2026-08-02T00:00:00Z",
        }
        for index in range(10)
    ]
    routes: dict[str, object] = {
        "repos/o/r/actions/workflows": {
            "workflows": [{"path": ".github/workflows/ci.yml", "id": 7}]
        },
        "repos/o/r/actions/workflows/7/runs": {"workflow_runs": runs},
    }
    for index in range(10):
        rid = 100 + index
        routes[f"repos/o/r/actions/runs/{rid}/jobs"] = {
            "jobs": [{"id": 1000 + index, "name": "sys", "conclusion": "failure"}]
        }
        routes[f"repos/o/r/actions/jobs/{1000 + index}/logs"] = "Error: not a framework line\n"
    fakegh.install(monkeypatch, routes)
    messages: list[str] = []
    corroborate(log=messages.append)
    assert any("10 never-rerun" in message for message in messages)
    assert all(load_state()["runs"][str(100 + index)]["corr"] for index in range(10))


def test_corroborate_records_a_known_signature_in_a_run_nobody_reran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = "not ok |N| podman healthcheck"
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-08-01"}},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 5,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": sig,
                    "raw": "not ok 212 |220| podman healthcheck in 10ms",
                }
            ],
        }
    )
    # shorter than the old 1000-byte cutoff; a real line is still a log
    body = "not ok 47 |220| podman healthcheck in 20ms\n"
    assert len(body) < 1000
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/workflows": {
                "workflows": [{"path": ".github/workflows/ci.yml", "id": 7}]
            },
            "repos/o/r/actions/workflows/7/runs": {
                "workflow_runs": [
                    {
                        "id": 1,
                        "run_attempt": 2,
                        "conclusion": "success",
                        "created_at": "2026-08-01T00:00:00Z",
                    },
                    {
                        "id": 20,
                        "run_attempt": 1,
                        "conclusion": "failure",
                        "created_at": "2026-08-02T00:00:00Z",
                    },
                ]
            },
            "repos/o/r/actions/runs/20/jobs": {
                "jobs": [
                    {"id": 8, "name": "sys local", "conclusion": "failure"},
                    {"id": 9, "name": "Total Success", "conclusion": "failure"},
                ]
            },
            "repos/o/r/actions/jobs/8/logs": body,
        },
    )
    corroborate(log=lambda *_args: None)
    flakes = load_state()["flakes"]
    added = [item for item in flakes if item.get("oracle") == CORROBORATED]
    assert len(added) == 1
    assert added[0]["sig"] == sig
    assert added[0]["job_id"] == "8"
    assert added[0]["run_id"] == "20"
    assert added[0]["confirmed_in_runs"] == 1
    assert load_state()["runs"]["20"]["corr"] is True
