"""Eval scores fixed pairs and names the evidence each row used."""

import json

import pytest
from flaketriage import model
from flaketriage.commands.model import _eval as cmd_eval
from flaketriage.evalcmd import format_json, format_report, run, score
from flaketriage.model import ModelUnavailable
from flaketriage.paths import labels_path
from flaketriage.store import save_state

ROWS = [
    {"want": "race", "got": "race", "evidence": "diff", "sig": "a"},
    {"want": "race", "got": "infra", "evidence": "context", "sig": "b"},
    {"want": "infra", "got": "unknown", "evidence": "context", "sig": "c"},
    {"want": "unknown", "got": "unknown", "evidence": "diff", "sig": "d"},
]


def test_metrics_are_pinned_on_fixed_pairs() -> None:
    result = score(ROWS)
    assert result["total"] == 4
    assert result["agree"] == 2
    assert result["agreement"] == 0.5
    # unknown/unknown counts as agreement, and not as an attempt
    assert result["coverage"] == 0.5
    assert result["accuracy_given_attempted"] == 0.5
    assert result["per_class"]["race"] == {
        "precision": 1.0,
        "recall": 0.5,
        "support": 2,
        "tp": 1,
        "fp": 0,
        "fn": 1,
    }
    assert result["per_class"]["infra"]["precision"] == 0.0
    assert result["per_class"]["infra"]["recall"] == 0.0
    assert result["per_class"]["unknown"]["precision"] == 0.5
    assert result["per_class"]["unknown"]["recall"] == 1.0
    assert result["confusion"] == [
        {"want": "infra", "got": "unknown", "n": 1},
        {"want": "race", "got": "infra", "n": 1},
    ]
    assert result["rows"][0]["ok"] is True
    assert result["rows"][1]["evidence"] == "context"
    assert result["rows"][1]["ok"] is False


def test_empty_input_has_zero_rates() -> None:
    result = score([])
    assert result["total"] == 0
    assert result["agreement"] == 0.0
    assert result["coverage"] == 0.0
    assert result["accuracy_given_attempted"] == 0.0
    assert result["per_class"] == {}
    assert result["rows"] == []


def test_a_class_that_was_never_predicted_has_no_precision() -> None:
    result = score([{"want": "race", "got": "infra", "evidence": "context", "sig": "z"}])
    assert result["per_class"]["race"]["precision"] is None
    assert result["per_class"]["race"]["recall"] == 0.0
    assert result["per_class"]["infra"]["precision"] == 0.0
    assert result["per_class"]["infra"]["recall"] is None
    assert result["coverage"] == 1.0
    assert result["accuracy_given_attempted"] == 0.0


def test_abstentions_are_not_attempts() -> None:
    result = score(
        [
            {"want": "race", "got": "unknown", "sig": "a", "evidence": "context"},
            {"want": "race", "got": "unknown", "sig": "b", "evidence": "diff"},
        ]
    )
    assert result["agree"] == 0
    assert result["coverage"] == 0.0
    assert result["accuracy_given_attempted"] == 0.0
    assert result["per_class"]["unknown"]["precision"] == 0.0
    assert result["per_class"]["unknown"]["fp"] == 2


def test_text_report_names_the_evidence_and_the_rates() -> None:
    result = score(ROWS)
    result["model"] = "tiny"
    text = format_report(result)
    assert "evidence=diff" in text
    assert "evidence=context" in text
    assert "tiny: 2/4 agree (50%)" in text
    assert "coverage 50% (answered), accuracy-given-attempted 50%" in text
    assert "race precision 100% recall 50% (support 2)" in text
    assert "confused race -> infra x1" in text


def test_text_report_says_when_a_rate_has_no_denominator() -> None:
    result = score([{"want": "race", "got": "infra", "evidence": "diff", "sig": "z"}])
    result["model"] = "tiny"
    text = format_report(result)
    assert "race precision n/a" in text
    assert "infra precision 0% recall n/a" in text


def test_json_report_round_trips_the_pinned_numbers() -> None:
    result = score(ROWS)
    result["model"] = "tiny"
    payload = json.loads(format_json(result))
    assert payload["model"] == "tiny"
    assert payload["agreement"] == 0.5
    assert payload["per_class"]["race"]["recall"] == 0.5
    assert payload["rows"][2]["evidence"] == "context"
    assert payload["rows"][2]["ok"] is False


def test_missing_labels_json_is_an_object(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(as_json=True) is None
    payload = json.loads(capsys.readouterr().out)
    assert "labels.json" in payload["error"]
    assert not labels_path().exists()


def test_run_records_diff_evidence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labels_path().parent.mkdir(parents=True)
    labels_path().write_text(
        json.dumps({"labels": {"health": "race", "missing": "infra"}}),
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
                    "job_id": "2",
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": "health",
                    "context": "the line",
                }
            ],
        }
    )
    monkeypatch.setattr(model, "ensure_available", lambda timeout=5: None)
    monkeypatch.setattr(
        "flaketriage.analyze.attempt_evidence",
        lambda _state, _flake: "the line",
    )
    monkeypatch.setattr(
        model,
        "chat",
        lambda _prompt, timeout=120: json.dumps(
            {"cause": "race", "confidence": "high", "deciding_line": "the line"}
        ),
    )
    monkeypatch.setenv("FLAKETRIAGE_MODEL", "tiny")
    agree, total = run(evidence="auto") or (None, None)
    assert (agree, total) == (1, 1)
    assert "evidence=diff" in capsys.readouterr().out


def test_run_json_reports_a_miss(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labels_path().parent.mkdir(parents=True)
    labels_path().write_text(json.dumps({"labels": {"health": "race"}}), encoding="utf-8")
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": "2",
                    "job": "sys",
                    "date": "2026-08-01",
                    "sig": "health",
                    "context": "the line",
                }
            ],
        }
    )
    monkeypatch.setattr(
        model,
        "chat",
        lambda _prompt, timeout=120: json.dumps(
            {"cause": "infra", "confidence": "low", "deciding_line": "the line"}
        ),
    )
    assert run(as_json=True) == (0, 1)
    payload = json.loads(capsys.readouterr().out)
    assert payload["rows"][0]["got"] == "infra"
    assert payload["rows"][0]["evidence"] == "context"
    assert payload["rows"][0]["ok"] is False
    assert payload["per_class"]["race"]["recall"] == 0.0


def test_eval_command_returns_1_when_the_model_is_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    def boom(*_args: object, **_kwargs: object) -> None:
        raise ModelUnavailable("model unavailable: down")

    monkeypatch.setattr("flaketriage.commands.model.evalcmd.run", boom)
    code = cmd_eval(argparse.Namespace(json=False, evidence="context"))
    assert code == 1
    assert "model unavailable" in capsys.readouterr().out
