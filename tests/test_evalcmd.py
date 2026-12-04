import json

import pytest
from flaketriage import model
from flaketriage.evalcmd import run
from flaketriage.paths import labels_path
from flaketriage.store import save_state


def test_missing_labels_returns_none() -> None:
    assert run(log=lambda *_args: None) is None
    assert not labels_path().exists()


def test_eval_scores_a_labelled_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    labels_path().parent.mkdir(parents=True)
    labels_path().write_text(
        json.dumps({"labels": {"not ok |N| podman healthcheck": "race"}}),
        encoding="utf-8",
    )
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 2,
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": "not ok |N| podman healthcheck",
                    "context": "the line",
                }
            ],
        }
    )
    monkeypatch.setattr(
        model,
        "chat",
        lambda _prompt, timeout=120: (
            '{"cause": "race", "confidence": "high", "deciding_line": "the line"}'
        ),
    )
    assert run(log=lambda *_args: None) == (1, 1)
