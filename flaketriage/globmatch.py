"""Path and text globs used by CODEOWNERS and the policy file.

Path patterns are the subset of gitignore that GitHub documents for
CODEOWNERS. Text patterns (job names and signatures) are a separate
language: ``*`` matches any characters, including a slash, because a job
name is one string rather than a repository path.

Character classes are not part of either language. A ``[`` in a pattern
is a literal character.
"""

from __future__ import annotations

import functools
import re

_NO_SLASH = r"[^/]"


class GlobError(ValueError):
    """A pattern cannot be compiled. The message names the pattern."""


def normalize_repo_path(value: str) -> str:
    """Slash-separated relative path with no ``.`` or ``..`` segments.

    Raises ``GlobError`` when the value is absolute, empty, or walks out
    of the tree. Those strings are not safe to compare with CODEOWNERS.
    """
    if not isinstance(value, str):
        raise GlobError("path is not a string")
    text = value.replace("\\", "/").strip()
    if not text:
        raise GlobError("path is empty")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise GlobError(f"path {value!r} is absolute")
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise GlobError(f"path {value!r} contains '..'")
        parts.append(part)
    if not parts:
        raise GlobError(f"path {value!r} is empty")
    return "/".join(parts)


def match_path(pattern: str, path: str) -> bool:
    """True when ``path`` matches a CODEOWNERS pattern."""
    return compile_path(pattern).fullmatch(path) is not None


def match_text(pattern: str, text: str) -> bool:
    """True when ``text`` matches a job or signature glob."""
    return compile_text(pattern).fullmatch(text) is not None


@functools.lru_cache(maxsize=1024)
def compile_path(pattern: str) -> re.Pattern[str]:
    """Compile one CODEOWNERS pattern.

    A pattern with no slash matches that name in any directory. A slash,
    a leading ``/``, or a leading ``**`` anchors it at the repository
    root. ``*`` does not cross ``/``. ``**`` does. A trailing slash
    matches the directory and everything under it. ``\\`` escapes the
    next character.
    """
    if pattern == "":
        raise GlobError("path pattern is empty")
    if "\n" in pattern or "\r" in pattern:
        raise GlobError(f"path pattern {pattern!r} contains a newline")
    anchored = pattern.startswith("/")
    directory = pattern.endswith("/")
    body = pattern[:-1] if directory else pattern
    if body.startswith("/"):
        body = body[1:]
        anchored = True
    if body == "":
        raise GlobError(f"path pattern {pattern!r} is empty")
    rooted = anchored or "/" in body or body.startswith("**")
    translated = _translate_path(body, pattern)
    if directory:
        translated += "(?:/.*)?"
    if rooted:
        source = f"^{translated}$"
    else:
        source = f"^(?:.*/)?{translated}$"
    return _finish(source, pattern)


@functools.lru_cache(maxsize=1024)
def compile_text(pattern: str) -> re.Pattern[str]:
    """Compile a job or signature glob. ``*`` matches across any character."""
    if pattern == "":
        raise GlobError("pattern is empty")
    if "\n" in pattern or "\r" in pattern:
        raise GlobError(f"pattern {pattern!r} contains a newline")
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            if index + 1 >= len(pattern):
                raise GlobError(f"pattern {pattern!r} has a trailing escape")
            parts.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "*":
            parts.append(r"[\s\S]*")
        elif char == "?":
            parts.append(r"[\s\S]")
        else:
            parts.append(re.escape(char))
        index += 1
    return _finish("^" + "".join(parts) + "$", pattern)


def _translate_path(body: str, original: str) -> str:
    parts: list[str] = []
    index = 0
    size = len(body)
    while index < size:
        char = body[index]
        if char == "\\":
            if index + 1 >= size:
                raise GlobError(f"path pattern {original!r} has a trailing escape")
            parts.append(re.escape(body[index + 1]))
            index += 2
            continue
        if char == "*":
            if index + 1 < size and body[index + 1] == "*":
                index += 2
                if index < size and body[index] == "/":
                    index += 1
                    parts.append("(?:.*/)?")
                else:
                    parts.append(".*")
                continue
            parts.append(f"{_NO_SLASH}*")
            index += 1
            continue
        if char == "?":
            parts.append(_NO_SLASH)
            index += 1
            continue
        parts.append(re.escape(char))
        index += 1
    return "".join(parts)


def _finish(source: str, pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(source)
    except re.error as exc:
        raise GlobError(f"path pattern {pattern!r} is not usable: {exc}") from exc
