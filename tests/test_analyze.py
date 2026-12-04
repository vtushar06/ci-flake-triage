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
    analyze(log=lambda *_args: None, evidence="context")
    verdict = load_state()["flakes"][0]["model"]
    assert verdict["cause"] == "unknown"
    assert verdict["evidence"] == "context"
    assert verdict["model"] == model.model_name()


def _corpus(*flakes: dict[str, object]) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": list(flakes),
        }
    )


def _flake(sig: str, context: str, job_id: str, **extra: object) -> dict[str, object]:
    flake: dict[str, object] = {
        "run_id": "9",
        "job_id": job_id,
        "job": "sys / lima",
        "date": "2026-08-01",
        "sig": sig,
        "context": context,
    }
    flake.update(extra)
    return flake


def _quote(cause: str, line: str) -> str:
    return json.dumps({"cause": cause, "confidence": "high", "deciding_line": line})


def test_context_mode_does_not_fetch_a_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "context line", "1"))

    def boom(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("diff was fetched")

    monkeypatch.setattr("flaketriage.analyze.attempt_evidence", boom)
    monkeypatch.setattr(model, "chat", lambda _prompt, timeout=120: _quote("race", "context line"))
    analyze(evidence="context", log=lambda *_args: None)
    assert load_state()["flakes"][0]["model"]["evidence"] == "context"
    assert load_state()["flakes"][0]["model"]["cause"] == "race"


def test_auto_records_the_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "context line", "1"))
    monkeypatch.setattr(model, "ensure_available", lambda timeout=5: None)
    monkeypatch.setattr(
        "flaketriage.analyze.attempt_evidence",
        lambda _state, _flake: "only in the failure",
    )
    monkeypatch.setattr(
        model, "chat", lambda _prompt, timeout=120: _quote("race", "only in the failure")
    )
    analyze(evidence="auto", log=lambda *_args: None)
    verdict = load_state()["flakes"][0]["model"]
    assert verdict["evidence"] == "diff"
    assert verdict["cause"] == "race"


def test_auto_falls_back_to_context(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "context line", "1"))
    monkeypatch.setattr(model, "ensure_available", lambda timeout=5: None)
    monkeypatch.setattr("flaketriage.analyze.attempt_evidence", lambda _state, _flake: None)
    monkeypatch.setattr(model, "chat", lambda _prompt, timeout=120: _quote("infra", "context line"))
    analyze(evidence="auto", log=lambda *_args: None)
    verdict = load_state()["flakes"][0]["model"]
    assert verdict["evidence"] == "context"
    assert verdict["cause"] == "infra"


def test_diff_mode_skips_when_the_pair_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "context line", "1"))
    monkeypatch.setattr(model, "ensure_available", lambda timeout=5: None)
    monkeypatch.setattr("flaketriage.analyze.attempt_evidence", lambda _state, _flake: None)

    def boom(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("model was called")

    monkeypatch.setattr(model, "chat", boom)
    analyze(evidence="diff", log=lambda *_args: None)
    assert "model" not in load_state()["flakes"][0]


def test_empty_quote_is_stored_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "context line", "1"))
    monkeypatch.setattr(model, "chat", lambda _prompt, timeout=120: _quote("race", ""))
    analyze(evidence="context", log=lambda *_args: None)
    verdict = load_state()["flakes"][0]["model"]
    assert verdict["cause"] == "unknown"
    assert verdict["note"] == "missing deciding_line"
    assert verdict["evidence"] == "context"


def test_a_later_failure_keeps_finished_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("one", "line one", "1"), _flake("two", "line two", "2"))
    calls = {"n": 0}

    def fake_chat(_prompt: str, timeout: int = 120) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise model.ModelUnavailable("model unavailable: dropped")
        return _quote("race", "line one")

    monkeypatch.setattr(model, "chat", fake_chat)
    with pytest.raises(model.ModelUnavailable, match="dropped"):
        analyze(evidence="context", log=lambda *_args: None)
    flakes = load_state()["flakes"]
    assert flakes[0]["model"]["cause"] == "race"
    assert "model" not in flakes[1]


def test_closed_port_does_not_call_github_or_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request

    _corpus(_flake("s", "context line", "1"))

    def boom(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("github was called")

    monkeypatch.setattr("flaketriage.analyze.attempt_evidence", boom)

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError(OSError("Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "http://127.0.0.1:9")
    with pytest.raises(model.ModelUnavailable, match="model unavailable: http://127.0.0.1:9"):
        analyze(limit=1, log=lambda *_args: None)
    assert "model" not in load_state()["flakes"][0]


def test_nothing_to_do_does_not_contact_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(_flake("s", "", "1"))

    def boom(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("model was contacted")

    monkeypatch.setattr(model, "ensure_available", boom)
    monkeypatch.setattr(model, "chat", boom)
    analyze(evidence="context", log=lambda *_args: None)


def test_limit_skips_an_existing_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(
        _flake("done", "already", "1", model={"cause": "race"}),
        _flake("one", "line one", "2"),
        _flake("two", "line two", "3"),
    )
    seen: list[str] = []

    def fake_chat(prompt: str, timeout: int = 120) -> str:
        seen.append(prompt)
        return _quote("race", "line one" if "line one" in prompt else "line two")

    monkeypatch.setattr(model, "chat", fake_chat)
    analyze(limit=1, evidence="context", log=lambda *_args: None)
    assert len(seen) == 1
    flakes = load_state()["flakes"]
    assert flakes[0]["model"] == {"cause": "race"}
    assert flakes[1]["model"]["cause"] == "race"
    assert "model" not in flakes[2]


def test_min_count_skips_a_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(
        _flake("once", "only one", "1"),
        _flake("twice", "first copy", "2"),
        _flake("twice", "second copy", "3"),
    )

    def fake_chat(prompt: str, timeout: int = 120) -> str:
        if "first copy" in prompt:
            return _quote("race", "first copy")
        return _quote("race", "second copy")

    monkeypatch.setattr(model, "chat", fake_chat)
    analyze(min_count=2, evidence="context", log=lambda *_args: None)
    flakes = load_state()["flakes"]
    assert "model" not in flakes[0]
    assert flakes[1]["model"]["cause"] == "race"
    assert flakes[2]["model"]["cause"] == "race"


def test_cli_analyze_unreachable_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import urllib.error
    import urllib.request

    from flaketriage.cli import main

    _corpus(_flake("s", "context line", "1"))

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError(OSError("Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "http://127.0.0.1:9")
    assert main(["analyze", "--limit", "1"]) == 1
    captured = capsys.readouterr()
    assert "model unavailable" in captured.out
    assert "Traceback" not in captured.err
    assert "model" not in load_state()["flakes"][0]


def test_rejects_unknown_evidence_and_a_non_positive_min_count() -> None:
    with pytest.raises(ValueError, match="evidence"):
        analyze(evidence="nope")
    with pytest.raises(ValueError, match="min_count"):
        analyze(min_count=0)


def test_causes_file_must_hold_an_object(workspace: object) -> None:
    from pathlib import Path

    root = Path(str(workspace))
    (root / "causes.json").write_text('{"causes": []}', encoding="utf-8")
    with pytest.raises(TypeError, match="causes.json"):
        causes()


def test_checkpoint_every_ten(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus(*[_flake(f"s{i}", f"line {i}", str(i)) for i in range(10)])
    saved: list[int] = []
    real_save = save_state

    def wrapped(state: dict[str, object]) -> None:
        saved.append(sum(1 for flake in state["flakes"] if "model" in flake))  # type: ignore[index]
        real_save(state)  # type: ignore[arg-type]

    def fake_chat(prompt: str, timeout: int = 120) -> str:
        return _quote("race", prompt.rstrip().splitlines()[-1])

    monkeypatch.setattr("flaketriage.analyze.save_state", wrapped)
    monkeypatch.setattr(model, "chat", fake_chat)
    analyze(evidence="context", log=lambda *_args: None)
    assert saved == [10, 10]
