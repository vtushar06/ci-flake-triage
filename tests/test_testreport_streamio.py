"""The bounded and replayable readers used for untrusted report streams."""

from __future__ import annotations

import io

import pytest
from flaketriage.testreport.errors import ReportLimitError
from flaketriage.testreport.streamio import BoundedReader, PrefixReader, iter_capped_lines


class _Chunky(io.BytesIO):
    """A stream that never returns more than four bytes at a time."""

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0:
            return super().read()
        return super().read(min(size, 4))


def test_prefix_reader_replays_the_prefix_then_follows_the_stream() -> None:
    reader = PrefixReader(b"abc", io.BytesIO(b"defg"))
    assert reader.read(2) == b"ab"
    assert reader.read(3) == b"cde"
    assert reader.read(10) == b"fg"
    assert reader.read(1) == b""


def test_prefix_reader_read_all_returns_everything_once() -> None:
    reader = PrefixReader(b"abc", io.BytesIO(b"defg"))
    assert reader.read() == b"abcdefg"
    assert reader.read() == b""


def test_prefix_reader_treats_none_as_read_all() -> None:
    assert PrefixReader(b"abc", io.BytesIO(b"defg")).read(None) == b"abcdefg"


def test_prefix_reader_with_an_empty_prefix_is_the_stream() -> None:
    assert PrefixReader(b"", io.BytesIO(b"xy")).read(5) == b"xy"


def test_bounded_reader_accepts_a_stream_exactly_at_the_limit() -> None:
    reader = BoundedReader(io.BytesIO(b"12345"), 5)
    assert reader.read() == b"12345"
    assert reader.seen == 5
    assert reader.read() == b""


def test_bounded_reader_rejects_one_byte_over_the_limit() -> None:
    reader = BoundedReader(io.BytesIO(b"123456"), 5)
    assert reader.read(5) == b"12345"
    with pytest.raises(ReportLimitError, match="stream exceeds 5 bytes"):
        reader.read(1)


def test_bounded_reader_keeps_refusing_after_it_has_tripped() -> None:
    reader = BoundedReader(io.BytesIO(b"123456"), 5)
    reader.read(5)
    with pytest.raises(ReportLimitError):
        reader.read(1)
    with pytest.raises(ReportLimitError):
        reader.read(1)


def test_bounded_reader_never_hands_out_more_than_the_limit_in_one_read() -> None:
    reader = BoundedReader(io.BytesIO(b"1234567"), 5)
    assert reader.read() == b"12345"
    with pytest.raises(ReportLimitError):
        reader.read()


def test_bounded_reader_sized_read_under_the_limit() -> None:
    reader = BoundedReader(io.BytesIO(b"abc"), 10)
    assert reader.read(2) == b"ab"
    assert reader.seen == 2


def test_bounded_reader_needs_a_positive_limit() -> None:
    with pytest.raises(ValueError, match="limit must be >= 1"):
        BoundedReader(io.BytesIO(b""), 0)


def _lines(data: bytes, *, max_line: int = 10, max_bytes: int = 100) -> list[tuple[bytes, bool]]:
    return list(iter_capped_lines(io.BytesIO(data), max_line=max_line, max_bytes=max_bytes))


def test_lines_are_split_on_lf_and_crlf_and_the_last_needs_no_newline() -> None:
    assert _lines(b"a\r\nbb\nccc") == [(b"a", False), (b"bb", False), (b"ccc", False)]


def test_blank_lines_are_kept() -> None:
    assert _lines(b"\n\n") == [(b"", False), (b"", False)]


def test_an_empty_stream_has_no_lines() -> None:
    assert _lines(b"") == []


def test_a_long_line_is_truncated_and_the_rest_of_it_dropped() -> None:
    assert _lines(b"abcdefgh\nok\n", max_line=3) == [(b"abc", True), (b"ok", False)]


def test_a_long_last_line_without_a_newline_is_truncated() -> None:
    assert _lines(b"abcdefgh", max_line=3) == [(b"abc", True)]


def test_a_long_line_arriving_in_small_chunks_is_still_truncated_once() -> None:
    stream = _Chunky(b"abcdefghij\nz\n")
    lines = list(iter_capped_lines(stream, max_line=3, max_bytes=100))
    assert lines == [(b"abc", True), (b"z", False)]


def test_a_stream_over_the_byte_cap_is_rejected() -> None:
    with pytest.raises(ReportLimitError, match="stream exceeds 10 bytes"):
        _lines(b"x" * 20, max_line=3, max_bytes=10)


@pytest.mark.parametrize(("max_line", "max_bytes"), [(0, 1), (1, 0)])
def test_caps_must_be_positive(max_line: int, max_bytes: int) -> None:
    with pytest.raises(ValueError, match="caps must be >= 1"):
        _lines(b"", max_line=max_line, max_bytes=max_bytes)
