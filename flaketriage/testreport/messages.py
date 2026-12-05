"""Failure text: bound it, then fingerprint what stays stable.

The fingerprint groups "the same assertion" across attempts. Paths,
addresses, and durations move between runs; the assertion text does
not. Masks are applied only to the message, never to the test name, so
two different tests that fail the same way stay two tests and one
message.
"""

from __future__ import annotations

import re

_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\x1b\[[0-9;]*[A-Za-z]"), ""),
    (
        re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
        ),
        "<UUID>",
    ),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<ADDR>"),
    (
        re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b"),
        "<TIME>",
    ),
    (re.compile(r"\b\d+(?:\.\d+)?(?:ns|us|µs|ms|s)\b"), "<DUR>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"(?:(?<=\s)|^|[\"'`=])(?:/[^\s\"'`<>|]+)+"), "<PATH>"),
    (re.compile(r"\b[A-Za-z]:\\[^\s\"']+"), "<PATH>"),
    (re.compile(r"(\.(?:go|py|java|js|ts|tsx|jsx|c|cc|cpp|h)):\d+\b"), r"\1:<LINE>"),
    (re.compile(r"\b(?:pid|goroutine)[= ]\d+\b"), "<N>"),
    (re.compile(r"\b[0-9a-fA-F]{16,}\b"), "<HEX>"),
)

_WS = re.compile(r"\s+")
_FINGERPRINT_CHARS = 500


class TextCap:
    """A bounded buffer of character data.

    ``tail`` keeps the last ``limit`` characters, which is where a Go
    failure and a ``system-out`` dump put the useful lines. The default
    keeps the start, which is where a JUnit ``<failure>`` puts the
    assertion.
    """

    def __init__(self, limit: int, *, tail: bool = False) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = limit
        self.tail = tail
        self.buf = ""
        self.total = 0
        self.truncated = False

    def add(self, text: str) -> None:
        if not text:
            return
        self.total += len(text)
        if self.tail:
            if len(self.buf) + len(text) <= self.limit:
                self.buf += text
                return
            self.truncated = True
            self.buf = (self.buf + text)[-self.limit :]
            return
        if self.truncated:
            return
        room = self.limit - len(self.buf)
        if len(text) <= room:
            self.buf += text
            return
        if room > 0:
            self.buf += text[:room]
        self.truncated = True

    def value(self) -> str:
        return self.buf


def bound_text(text: str, limit: int) -> tuple[str, bool]:
    """Strip NULs and cap ``text``. The bool is true when characters were dropped."""
    cleaned = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[:limit], True


def join_parts(parts: list[str], type_name: str, limit: int) -> tuple[str, bool]:
    """Join the pieces of one failure and prefix the exception type once."""
    kept = [part.strip() for part in parts if part and part.strip()]
    text = "\n---\n".join(kept)
    if type_name and not text.startswith(type_name):
        text = f"{type_name}: {text}" if text else type_name
    return bound_text(text, limit)


def fingerprint(message: str) -> str:
    """A stable digest of ``message`` for counting repeated failures.

    Empty input stays empty so a pass with no message does not collide
    with a different empty failure.
    """
    if not message:
        return ""
    text = message
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    text = _WS.sub(" ", text).strip()
    if len(text) > _FINGERPRINT_CHARS:
        text = text[:_FINGERPRINT_CHARS]
    return text
