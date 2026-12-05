"""Stream XML through xml.etree without expanding entities.

``xml.etree.ElementTree`` is the parser. The C accelerator behind it
does not expose its expat handle, and a DOCTYPE handler registered on
the target runs only after the DTD has already been read. A small
entity is expanded by then. The prolog is therefore scanned first, and
any ``<!`` markup other than a comment is rejected before those bytes
are fed to ElementTree.

A second check remains: the target implements ``doctype`` and raises if
expat reports one anyway. Built-in references (``&lt;``, ``&amp;``,
``&gt;``, ``&quot;``, ``&apos;``) are ordinary text. A ``<!DOCTYPE``
that shows up later, inside a failure message or a CDATA section, is
text and is kept.

The target is fed with ``XMLParser.feed`` in chunks. Nothing builds a
tree of the whole document, so a multi-megabyte ``system-out`` is not
retained past the capture cap the target itself enforces.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import BinaryIO

from .errors import ReportError, ReportLimitError, ReportSecurityError
from .limits import Limits
from .streamio import PrefixReader

_WS = frozenset(" \t\r\n")


def local_name(tag: str) -> str:
    """Drop an ElementTree namespace. ``{uri}testsuite`` becomes ``testsuite``."""
    if tag.startswith("{") and "}" in tag:
        return tag[tag.index("}") + 1 :]
    return tag


class XmlTarget:
    """The methods ``XMLParser`` calls. Subclasses parse; this one only refuses DTDs."""

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        """Called for each opening tag."""

    def end(self, tag: str) -> None:
        """Called for each closing tag."""

    def data(self, text: str) -> None:
        """Called with character data. May be split across calls."""

    def close(self) -> None:
        """Called when the document ends."""

    def doctype(self, name: object, pubid: object, system: object) -> None:
        """Expat reached a DOCTYPE. That is never acceptable in a test report."""
        raise ReportSecurityError("DOCTYPE declarations are not allowed in a test report")


def parse_xml(stream: BinaryIO, target: XmlTarget, limits: Limits) -> None:
    """Parse ``stream`` into ``target``.

    Raises ``ReportSecurityError`` for a DTD, ``ReportLimitError`` when
    the document exceeds ``limits.max_bytes``, and ``ReportError`` for
    XML that is not well formed.
    """
    consumed = _consume_prolog(stream, min(limits.max_prolog_bytes, limits.max_bytes))
    reader = PrefixReader(consumed, stream)
    parser = ET.XMLParser(target=target)
    total = 0
    while True:
        chunk = reader.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limits.max_bytes:
            raise ReportLimitError(f"XML document exceeds {limits.max_bytes} bytes")
        _feed(parser, chunk)
    _close(parser)


def _feed(parser: ET.XMLParser, chunk: bytes) -> None:
    try:
        parser.feed(chunk)
    except ReportSecurityError:
        raise
    except ReportLimitError:
        raise
    except ET.ParseError as exc:
        raise ReportError(f"invalid XML: {exc}") from exc


def _close(parser: ET.XMLParser) -> None:
    try:
        parser.close()
    except ReportSecurityError:
        raise
    except ReportLimitError:
        raise
    except ET.ParseError as exc:
        raise ReportError(f"invalid XML: {exc}") from exc


def _consume_prolog(stream: BinaryIO, limit: int) -> bytes:
    """Read until the root element starts, rejecting DTD markup on the way.

    The returned bytes are exactly what was pulled from ``stream``, so
    the parser can replay them. A prolog that still has not reached a
    root element at ``limit`` is rejected: real JUnit prologs are a
    declaration and maybe a comment, and an unbounded comment is a
    cheap way to make a scanner buffer the whole file.
    """
    blob = bytearray()
    while len(blob) < limit:
        status = _prolog_status(blob)
        if status == "root":
            return bytes(blob)
        if status == "empty" and blob:
            # Whitespace only so far. Keep reading.
            pass
        chunk = stream.read(min(65536, limit - len(blob)))
        if not chunk:
            return bytes(blob)
        blob.extend(chunk)
    status = _prolog_status(blob)
    if status == "root":
        return bytes(blob)
    raise ReportSecurityError(f"XML prolog exceeds {limit} bytes before the root element")


def _prolog_status(blob: bytes | bytearray) -> str:
    """``root`` once the root element starts, ``need-more`` until then.

    ``empty`` means there is nothing to classify yet. A DTD raises.
    """
    if not blob:
        return "empty"
    text = _decode_prolog(blob)
    if text is None:
        return "need-more"
    return _scan_prolog(text)


def _decode_prolog(blob: bytes | bytearray) -> str | None:
    """Decode just enough of the prolog to see its markup.

    UTF-8 and the other ASCII-compatible encodings keep the characters
    ``<``, ``!``, and ``-`` as single bytes, so the scan is done on a
    permissive decode. UTF-16 is recognised from a BOM or from a NUL
    beside the leading ``<``; an odd trailing byte means the next read
    has not arrived yet.
    """
    if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        if len(blob) % 2:
            return None
        return blob.decode("utf-16", "surrogateescape")
    if len(blob) >= 2 and blob[0] == 0 and blob[1] == ord("<"):
        body = blob if len(blob) % 2 == 0 else blob[:-1]
        if len(body) < 2:
            return None
        return body.decode("utf-16-be", "surrogateescape")
    if len(blob) >= 2 and blob[1] == 0 and blob[0] == ord("<"):
        body = blob if len(blob) % 2 == 0 else blob[:-1]
        if len(body) < 2:
            return None
        return body.decode("utf-16-le", "surrogateescape")
    if blob.startswith(b"\xef\xbb\xbf"):
        return blob.decode("utf-8-sig", "surrogateescape")
    return blob.decode("utf-8", "surrogateescape")


def _scan_prolog(text: str) -> str:
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in _WS:
            index += 1
            continue
        if char != "<":
            # Text where a prolog should be. The XML parser reports it.
            return "root"
        if index + 1 >= length:
            return "need-more"
        nxt = text[index + 1]
        if nxt == "?":
            end = text.find("?>", index + 2)
            if end < 0:
                return "need-more"
            index = end + 2
            continue
        if nxt == "!":
            # ``<!--`` is a comment. Anything else (``<!DOCTYPE``, ``<!ENTITY``)
            # is a DTD. A short read may have only ``<!`` so far; wait for the
            # fourth character before deciding.
            marker = text[index : index + 4]
            if len(marker) < 4:
                return "need-more"
            if marker == "<!--":
                end = text.find("-->", index + 4)
                if end < 0:
                    return "need-more"
                index = end + 3
                continue
            raise ReportSecurityError("DTD markup is not allowed in a test report")
        return "root"
    return "need-more" if text else "empty"
