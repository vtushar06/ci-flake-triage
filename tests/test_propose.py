"""Draft comments: one per issue, never for a designed or no-log failure."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from flaketriage import propose as propose_mod
from flaketriage import report as report_mod
from flaketriage.paths import reports_dir
from flaketriage.propose import Draft, DraftSig, build_drafts, proposals, render_drafts
from flaketriage.report import build_report
from flaketriage.store import save_state

from tests import fakegh

FIX = Path(__file__).resolve().parent / "fixtures"
TODAY = date(2026, 12, 1)
MAKE = "make: *** [TARGET] Error 1"


def mini() -> dict:
    return json.loads((FIX / "corpus" / "mini.json").read_text())


def issue_rows() -> list[dict]:
    raw = json.loads((FIX / "api" / "issues" / "flakes.json").read_text())
    return [
        {
            "number": item["number"],
            "title": item["title"],
            "body": item.get("body") or "",
        }
        for item in raw
        if "pull_request" not in item
    ]


def model():
    return build_report(mini(), issue_rows(), TODAY)


def test_propose_writes_one_draft_and_does_not_post(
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
                    "job_id": index,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": sig,
                    "raw": sig,
                }
                for index in (1, 2, 3)
            ],
        }
    )
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/issues": [
                {"number": 100, "title": "healthcheck test flakes", "body": "seen often"}
            ]
        },
    )
    out = proposals(log=lambda *_args: None)
    text = (reports_dir() / "proposed-comments.md").read_text(encoding="utf-8")
    assert out.endswith("proposed-comments.md")
    assert "Drafts only" in text
    assert "#100" in text
    assert "needs-check" in text
    assert sig in text


def test_golden_proposed_comments() -> None:
    text = render_drafts(build_drafts(model()), TODAY)
    expected = (FIX / "corpus" / "golden" / "proposed-comments.md").read_text()
    assert text == expected


def test_make_gate_matched_to_an_issue_gets_no_draft() -> None:
    # three occurrences, so min_count is not why it disappears
    report = model()
    designed = next(bucket for bucket in report.buckets if bucket.key == "designed")
    assert designed.rows[0].signature == MAKE
    assert designed.rows[0].count == 3
    assert designed.rows[0].issue is not None
    assert designed.rows[0].issue.number == 20332
    drafts = build_drafts(report, min_count=1)
    text = render_drafts(drafts, TODAY, min_count=1)
    assert all(draft.issue != 20332 for draft in drafts)
    assert MAKE not in text
    assert "#20332" not in text


def test_several_signatures_for_one_issue_are_one_draft() -> None:
    drafts = build_drafts(model())
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.issue == 23871
    assert draft.needs_human is True
    assert [item.signature for item in draft.signatures] == [
        "not ok |N| podman healthcheck",
        "not ok |N| podman kube play healthcheck",
    ]
    assert draft.rerun == 4
    assert draft.corroborated == 1
    # the oldest healthcheck link is the fourth and is not pasted into the draft
    links = [link for item in draft.signatures for link in item.links]
    assert all("/job/9001" not in link for link in links)
    assert any("/job/9002" in link for link in draft.signatures[0].links)


def test_a_small_signature_stays_in_the_issue_draft() -> None:
    included = build_drafts(model(), min_count=5)
    assert len(included) == 1
    assert any("kube play" in item.signature for item in included[0].signatures)
    assert build_drafts(model(), min_count=6) == ()


def test_a_second_issue_is_its_own_draft_without_needs_check() -> None:
    drafts = build_drafts(model(), min_count=1)
    assert [draft.issue for draft in drafts] == [23871, 28868]
    text = render_drafts(drafts, TODAY, min_count=1)
    assert "## draft 2: issue #28868\n" in text
    assert "error string appears in issue body" in text
    assert "99999" not in text


def test_issue_fixture_contains_a_pull_request() -> None:
    raw = json.loads((FIX / "api" / "issues" / "flakes.json").read_text())
    assert any("pull_request" in item for item in raw)


def test_only_designed_matches_explain_themselves() -> None:
    state = {
        "repo": "example/repo",
        "runs": {"1": {"attempts": 2, "created": "2026-11-01"}},
        "flakes": [
            {
                "run_id": "1",
                "job_id": str(i),
                "job": "Validate source code changes",
                "date": "2026-11-01",
                "sig": MAKE,
            }
            for i in range(3)
        ],
    }
    report = build_report(state, issue_rows(), TODAY)
    text = render_drafts(build_drafts(report, min_count=1), TODAY, min_count=1)
    assert "## draft" not in text
    assert "designed" in text


def test_no_log_flakes_are_not_drafted() -> None:
    state = {
        "repo": "example/repo",
        "runs": {"1": {"attempts": 2, "created": "2026-11-28"}},
        "flakes": [
            {
                "run_id": "1",
                "job_id": str(i),
                "job": "windows installer wsl",
                "date": "2026-11-28",
                "sig": None,
                "no_log": True,
            }
            for i in range(4)
        ],
    }
    assert build_drafts(build_report(state, issue_rows(), TODAY), min_count=1) == ()


def test_a_signature_cannot_close_the_fence() -> None:
    nasty = "before ``` fence\nafter " + ("x" * 200)
    draft = Draft(
        issue=1,
        needs_human=False,
        rerun=3,
        corroborated=0,
        start="2026-11-01",
        end="2026-11-02",
        signatures=(
            DraftSig(nasty, 3, 0, "name similarity only", True, ("https://example.test/a",)),
        ),
    )
    text = render_drafts((draft,), TODAY)
    body = text.split("```")[1]
    assert "```" not in body
    assert "'''" in body
    sig = next(line for line in body.splitlines() if "before" in line)
    assert len(sig.strip()) == 120


def test_mixed_bases_are_stated_on_each_signature() -> None:
    draft = Draft(
        issue=7,
        needs_human=True,
        rerun=4,
        corroborated=1,
        start="2026-11-01",
        end="2026-11-08",
        signatures=(
            DraftSig(
                "alpha signature here",
                3,
                1,
                "error string appears in issue body",
                False,
                ("https://example.test/a",),
            ),
            DraftSig(
                "beta signature here",
                1,
                0,
                "name similarity only",
                True,
                ("https://example.test/b",),
            ),
        ),
    )
    text = render_drafts((draft,), TODAY)
    assert "## draft 1: issue #7  [needs-check]" in text
    head, _fence, _rest = text.split("```", 2)
    assert "match basis" not in head
    assert "match basis: error string appears in issue body" in text
    assert "match basis: name similarity only" in text


def test_proposals_writes_one_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(propose_mod, "load_state", mini)
    monkeypatch.setattr(propose_mod.matcher, "fetch_issues", lambda _repo: issue_rows())
    monkeypatch.setattr(report_mod, "reports_dir", lambda: tmp_path)
    messages: list[str] = []
    path = proposals(today=TODAY, log=messages.append)
    assert Path(path).name == "proposed-comments.md"
    assert messages == [f"wrote {path} (1 drafts)"]
    text = Path(path).read_text()
    assert "# proposed issue comments - 2026-12-01" in text
    assert MAKE not in text
