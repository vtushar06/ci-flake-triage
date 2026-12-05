"""Pull selected values out of one JSON object without building the whole tree.

pytest-json-report is one object whose ``tests`` array is the part we
keep. The ``environment`` object in front of it can be megabytes of
plugin data. ``json.loads`` on the document would hold all of that
beside the tests. This reader decodes one value at a time and discards
the keys it was not asked for.

It accepts the JSON those reports actually contain: objects, arrays,
strings with escapes, numbers, and the three literals. It is not a
general repair tool. Trailing commas are tolerated because a truncated
reporter has produced them; everything else is an error that names the
byte offset.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, BinaryIO

from .errors import ReportError, ReportLimitError

_WS = frozenset((0x20, 0x09, 0x0A, 0x0D))


class Overflow:
    """A single JSON value was larger than the element cap and was not kept."""


OVERFLOW = Overflow()


class JsonReader:
    """A forward-only scanner over a byte stream of one JSON document."""

    def __init__(self, stream: BinaryIO, max_bytes: int, max_depth: int) -> None:
        if max_bytes < 1 or max_depth < 1:
            raise ValueError("caps must be >= 1")
        self._stream = stream
        self._max_bytes = max_bytes
        self._max_depth = max_depth
        self._buf = bytearray()
        self._pos = 0
        self._read = 0
        self._eof = False
        self._capture: bytearray | None = None
        self._capture_limit = 0
        self._overflow = False
        self._depth = 0

    def absolute(self) -> int:
        """How many bytes have been consumed, for error messages."""
        return self._read - (len(self._buf) - self._pos)

    def skip_bom(self) -> None:
        if self.peek() != 0xEF:
            return
        if self._peek_at(0, 3) == b"\xef\xbb\xbf":
            self.get()
            self.get()
            self.get()

    def peek(self) -> int | None:
        if self._pos >= len(self._buf):
            self._fill()
            if self._pos >= len(self._buf):
                return None
        return self._buf[self._pos]

    def get(self) -> int | None:
        value = self.peek()
        if value is None:
            return None
        self._pos += 1
        if self._capture is not None:
            if len(self._capture) < self._capture_limit:
                self._capture.append(value)
            else:
                # Keep scanning so the rest of the document stays aligned,
                # but stop retaining a value that is already over the cap.
                self._overflow = True
                self._capture = None
        if self._pos >= 65536:
            del self._buf[: self._pos]
            self._pos = 0
        return value

    def skip_ws(self) -> None:
        while True:
            value = self.peek()
            if value is None or value not in _WS:
                return
            self.get()

    def read_value(self, limit: int) -> Any:
        """Decode one JSON value, skipping the whitespace in front of it."""
        self.skip_ws()
        self._capture = bytearray()
        self._capture_limit = limit
        self._overflow = False
        try:
            self._value()
            raw = bytes(self._capture or b"")
            overflow = self._overflow
        finally:
            self._capture = None
        if overflow:
            return OVERFLOW
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ReportError(f"invalid JSON at byte {self.absolute()}: {exc}") from exc

    def skip_value(self) -> None:
        """Drop one JSON value, including the whitespace in front of it."""
        self.skip_ws()
        self._value()

    def _value(self) -> None:
        self._depth += 1
        if self._depth > self._max_depth:
            raise ReportLimitError(f"JSON nesting exceeds {self._max_depth}")
        try:
            value = self.peek()
            if value is None:
                raise ReportError(f"unexpected end of JSON at byte {self.absolute()}")
            if value == 0x22:
                self._string()
            elif value == 0x7B:
                self._object()
            elif value == 0x5B:
                self._array()
            elif value == 0x74:
                self._literal(b"true")
            elif value == 0x66:
                self._literal(b"false")
            elif value == 0x6E:
                self._literal(b"null")
            elif value == 0x2D or 0x30 <= value <= 0x39:
                self._number()
            else:
                raise ReportError(f"unexpected JSON byte {value:#x} at byte {self.absolute()}")
        finally:
            self._depth -= 1

    def _string(self) -> None:
        if self.get() != 0x22:
            raise ReportError(f"expected a string at byte {self.absolute()}")
        while True:
            value = self.get()
            if value is None:
                raise ReportError(f"unterminated string at byte {self.absolute()}")
            if value == 0x5C:
                escaped = self.get()
                if escaped is None:
                    raise ReportError(f"unterminated escape at byte {self.absolute()}")
                if escaped == 0x75:
                    for _ in range(4):
                        if self.get() is None:
                            raise ReportError(f"short unicode escape at byte {self.absolute()}")
                continue
            if value == 0x22:
                return

    def _literal(self, text: bytes) -> None:
        for expected in text:
            got = self.get()
            if got != expected:
                raise ReportError(f"malformed literal at byte {self.absolute()}")

    def _number(self) -> None:
        if self.peek() == 0x2D:
            self.get()
        if not self._digits():
            raise ReportError(f"malformed number at byte {self.absolute()}")
        if self.peek() == 0x2E:
            self.get()
            if not self._digits():
                raise ReportError(f"malformed number at byte {self.absolute()}")
        if self.peek() in (0x65, 0x45):
            self.get()
            if self.peek() in (0x2B, 0x2D):
                self.get()
            if not self._digits():
                raise ReportError(f"malformed number at byte {self.absolute()}")

    def _digits(self) -> bool:
        found = False
        while True:
            value = self.peek()
            if value is None or value < 0x30 or value > 0x39:
                return found
            self.get()
            found = True

    def _object(self) -> None:
        self._comma_collection(0x7B, 0x7D, self._object_item)

    def _array(self) -> None:
        self._comma_collection(0x5B, 0x5D, self._value)

    def _object_item(self) -> None:
        if self.peek() != 0x22:
            raise ReportError(f"expected a string key at byte {self.absolute()}")
        self._string()
        self.skip_ws()
        if self.get() != 0x3A:
            raise ReportError(f"expected ':' at byte {self.absolute()}")
        self.skip_ws()
        self._value()

    def _comma_collection(self, open_byte: int, close_byte: int, item: Any) -> None:
        if self.get() != open_byte:
            raise ReportError(f"expected collection at byte {self.absolute()}")
        first = True
        while True:
            self.skip_ws()
            value = self.peek()
            if value is None:
                raise ReportError(f"unterminated JSON at byte {self.absolute()}")
            if value == close_byte:
                self.get()
                return
            if not first:
                if value != 0x2C:
                    raise ReportError(f"expected ',' at byte {self.absolute()}")
                self.get()
                self.skip_ws()
                if self.peek() == close_byte:
                    self.get()
                    return
            first = False
            item()

    def _fill(self) -> None:
        if self._eof:
            return
        chunk = self._stream.read(65536)
        if not chunk:
            self._eof = True
            return
        self._read += len(chunk)
        if self._read > self._max_bytes:
            raise ReportLimitError(f"JSON document exceeds {self._max_bytes} bytes")
        self._buf.extend(chunk)

    def _peek_at(self, start: int, length: int) -> bytes:
        while len(self._buf) - self._pos < start + length and not self._eof:
            self._fill()
        begin = self._pos + start
        return bytes(self._buf[begin : begin + length])


def iter_object_fields(
    stream: BinaryIO,
    *,
    keep: frozenset[str],
    arrays: frozenset[str],
    max_bytes: int,
    max_element: int,
    max_depth: int,
) -> Iterator[tuple[str, Any]]:
    """Yield ``(key, value)`` for selected top-level keys of one JSON object.

    Keys in ``arrays`` are streamed an element at a time, each yielded as
    ``(key, element)``. Keys in ``keep`` are yielded once, as the decoded
    value. Every other key is discarded without being retained.

    The iterator must be exhausted: summary fields that follow the array
    are only visible once the array has been walked.
    """
    reader = JsonReader(stream, max_bytes, max_depth)
    reader.skip_bom()
    reader.skip_ws()
    if reader.peek() != 0x7B:
        raise ReportError("JSON report must be one object")
    reader.get()
    first = True
    while True:
        reader.skip_ws()
        value = reader.peek()
        if value is None:
            raise ReportError(f"unterminated JSON object at byte {reader.absolute()}")
        if value == 0x7D:
            reader.get()
            break
        if not first:
            if value != 0x2C:
                raise ReportError(f"expected ',' at byte {reader.absolute()}")
            reader.get()
            reader.skip_ws()
            if reader.peek() == 0x7D:
                reader.get()
                break
        first = False
        key = _key(reader, max_element)
        reader.skip_ws()
        if reader.get() != 0x3A:
            raise ReportError(f"expected ':' at byte {reader.absolute()}")
        reader.skip_ws()
        if key in arrays and reader.peek() == 0x5B:
            yield from _array_items(reader, key, max_element)
        elif key in keep or key in arrays:
            yield key, reader.read_value(max_element)
        else:
            reader.skip_value()
    reader.skip_ws()
    if reader.peek() is not None:
        raise ReportError(f"trailing data after JSON object at byte {reader.absolute()}")


def _key(reader: JsonReader, limit: int) -> str:
    if reader.peek() != 0x22:
        raise ReportError(f"expected a string key at byte {reader.absolute()}")
    value = reader.read_value(min(limit, 4096))
    if not isinstance(value, str):
        raise ReportError(f"expected a string key at byte {reader.absolute()}")
    return value


def _array_items(reader: JsonReader, key: str, max_element: int) -> Iterator[tuple[str, Any]]:
    if reader.get() != 0x5B:
        raise ReportError(f"expected an array at byte {reader.absolute()}")
    first = True
    while True:
        reader.skip_ws()
        value = reader.peek()
        if value is None:
            raise ReportError(f"unterminated array at byte {reader.absolute()}")
        if value == 0x5D:
            reader.get()
            return
        if not first:
            if value != 0x2C:
                raise ReportError(f"expected ',' at byte {reader.absolute()}")
            reader.get()
            reader.skip_ws()
            if reader.peek() == 0x5D:
                reader.get()
                return
        first = False
        yield key, reader.read_value(max_element)
