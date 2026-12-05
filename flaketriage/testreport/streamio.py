"""Readers for streams that are not trusted and may not be seekable.

Zip members and pipes cannot be rewound. Parsers that have to look at
a prefix and then parse from the start replay that prefix from memory
and keep reading the underlying stream. Line readers stop at a cap so
one huge ``Output`` line in ``go test -json`` does not become one
string.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import BinaryIO

from .errors import ReportLimitError


class PrefixReader:
    """``prefix`` first, then whatever ``follow`` still has to give."""

    def __init__(self, prefix: bytes, follow: BinaryIO) -> None:
        self._prefix = prefix
        self._index = 0
        self._follow = follow

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            rest = self._prefix[self._index :]
            self._index = len(self._prefix)
            follow = self._follow.read()
            return rest + (follow or b"")
        out = bytearray()
        if self._index < len(self._prefix):
            take = self._prefix[self._index : self._index + size]
            self._index += len(take)
            out += take
            size -= len(take)
        if size > 0:
            follow = self._follow.read(size)
            if follow:
                out += follow
        return bytes(out)


class BoundedReader:
    """Stop once more than ``limit`` bytes have been pulled from ``raw``.

    A read that lands exactly on the limit succeeds. The next read that
    still finds a byte raises, which is how a zip entry whose declared
    size is a lie gets rejected.
    """

    def __init__(self, raw: BinaryIO, limit: int) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self._raw = raw
        self._limit = limit
        self.seen = 0

    def read(self, size: int = -1) -> bytes:
        if self.seen > self._limit:
            raise ReportLimitError(f"stream exceeds {self._limit} bytes")
        if self.seen == self._limit:
            extra = self._raw.read(1)
            if extra:
                self.seen += len(extra)
                raise ReportLimitError(f"stream exceeds {self._limit} bytes")
            return b""
        if size is None or size < 0:
            size = self._limit - self.seen
        else:
            size = min(size, self._limit - self.seen)
        data = self._raw.read(size)
        if not data:
            return b""
        self.seen += len(data)
        return data


def iter_capped_lines(
    stream: BinaryIO, *, max_line: int, max_bytes: int
) -> Iterator[tuple[bytes, bool]]:
    """Yield ``(line, truncated)`` without the newline.

    A line longer than ``max_line`` is yielded once, truncated, and the
    remainder up to the next newline is discarded. ``max_bytes`` bounds
    the total number of bytes pulled from ``stream``.
    """
    if max_line < 1 or max_bytes < 1:
        raise ValueError("caps must be >= 1")
    buf = bytearray()
    total = 0
    discarding = False
    while True:
        chunk = stream.read(65536)
        if not chunk:
            if buf and not discarding:
                yield bytes(buf), False
            return
        total += len(chunk)
        if total > max_bytes:
            raise ReportLimitError(f"stream exceeds {max_bytes} bytes")
        buf.extend(chunk)
        while True:
            newline = buf.find(b"\n")
            if newline < 0:
                break
            line = bytes(buf[:newline])
            if line.endswith(b"\r"):
                line = line[:-1]
            del buf[: newline + 1]
            if discarding:
                discarding = False
                continue
            if len(line) > max_line:
                yield line[:max_line], True
            else:
                yield line, False
        if discarding:
            if len(buf) > max_line:
                buf.clear()
            continue
        if len(buf) > max_line:
            yield bytes(buf[:max_line]), True
            buf.clear()
            discarding = True
