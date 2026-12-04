"""OpenAI-compatible chat client, stdlib only.

Provider-agnostic on purpose: FLAKETRIAGE_MODEL_URL points at ollama
(http://localhost:11434/v1, the default), llama.cpp server, or any hosted
endpoint; FLAKETRIAGE_MODEL names the model; FLAKETRIAGE_MODEL_KEY is only
needed by hosted providers. The hosted free option evaluated while building
this (GitHub Models) was retired mid-build, which is why nothing here
depends on any one provider existing.

The three settings are read when a call is made, not when this module is
imported, so a later command can point at a different endpoint.
"""

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

_DEFAULT_URL = "http://localhost:11434/v1"
_DEFAULT_MODEL = "qwen2.5:3b"
CONFIDENCE = frozenset({"high", "medium", "low"})


class ModelUnavailable(RuntimeError):
    """The configured endpoint could not be asked. Not a verdict."""


def _settings() -> tuple[str, str, str]:
    url = os.environ.get("FLAKETRIAGE_MODEL_URL", _DEFAULT_URL).strip() or _DEFAULT_URL
    name = os.environ.get("FLAKETRIAGE_MODEL", _DEFAULT_MODEL).strip() or _DEFAULT_MODEL
    key = os.environ.get("FLAKETRIAGE_MODEL_KEY", "").strip()
    return url, name, key


def model_name() -> str:
    """The model name the next call will send."""
    return _settings()[1]


def endpoint() -> str:
    """Chat-completions URL for the current settings."""
    return _settings()[0].rstrip("/") + "/chat/completions"


def _unavailable(url: str, detail: object) -> ModelUnavailable:
    return ModelUnavailable(f"model unavailable: {url} ({detail})")


def ensure_available(timeout: int = 5) -> None:
    """Raise ModelUnavailable when nothing is listening.

    A GET to the base URL is only a reachability probe. An HTTP answer,
    including a 404 from a server that only implements the chat route, means
    the endpoint is up. A connection failure is what analyze must report
    before it spends a GitHub call.
    """
    url, _name, key = _settings()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    request = urllib.request.Request(url.rstrip("/") + "/", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(1)
    except urllib.error.HTTPError:
        return
    except urllib.error.URLError as exc:
        raise _unavailable(url, exc.reason) from None
    except (TimeoutError, OSError) as exc:
        raise _unavailable(url, exc) from None


def chat(prompt: str, timeout: int = 120) -> str | None:
    """One prompt in, the text of the first choice out.

    Raises ModelUnavailable when the endpoint cannot answer. Returns None
    only when the endpoint answered but with no choices.
    """
    url, name, key = _settings()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(
        url.rstrip("/") + "/chat/completions",
        data=json.dumps(
            {
                "model": name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "response_format": {"type": "json_object"},
            }
        ).encode(),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise _unavailable(url, f"HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise _unavailable(url, exc.reason) from None
    except json.JSONDecodeError:
        raise _unavailable(url, "response was not JSON") from None
    except (TimeoutError, OSError) as exc:
        raise _unavailable(url, exc) from None
    if not isinstance(payload, dict):
        raise _unavailable(url, "response was not a JSON object")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


def _unknown(note: str) -> dict[str, str]:
    return {"cause": "unknown", "confidence": "low", "deciding_line": "", "note": note}


def parse_verdict(text: str, causes: Mapping[str, str]) -> dict[str, str]:
    """The model's JSON, validated against the configured cause list.

    Anything malformed becomes an explicit unknown - never a crash, never
    a silently accepted invalid label. Confidence must be high, medium or
    low; any other value is unknown rather than a number we would display.
    """
    try:
        start = text.index("{")
        end = text.rindex("}") + 1
        parsed: Any = json.loads(text[start:end])
    except (ValueError, AttributeError, TypeError):
        return _unknown("unparseable")
    if not isinstance(parsed, dict) or parsed.get("cause") not in causes:
        return _unknown("invalid label")
    raw_confidence = parsed.get("confidence", "low")
    if not isinstance(raw_confidence, str) or raw_confidence.strip() not in CONFIDENCE:
        return _unknown("invalid confidence")
    line = parsed.get("deciding_line", "")
    if not isinstance(line, str):
        line = ""
    verdict = {
        "cause": str(parsed["cause"]),
        "confidence": raw_confidence.strip(),
        "deciding_line": line,
    }
    note = parsed.get("note")
    if isinstance(note, str):
        verdict["note"] = note
    return verdict


def verify_deciding_line(verdict: Mapping[str, str], evidence: str) -> dict[str, str]:
    """A known cause has to quote a line that is actually in the evidence.

    An empty quote and a quote the evidence does not contain both become
    unknown. An unknown may abstain with no quote.
    """
    kept = dict(verdict)
    raw_line = kept.get("deciding_line") or ""
    line = raw_line.strip() if isinstance(raw_line, str) else ""
    if kept.get("cause") == "unknown":
        return kept
    if not line:
        return _unknown("missing deciding_line")
    if line not in (evidence or ""):
        return _unknown("deciding_line not found in evidence")
    kept["deciding_line"] = line
    return kept
