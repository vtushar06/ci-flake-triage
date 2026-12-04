import json

import pytest
from flaketriage import model
from flaketriage.analyze import analyze, build_prompt, causes
from flaketriage.store import load_state, save_state


def test_prompt_fills_causes_and_evidence() -> None:
    text = build_prompt("EVIDENCE-LINE")
    assert "race" in text
    assert "EVIDENCE-LINE" in text
    assert "{causes}" not in text
    assert "{evidence}" not in text


def test_workspace_cause_file_overrides_the_bundle(workspace) -> None:
    (workspace / "causes.json").write_text(
        json.dumps({"causes": {"custom": "a cause of our own", "unknown": "no idea"}}),
        encoding="utf-8",
    )
    assert "custom" in causes()
    assert "custom" in build_prompt("line")


def test_analyze_stores_a_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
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
                    "context": "unlinkat /x failed",
                }
            ],
        }
    )

    def answer(_prompt: str, timeout: int = 120) -> str:
        return json.dumps(
            {"cause": "unknown", "confidence": "low", "deciding_line": "unlinkat /x failed"}
        )

    monkeypatch.setattr(model, "chat", answer)
    analyze(log=lambda *_args: None)
    verdict = load_state()["flakes"][0]["model"]
    assert verdict["cause"] == "unknown"
    assert verdict["model"] == model.MODEL
