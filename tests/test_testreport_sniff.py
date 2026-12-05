"""Format detection from the first bytes of a report."""

from __future__ import annotations

import pytest
from flaketriage.testreport.sniff import known_format, sniff


def test_nothing_to_look_at_is_not_a_report() -> None:
    assert sniff(b"") is None


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        (b'\xef\xbb\xbf{"Action":"run","Package":"p"}\n', "gotest"),
        (b'{"Action":"run","Test":"TestA"}\n', "gotest"),
        (b'{"nodeid":"t.py::a","outcome":"passed"}\n', "pytest-json"),
        (b'{"tests":[]}\n', "pytest-json"),
        (b'{"$report_type":"SessionStart"}\n', "pytest-log"),
        (b"\n  \t<testsuites></testsuites>", "junit"),
        (b'<?xml version="1.0"?><root><testcase name="x"/></root>', "junit"),
    ],
)
def test_the_first_bytes_pick_the_format(prefix: bytes, expected: str) -> None:
    assert sniff(prefix) == expected


@pytest.mark.parametrize(
    "prefix",
    [
        b"[1]\n",
        b'{"foo": 1}\n',
        b"{not json}\n",
        b'<?xml version="1.0"?><html></html>',
        b"hello world\n" + b"x" * 100 + b"<testsuite>",
    ],
)
def test_text_that_is_not_a_report_is_not_guessed(prefix: bytes) -> None:
    assert sniff(prefix) is None


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ('<testsuite name="s"/>'.encode("utf-16"), "junit"),
        ('<testsuite name="s"/>'.encode("utf-16-le"), "junit"),
        ('<testsuite name="s"/>'.encode("utf-16-be"), "junit"),
        (b"\xfe\xff" + '<testcase name="t"/>'.encode("utf-16-be"), "junit"),
        ("<html></html>".encode("utf-16"), None),
    ],
)
def test_utf16_xml_is_read_with_and_without_a_byte_order_mark(
    prefix: bytes, expected: str | None
) -> None:
    assert sniff(prefix) == expected


def test_a_pretty_printed_document_is_sniffed_from_its_keys() -> None:
    assert sniff(b'{\n "$report_type": "SessionStart"\n}') == "pytest-log"
    assert sniff(b'{\n "nodeid": "a", "outcome": "passed"\n}') == "pytest-json"
    assert sniff(b'[\n{"Action": "run", "Package": "p"}\n]') == "gotest"


@pytest.mark.parametrize("name", ["junit", "gotest", "pytest-json", "pytest-log"])
def test_known_format_returns_the_name(name: str) -> None:
    assert known_format(name) == name


@pytest.mark.parametrize("name", ["auto", "xml", ""])
def test_known_format_rejects_anything_else(name: str) -> None:
    with pytest.raises(ValueError, match="unknown format"):
        known_format(name)
