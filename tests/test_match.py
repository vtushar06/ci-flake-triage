import unittest
from pathlib import Path
from typing import ClassVar

import pytest
from flaketriage.match import fetch_issues, match
from flaketriage.profile import clear_cache

from tests import fakegh


class TestMatch(unittest.TestCase):
    ISSUES: ClassVar[list[dict[str, object]]] = [
        {"number": 100, "title": "healthcheck test flakes", "body": "seen often"},
        {
            "number": 200,
            "title": "prune race",
            "body": "log shows: timed out waiting for the external containers to appear here",
        },
    ]

    def test_verbatim_error_beats_name_similarity(self) -> None:
        sigs = {"#| FAIL: timed out waiting for the external containers to appear here": 5}
        rows = match(sigs, self.ISSUES)
        self.assertEqual(rows[0]["issue"], 200)
        self.assertFalse(rows[0]["needs_human"])

    def test_name_only_match_is_flagged_for_a_human(self) -> None:
        sigs = {"not ok |N| podman healthcheck": 3}
        rows = match(sigs, self.ISSUES)
        self.assertTrue(all(row["needs_human"] for row in rows))

    def test_no_overlap_yields_nothing(self) -> None:
        rows = match({"not ok |N| something else entirely": 1}, self.ISSUES)
        self.assertEqual(rows, [])

    def test_generic_one_word_title_does_not_win(self) -> None:
        issues = [
            {"number": 1, "title": "healthcheck", "body": ""},
            {"number": 2, "title": "podman healthcheck timeout in container flakes", "body": ""},
        ]
        rows = match({"not ok |N| podman healthcheck timeout in container": 3}, issues)
        self.assertEqual(rows[0]["issue"], 2)


def test_profile_supplies_the_stopwords_and_the_issue_label(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = workspace / "profiles"
    profiles.mkdir()
    (profiles / "open.toml").write_text(
        """\
issue_label = "ci-flake"
stopwords = ["the"]
markers = []
infra_lines = []
masks = []
rules = []
""",
        encoding="utf-8",
    )
    (workspace / "flaketriage.toml").write_text('profile = "open"\n', encoding="utf-8")
    clear_cache()
    # "podman" is a real token once it is not a stopword, so a title that
    # is only the project name matches. The podman list refuses that.
    rows = match({"not ok |N| podman": 2}, [{"number": 7, "title": "podman", "body": ""}])
    assert rows and rows[0]["issue"] == 7

    fake = fakegh.install(monkeypatch, {"repos/acme/widgets/issues": []})
    assert fetch_issues("acme/widgets") == []
    assert any("labels=ci-flake" in path for path in fake.paths)
