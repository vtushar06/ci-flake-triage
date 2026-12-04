"""A YAML subset loader for the workflow files in this repo.

The dev extra has no YAML library. GitHub Actions files also use ``on`` as a
mapping key and ``${{ }}`` expressions, which a YAML 1.1 loader mishandles.
This parses the indentation, block scalars and quotes these files actually use.
Scalars stay strings, so ``on`` and ``false`` are not turned into booleans.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class YAMLError(ValueError):
    """The file is outside the subset this loader accepts."""


@dataclass(frozen=True)
class _Line:
    lineno: int
    indent: int | None
    text: str


def load(text: str) -> object:
    """Parse ``text``. An empty document is ``None``."""
    lines = _prepare(text)
    index = _skip(lines, 0)
    if index >= len(lines):
        return None
    first = lines[index]
    if first.indent != 0:
        raise YAMLError(f"document must start at column 0 (line {first.lineno})")
    value, index = _parse_block(lines, index, 0)
    index = _skip(lines, index)
    if index < len(lines):
        raise YAMLError(f"trailing content at line {lines[index].lineno}: {lines[index].text}")
    return value


def _prepare(text: str) -> list[_Line]:
    text = text.removeprefix("\ufeff")
    lines: list[_Line] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.strip() == "":
            lines.append(_Line(lineno, None, ""))
            continue
        indent_chars = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in indent_chars:
            raise YAMLError(f"tabs are not allowed in indentation at line {lineno}")
        indent = len(indent_chars)
        lines.append(_Line(lineno, indent, raw[indent:]))
    return lines


def _skip(lines: list[_Line], index: int) -> int:
    while index < len(lines):
        line = lines[index]
        if line.indent is None or line.text.startswith("#"):
            index += 1
            continue
        return index
    return index


def _parse_block(lines: list[_Line], index: int, indent: int) -> tuple[object, int]:
    index = _skip(lines, index)
    if index >= len(lines):
        return None, index
    line = lines[index]
    if line.indent is None or line.indent < indent:
        return None, index
    if line.text.startswith("- "):
        if line.indent != indent:
            raise YAMLError(f"unexpected indent at line {line.lineno}")
        return _parse_list(lines, index, line.indent)
    return _parse_map(lines, index, line.indent)


def _parse_map(lines: list[_Line], index: int, indent: int) -> tuple[dict[str, object], int]:
    mapping: dict[str, object] = {}
    while True:
        index = _skip(lines, index)
        if index >= len(lines):
            break
        line = lines[index]
        if line.indent is None:
            break
        if line.indent < indent:
            break
        if line.indent > indent:
            raise YAMLError(f"unexpected indent at line {line.lineno}")
        if line.text.startswith("- "):
            break
        key, raw, kind = _split_entry(line.text, line.lineno)
        if key in mapping:
            raise YAMLError(f"duplicate key {key!r} at line {line.lineno}")
        if kind == "block":
            if raw is None:
                raise YAMLError(f"missing block header at line {line.lineno}")
            value, index = _parse_block_scalar(lines, index + 1, indent, raw, line.lineno)
        elif kind == "nested":
            value, index = _parse_nested(lines, index + 1, indent)
        else:
            if raw is None:
                raise YAMLError(f"missing value at line {line.lineno}")
            value = _plain_scalar(raw, line.lineno)
            index += 1
            peek = _skip(lines, index)
            if peek < len(lines) and lines[peek].indent is not None and lines[peek].indent > indent:
                raise YAMLError(f"unexpected indent at line {lines[peek].lineno}")
        mapping[key] = value
    return mapping, index


def _parse_list(lines: list[_Line], index: int, indent: int) -> tuple[list[object], int]:
    items: list[object] = []
    while True:
        index = _skip(lines, index)
        if index >= len(lines):
            break
        line = lines[index]
        if line.indent is None or line.indent < indent:
            break
        if line.indent > indent:
            raise YAMLError(f"unexpected indent at line {line.lineno}")
        if not line.text.startswith("- "):
            raise YAMLError(f"expected a list item at line {line.lineno}")
        body = line.text[2:]
        if _looks_like_key(body):
            value, index = _parse_map_first(lines, index, indent + 2, body)
        else:
            value = _plain_scalar(body, line.lineno)
            index += 1
        items.append(value)
    return items, index


def _parse_map_first(
    lines: list[_Line],
    dash_index: int,
    key_indent: int,
    body: str,
) -> tuple[dict[str, object], int]:
    line = lines[dash_index]
    key, raw, kind = _split_entry(body, line.lineno)
    index = dash_index + 1
    if kind == "block":
        if raw is None:
            raise YAMLError(f"missing block header at line {line.lineno}")
        value, index = _parse_block_scalar(lines, index, key_indent, raw, line.lineno)
    elif kind == "nested":
        value, index = _parse_nested(lines, index, key_indent)
    else:
        if raw is None:
            raise YAMLError(f"missing value at line {line.lineno}")
        value = _plain_scalar(raw, line.lineno)
    mapping, index = _parse_map(lines, index, key_indent)
    if key in mapping:
        raise YAMLError(f"duplicate key {key!r} at line {line.lineno}")
    return {key: value, **mapping}, index


def _parse_nested(lines: list[_Line], index: int, key_indent: int) -> tuple[object, int]:
    nxt = _skip(lines, index)
    if nxt >= len(lines):
        return None, nxt
    line = lines[nxt]
    if line.indent is None or line.indent <= key_indent:
        return None, nxt
    return _parse_block(lines, nxt, line.indent)


def _parse_block_scalar(
    lines: list[_Line],
    index: int,
    parent_indent: int,
    header: str,
    header_lineno: int,
) -> tuple[str, int]:
    style, chomp = _block_header(header, header_lineno)
    collected: list[tuple[int | None, str]] = []
    while index < len(lines):
        line = lines[index]
        if line.indent is None:
            collected.append((None, ""))
            index += 1
            continue
        if line.indent <= parent_indent:
            break
        collected.append((line.indent, line.text))
        index += 1
    widths = [indent for indent, _text in collected if indent is not None]
    if not widths:
        return _chomp("", chomp), index
    width = min(widths)
    parts: list[str] = []
    for indent, text in collected:
        if indent is None:
            parts.append("")
        else:
            parts.append(" " * (indent - width) + text)
    if style == "|":
        body = "\n".join(parts) + "\n"
    else:
        body = _fold(parts)
    return _chomp(body, chomp), index


def _block_header(header: str, lineno: int) -> tuple[str, str]:
    if not re.fullmatch(r"[|>][+-]?", header):
        raise YAMLError(f"unsupported block scalar header {header!r} at line {lineno}")
    style = header[0]
    if header.endswith("+"):
        return style, "keep"
    if header.endswith("-"):
        return style, "strip"
    return style, "clip"


def _fold(parts: list[str]) -> str:
    paragraphs: list[list[str]] = [[]]
    for part in parts:
        if part == "":
            if paragraphs[-1]:
                paragraphs.append([])
            continue
        paragraphs[-1].append(part)
    chunks = [" ".join(lines) for lines in paragraphs if lines]
    if not chunks:
        return ""
    return "\n".join(chunks) + "\n"


def _chomp(text: str, mode: str) -> str:
    if mode == "keep":
        return text
    stripped = text.rstrip("\n")
    if mode == "strip":
        return stripped
    if stripped == "":
        return ""
    return stripped + "\n"


def _split_entry(text: str, lineno: int) -> tuple[str, str | None, str]:
    colon = text.find(":")
    if colon <= 0:
        raise YAMLError(f"expected a key at line {lineno}: {text}")
    key = text[:colon]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise YAMLError(f"unsupported key {key!r} at line {lineno}")
    rest = text[colon + 1 :]
    if rest == "":
        return key, None, "nested"
    if not rest.startswith(" "):
        raise YAMLError(f"expected ': ' at line {lineno}")
    raw = rest.strip()
    if raw == "":
        return key, None, "nested"
    if re.fullmatch(r"[|>][+-]?", raw):
        return key, raw, "block"
    return key, raw, "scalar"


def _looks_like_key(text: str) -> bool:
    colon = text.find(":")
    if colon <= 0:
        return False
    key = text[:colon]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return False
    rest = text[colon + 1 :]
    return rest == "" or rest.startswith(" ")


def _plain_scalar(raw: str, lineno: int) -> str:
    if raw[:1] in {"'", '"'}:
        value, rest = _quoted(raw, lineno)
        rest = rest.strip()
        if rest and not rest.startswith("#"):
            raise YAMLError(f"trailing characters at line {lineno}: {rest}")
        return value
    if " #" in raw:
        raw = raw.split(" #", 1)[0].rstrip()
    return raw


def _quoted(text: str, lineno: int) -> tuple[str, str]:
    quote = text[0]
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if quote == "'" and char == "'" and index + 1 < len(text) and text[index + 1] == "'":
            out.append("'")
            index += 2
            continue
        if quote == '"' and char == "\\":
            if index + 1 >= len(text):
                raise YAMLError(f"dangling escape at line {lineno}")
            nxt = text[index + 1]
            mapped = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}
            if nxt not in mapped:
                raise YAMLError(f"unsupported escape \\{nxt} at line {lineno}")
            out.append(mapped[nxt])
            index += 2
            continue
        if char == quote:
            return "".join(out), text[index + 1 :]
        out.append(char)
        index += 1
    raise YAMLError(f"unterminated string at line {lineno}")
