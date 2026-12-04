import pytest
from flaketriage.paths import reports_dir
from flaketriage.propose import proposals
from flaketriage.store import save_state

from tests import fakegh


def test_propose_writes_one_draft_and_does_not_post(monkeypatch: pytest.MonkeyPatch) -> None:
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
