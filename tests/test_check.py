import unittest

import pytest
from flaketriage.check import _norm, _score, check
from flaketriage.store import save_state


class TestCheck(unittest.TestCase):
    def test_bats_paste_normalises_to_the_stored_signature(self) -> None:
        pasted = "not ok 212 |220| podman healthcheck in 15635ms"
        stored = "not ok |N| podman healthcheck"
        self.assertEqual(_norm(pasted), _norm(stored))

    def test_unrelated_test_does_not_match(self) -> None:
        score = _score(_norm("podman network reload"), _norm("podman healthcheck"))
        self.assertLess(score, 0.55)

    def test_exact_name_scores_above_partial(self) -> None:
        exact = _score(_norm("podman healthcheck"), _norm("not ok |N| podman healthcheck"))
        partial = _score(
            _norm("podman healthcheck"),
            _norm("not ok |N| podman kube play healthcheck should wait"),
        )
        self.assertGreater(exact, partial)


def test_check_prints_a_known_flake(capsys: pytest.CaptureFixture[str]) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-06-02"}},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 10,
                    "job": "sys local root debian-sid / lima",
                    "date": "2026-06-02",
                    "sig": "not ok |N| podman healthcheck",
                }
            ],
        }
    )
    assert check("podman healthcheck", log=print) == 0
    out = capsys.readouterr().out
    assert "not ok |N| podman healthcheck" in out
    assert "seen 1x across 1 runs, 2026-06-02 to 2026-06-02" in out
    assert "known flake means it failed and later passed on the same commit." in out


def _save_one_flake(**extra: object) -> None:
    flake: dict[str, object] = {
        "run_id": "1",
        "job_id": 10,
        "job": "sys local root debian-sid / lima",
        "sig": "not ok |N| podman healthcheck",
    }
    flake.update(extra)
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-06-02"}},
            "flakes": [flake],
        }
    )


def test_check_without_a_date_still_prints_the_flake(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _save_one_flake()
    assert check("podman healthcheck", log=print) == 0
    out = capsys.readouterr().out
    assert "not ok |N| podman healthcheck" in out
    assert "seen 1x across 1 runs" in out
    assert " to " not in out.split("seen 1x", 1)[1].splitlines()[0]


def test_check_with_an_empty_date_still_prints_the_flake(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _save_one_flake(date="")
    assert check("podman healthcheck", log=print) == 0
    assert "seen 1x across 1 runs" in capsys.readouterr().out


def test_check_range_uses_only_the_dated_records(capsys: pytest.CaptureFixture[str]) -> None:
    sig = "not ok |N| podman healthcheck"
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-06-02"}},
            "flakes": [
                {"run_id": "1", "job_id": 10, "job": "a", "date": "2026-06-02", "sig": sig},
                {"run_id": "1", "job_id": 11, "job": "b", "date": "", "sig": sig},
                {"run_id": "1", "job_id": 12, "job": "c", "date": "2026-06-09", "sig": sig},
            ],
        }
    )
    assert check("podman healthcheck", log=print) == 0
    assert "seen 3x across 1 runs, 2026-06-02 to 2026-06-09" in capsys.readouterr().out
