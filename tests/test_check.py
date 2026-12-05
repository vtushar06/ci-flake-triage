import unittest

import pytest
from flaketriage.check import _norm, _score, check, lookup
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


class TestWholeWordMatching(unittest.TestCase):
    STORED = _norm("not ok |N| podman healthcheck")

    def test_a_fragment_of_a_word_is_not_a_match(self) -> None:
        for query in ("a", "pod", "heal", "check", "odman health"):
            with self.subTest(query=query):
                self.assertLess(_score(_norm(query), self.STORED), 0.55)

    def test_a_run_of_whole_words_is_a_match(self) -> None:
        for query in ("podman healthcheck", "podman", "healthcheck"):
            with self.subTest(query=query):
                self.assertGreaterEqual(_score(_norm(query), self.STORED), 0.9)

    def test_the_whole_stored_name_scores_one(self) -> None:
        self.assertEqual(_score(self.STORED, self.STORED), 1.0)

    def test_words_out_of_order_only_get_the_partial_score(self) -> None:
        score = _score(_norm("healthcheck podman"), self.STORED)
        self.assertEqual(score, 0.8)

    def test_an_empty_query_scores_zero(self) -> None:
        self.assertEqual(_score("", self.STORED), 0.0)


def test_check_reports_nothing_for_a_letter_inside_a_known_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _save_one_flake(date="2026-06-02")
    assert check("a", log=print) == 0
    out = capsys.readouterr().out
    assert 'no flake on record matching "a"' in out
    assert "podman healthcheck" not in out


def test_check_still_finds_a_pasted_bats_line(capsys: pytest.CaptureFixture[str]) -> None:
    _save_one_flake(date="2026-06-02")
    assert check("not ok 212 |220| podman healthcheck in 15635ms", log=print) == 0
    out = capsys.readouterr().out
    assert "seen 1x across 1 runs, 2026-06-02 to 2026-06-02" in out
    assert "partial name match" not in out


def _save_two_signatures() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": "2026-06-02"}, "2": {"attempts": 2}},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 10,
                    "job": "job b",
                    "date": "2026-06-09",
                    "sig": "not ok |N| podman healthcheck",
                },
                {
                    "run_id": "1",
                    "job_id": 11,
                    "job": "job a",
                    "date": "2026-06-02",
                    "sig": "not ok |N| podman healthcheck",
                },
                {
                    "run_id": "2",
                    "job_id": 12,
                    "job": "job c",
                    "date": "2026-06-05",
                    "sig": "not ok |N| podman kube play healthcheck should wait",
                },
            ],
        }
    )


def test_lookup_is_none_without_a_corpus() -> None:
    assert lookup("podman healthcheck") is None


def test_lookup_returns_ranked_rows() -> None:
    _save_two_signatures()
    found = lookup("podman healthcheck")
    assert found is not None
    assert found["query"] == "podman healthcheck"
    assert found["runs"] == 2
    first, second = found["matches"]
    assert first == {
        "signature": "not ok |N| podman healthcheck",
        "count": 2,
        "first_seen": "2026-06-02",
        "last_seen": "2026-06-09",
        "jobs": ["job a", "job b"],
        "partial": False,
    }
    assert second["signature"].endswith("should wait")
    assert second["partial"] is True


def test_lookup_limit_keeps_the_best_rows() -> None:
    _save_two_signatures()
    found = lookup("podman healthcheck", limit=1)
    assert found is not None
    assert [row["signature"] for row in found["matches"]] == ["not ok |N| podman healthcheck"]


def test_lookup_dates_are_none_when_no_record_has_one() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [{"run_id": "1", "job_id": 1, "job": "j", "sig": "not ok |N| podman x"}],
        }
    )
    found = lookup("podman x")
    assert found is not None
    assert found["matches"][0]["first_seen"] is None
    assert found["matches"][0]["last_seen"] is None
