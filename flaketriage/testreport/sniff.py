"""Decide which parser a blob wants, from the bytes at the front.

The check is deliberately shallow. A file that merely contains the word
``testsuite`` later on is not JUnit; the markup has to be where a
document starts. ``go test -json`` and pytest's report log are both
one JSON object per line, and they are told apart by the keys on that
first object.
"""

from __future__ import annotations

import json

_FORMATS = frozenset({"junit", "gotest", "pytest-json", "pytest-log"})


def sniff(prefix: bytes) -> str | None:
    """Return a format name, or None when ``prefix`` is not a test report.

    ``prefix`` should be the leading 8 KiB or so. A short prefix is
    accepted; the parser still reads the rest of the stream.
    """
    if not prefix:
        return None
    sample = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _sniff_utf16(sample)
    if _looks_utf16(sample):
        return _sniff_utf16(sample)
    line = sample.split(b"\n", 1)[0].strip()
    if line.startswith(b"{") and line.endswith(b"}"):
        kind = _sniff_json_line(line)
        if kind is not None:
            return kind
    head = sample[:8192]
    if _looks_like_xml(head) and (
        b"<testsuite" in head or b"<testsuites" in head or b"<testcase" in head
    ):
        return "junit"
    if b'"$report_type"' in head:
        return "pytest-log"
    if b'"nodeid"' in head and (b'"tests"' in head or b'"outcome"' in head):
        return "pytest-json"
    if b'"Action"' in head and b'"Package"' in head:
        return "gotest"
    return None


def known_format(name: str) -> str:
    """Reject a format the parsers do not implement. ``auto`` is not a format."""
    if name not in _FORMATS:
        raise ValueError(f"unknown format {name!r}")
    return name


def _sniff_json_line(line: bytes) -> str | None:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    if "$report_type" in obj:
        return "pytest-log"
    if "Action" in obj and ("Package" in obj or "Test" in obj):
        return "gotest"
    if "nodeid" in obj or "tests" in obj:
        return "pytest-json"
    return None


def _looks_like_xml(head: bytes) -> bool:
    stripped = head.lstrip()
    return stripped.startswith((b"<", b"<?xml")) or b"<?xml" in head[:200]


def _looks_utf16(sample: bytes) -> bool:
    return len(sample) >= 4 and (
        (sample[0] == 0 and sample[1] == ord("<")) or (sample[1] == 0 and sample[0] == ord("<"))
    )


def _sniff_utf16(sample: bytes) -> str | None:
    encoding = "utf-16"
    if sample.startswith(b"\xfe\xff") or (sample[0:1] == b"\x00" and sample[1:2] == b"<"):
        encoding = "utf-16-be"
    elif sample.startswith(b"\xff\xfe") or (len(sample) > 1 and sample[1] == 0):
        encoding = "utf-16-le"
    try:
        text = sample.decode(encoding, "replace")
    except UnicodeError:
        return None
    if "<testsuite" in text or "<testsuites" in text or "<testcase" in text:
        return "junit"
    return None
