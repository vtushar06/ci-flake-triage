import unittest
from typing import Self

import pytest
from flaketriage.model import parse_verdict, verify_deciding_line

CAUSES = {"race": "", "infra": "", "unknown": ""}


class TestVerdictParsing(unittest.TestCase):
    def test_valid_json_accepted(self) -> None:
        verdict = parse_verdict(
            '{"cause": "race", "confidence": "high", "deciding_line": "x"}',
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "race")

    def test_prose_wrapped_json_accepted(self) -> None:
        verdict = parse_verdict(
            'Sure! Here is my answer: {"cause": "infra", "confidence": "low", "deciding_line": ""}'
            " hope that helps",
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "infra")

    def test_invalid_label_becomes_unknown(self) -> None:
        verdict = parse_verdict(
            '{"cause": "gremlins", "confidence": "high", "deciding_line": ""}',
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "unknown")
        self.assertEqual(verdict["note"], "invalid label")

    def test_garbage_becomes_unknown_not_crash(self) -> None:
        verdict = parse_verdict("I cannot answer that", CAUSES)
        self.assertEqual(verdict["cause"], "unknown")


class TestDecidingLine(unittest.TestCase):
    def test_hallucinated_quote_downgrades_to_unknown(self) -> None:
        verdict = {"cause": "race", "confidence": "high", "deciding_line": "made up line"}
        out = verify_deciding_line(verdict, "real evidence only here")
        self.assertEqual(out["cause"], "unknown")

    def test_real_quote_passes(self) -> None:
        verdict = {"cause": "race", "confidence": "high", "deciding_line": "unlinkat /x failed"}
        out = verify_deciding_line(verdict, "before\nunlinkat /x failed\nafter")
        self.assertEqual(out["cause"], "race")


def test_real_urlopen_is_refused() -> None:
    import urllib.request

    with pytest.raises(AssertionError, match="network"):
        urllib.request.urlopen("http://example.com")


def test_invalid_confidence_becomes_unknown() -> None:
    verdict = parse_verdict(
        '{"cause": "race", "confidence": "sky-high", "deciding_line": "x"}',
        CAUSES,
    )
    assert verdict == {
        "cause": "unknown",
        "confidence": "low",
        "deciding_line": "",
        "note": "invalid confidence",
    }


def test_medium_confidence_is_stripped_and_kept() -> None:
    verdict = parse_verdict(
        '{"cause": "race", "confidence": " medium ", "deciding_line": "x"}',
        CAUSES,
    )
    assert verdict["cause"] == "race"
    assert verdict["confidence"] == "medium"


def test_missing_confidence_defaults_to_low() -> None:
    verdict = parse_verdict('{"cause": "race", "deciding_line": "x"}', CAUSES)
    assert verdict["confidence"] == "low"


def test_non_string_confidence_becomes_unknown() -> None:
    verdict = parse_verdict('{"cause": "race", "confidence": 1, "deciding_line": "x"}', CAUSES)
    assert verdict["note"] == "invalid confidence"


def test_empty_quote_on_a_known_cause_becomes_unknown() -> None:
    verdict = {"cause": "race", "confidence": "high", "deciding_line": "   "}
    out = verify_deciding_line(verdict, "real evidence")
    assert out == {
        "cause": "unknown",
        "confidence": "low",
        "deciding_line": "",
        "note": "missing deciding_line",
    }


def test_unknown_may_abstain_without_a_quote() -> None:
    verdict = {
        "cause": "unknown",
        "confidence": "low",
        "deciding_line": "",
        "note": "unparseable",
    }
    assert verify_deciding_line(verdict, "real evidence")["note"] == "unparseable"


def test_model_name_is_read_when_called(monkeypatch: pytest.MonkeyPatch) -> None:
    from flaketriage.model import endpoint, model_name

    monkeypatch.setenv("FLAKETRIAGE_MODEL", "first")
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "http://models.test/v1/")
    assert model_name() == "first"
    assert endpoint() == "http://models.test/v1/chat/completions"
    monkeypatch.setenv("FLAKETRIAGE_MODEL", "second")
    assert model_name() == "second"


def test_blank_settings_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from flaketriage.model import endpoint, model_name

    monkeypatch.setenv("FLAKETRIAGE_MODEL", "  ")
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "")
    assert model_name() == "qwen2.5:3b"
    assert endpoint() == "http://localhost:11434/v1/chat/completions"


def test_chat_posts_the_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import urllib.request

    from flaketriage.model import chat

    seen: dict[str, object] = {}

    class _Body:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self, _n: int = -1) -> bytes:
            return self._payload

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    def fake_open(request: urllib.request.Request, timeout: int = 0) -> _Body:
        seen["url"] = request.full_url
        seen["body"] = json.loads(request.data.decode())
        seen["auth"] = request.get_header("Authorization")
        seen["timeout"] = timeout
        raw = json.dumps({"choices": [{"message": {"content": '{"cause": "race"}'}}]})
        return _Body(raw.encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    monkeypatch.setenv("FLAKETRIAGE_MODEL", "tiny")
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "http://models.test/v1")
    monkeypatch.delenv("FLAKETRIAGE_MODEL_KEY", raising=False)
    assert chat("hello", timeout=3) == '{"cause": "race"}'
    body = seen["body"]
    assert isinstance(body, dict)
    assert seen["url"] == "http://models.test/v1/chat/completions"
    assert body["model"] == "tiny"
    assert body["temperature"] == 0
    assert body["messages"] == [{"role": "user", "content": "hello"}]
    assert seen["timeout"] == 3
    assert seen["auth"] is None


def test_chat_sends_a_key_and_refuses_a_closed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request

    from flaketriage.model import ModelUnavailable, chat, ensure_available

    seen: dict[str, object] = {}

    class _Body:
        def read(self, _n: int = -1) -> bytes:
            return b'{"choices": [{"message": {"content": "ok"}}]}'

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    def fake_open(request: urllib.request.Request, timeout: int = 0) -> _Body:
        seen["auth"] = request.get_header("Authorization")
        return _Body()

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    monkeypatch.setenv("FLAKETRIAGE_MODEL_KEY", "secret")
    assert chat("hi") == "ok"
    assert seen["auth"] == "Bearer secret"

    def refuse(request: urllib.request.Request, timeout: int = 0) -> object:
        raise urllib.error.URLError(OSError("Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setenv("FLAKETRIAGE_MODEL_URL", "http://127.0.0.1:9")
    with pytest.raises(ModelUnavailable, match="model unavailable: http://127.0.0.1:9"):
        chat("hi")
    with pytest.raises(ModelUnavailable, match="model unavailable"):
        ensure_available()


def test_chat_http_error_and_empty_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.error
    import urllib.request

    from flaketriage.model import ModelUnavailable, chat

    def empty(request: urllib.request.Request, timeout: int = 0) -> object:
        class _Body:
            def read(self, _n: int = -1) -> bytes:
                return b'{"choices": []}'

            def __enter__(self) -> Self:
                return self

            def __exit__(self, *_exc: object) -> bool:
                return False

        return _Body()

    monkeypatch.setattr(urllib.request, "urlopen", empty)
    assert chat("hi") is None

    def broken(request: urllib.request.Request, timeout: int = 0) -> object:
        raise urllib.error.HTTPError(
            request.full_url, 503, "unavailable", hdrs=None, fp=io.BytesIO(b"")
        )

    monkeypatch.setattr(urllib.request, "urlopen", broken)
    with pytest.raises(ModelUnavailable, match="HTTP 503"):
        chat("hi")
