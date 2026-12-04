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
    body = ("noise\n" * 200) + "not ok 47 |220| podman healthcheck in 20ms\n"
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
