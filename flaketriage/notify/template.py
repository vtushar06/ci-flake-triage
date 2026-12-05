"""A small template language for notification bodies.

The language is deliberately not Jinja. It substitutes ``{{ path }}``,
runs ``| filters``, and understands ``if`` and ``for``. A missing name is
an error unless ``| default(...)`` replaces it, so a typo in a webhook
body fails the command instead of sending a blank field.

``escape`` is applied to interpolated values and not to the literal text
around them, which is how a Slack template can contain ``*bold*`` while a
signature that contains ``<`` does not break mrkdwn.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

MAX_TEMPLATE = 64_000
MAX_OUTPUT = 500_000
MAX_DEPTH = 8

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_OPS = ("==", "!=", ">=", "<=", ">", "<")
_FILTERS = frozenset(
    {"upper", "lower", "trim", "truncate", "default", "join", "length", "percent", "json", "first"}
)

Step = str | int
Escape = Callable[[str], str]


class TemplateError(Exception):
    """The template cannot be parsed or rendered. The message names the tag."""


class _Missing:
    def __repr__(self) -> str:
        return "missing"


_MISSING = _Missing()


@dataclass(frozen=True)
class _Filter:
    name: str
    args: tuple[Any, ...]


@dataclass(frozen=True)
class _Text:
    text: str


@dataclass(frozen=True)
class _Expr:
    path: tuple[Step, ...]
    filters: tuple[_Filter, ...]
    raw: str
    trim_left: bool
    trim_right: bool


@dataclass(frozen=True)
class _Value:
    literal: Any
    path: tuple[Step, ...] | None


@dataclass(frozen=True)
class _If:
    negative: bool
    path: tuple[Step, ...]
    op: str | None
    right: _Value | None
    yes: tuple[Node, ...]
    no: tuple[Node, ...]
    trim_left: bool
    trim_right: bool


@dataclass(frozen=True)
class _For:
    name: str
    path: tuple[Step, ...]
    body: tuple[Node, ...]
    trim_left: bool
    trim_right: bool


Node = _Text | _Expr | _If | _For


def compile_template(template: str) -> None:
    """Raise ``TemplateError`` when ``template`` will never render."""
    _parse(template)


def render(
    template: str,
    context: Mapping[str, Any],
    *,
    escape: Escape | None = None,
) -> str:
    """Render ``template``. ``context`` values are reached by dotted names."""
    nodes = _parse(template)
    return _render(nodes, [dict(context)], escape, depth=0)


def _parse(template: str) -> tuple[Node, ...]:
    if len(template) > MAX_TEMPLATE:
        raise TemplateError(f"template is longer than {MAX_TEMPLATE} characters")
    tokens = _tokenize(template)
    nodes, leftover = _blocks(tokens, stop=frozenset())
    if leftover:
        raise TemplateError(f"unexpected {' '.join(leftover)}")
    return tuple(nodes)


def _tokenize(template: str) -> list[tuple[Any, ...]]:
    tokens: list[tuple[Any, ...]] = []
    buf: list[str] = []
    index = 0
    size = len(template)
    while index < size:
        opener = template.startswith("{{", index) or template.startswith("{%", index)
        if not opener:
            buf.append(template[index])
            index += 1
            continue
        if buf:
            tokens.append(("text", "".join(buf)))
            buf = []
        kind = "expr" if template.startswith("{{", index) else "tag"
        closer = "}}" if kind == "expr" else "%}"
        trim_left = index + 2 < size and template[index + 2] == "-"
        start = index + 2 + (1 if trim_left else 0)
        end = template.find(closer, start)
        if end < 0:
            raise TemplateError(f"unclosed {{{{{kind}}}}}")
        body = template[start:end]
        trim_right = body.rstrip().endswith("-") and not body.rstrip().endswith(closer)
        # A body that ends with '-' trims the following whitespace. The dash
        # is not part of the expression. A filter argument may contain a
        # dash in the middle, so only a final dash counts.
        if trim_right:
            body = body.rstrip()[:-1]
        tokens.append((kind, body.strip(), trim_left, trim_right))
        index = end + len(closer)
    if buf:
        tokens.append(("text", "".join(buf)))
    return tokens


def _blocks(
    tokens: list[tuple[Any, ...]], stop: frozenset[str]
) -> tuple[list[Node], tuple[Any, ...] | None]:
    nodes: list[Node] = []
    while tokens:
        token = tokens.pop(0)
        kind = token[0]
        if kind == "text":
            nodes.append(_Text(token[1]))
            continue
        if kind == "expr":
            nodes.append(_expression(token[1], token[2], token[3]))
            continue
        name, rest = _tag(token[1])
        trim_left, trim_right = token[2], token[3]
        if name in stop:
            return nodes, (name, rest, trim_left, trim_right)
        if name == "if":
            nodes.append(_parse_if(rest, tokens, trim_left, trim_right))
            continue
        if name == "for":
            nodes.append(_parse_for(rest, tokens, trim_left, trim_right))
            continue
        if name in {"else", "endif", "endfor"}:
            raise TemplateError(f"unexpected {{% {name} %}}")
        raise TemplateError(f"unknown tag {name!r}")
    if stop:
        raise TemplateError(f"unclosed block; expected {', '.join(sorted(stop))}")
    return nodes, None


def _tag(body: str) -> tuple[str, str]:
    parts = body.split(None, 1)
    if not parts:
        raise TemplateError("empty {% %} tag")
    return parts[0], parts[1] if len(parts) > 1 else ""


def _parse_if(rest: str, tokens: list[tuple[Any, ...]], trim_left: bool, trim_right: bool) -> _If:
    negative, path, op, right = _condition(rest)
    yes, closer = _blocks(tokens, stop=frozenset({"else", "endif"}))
    no: list[Node] = []
    if closer is None:
        raise TemplateError("unclosed {% if %}")
    if closer[0] == "else":
        if closer[1].strip():
            raise TemplateError("{% else %} does not take a condition")
        no_nodes, end = _blocks(tokens, stop=frozenset({"endif"}))
        if end is None or end[0] != "endif":
            raise TemplateError("unclosed {% else %}")
        if end[1].strip():
            raise TemplateError("{% endif %} does not take a condition")
        no = no_nodes
    elif closer[1].strip():
        raise TemplateError("{% endif %} does not take a condition")
    return _If(negative, path, op, right, tuple(yes), tuple(no), trim_left, trim_right)


def _parse_for(rest: str, tokens: list[tuple[Any, ...]], trim_left: bool, trim_right: bool) -> _For:
    matched = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s+in\s+(\S.*)", rest.strip(), re.DOTALL)
    if matched is None:
        raise TemplateError(f"{{% for %}} must look like 'for name in path', got {rest!r}")
    name, path_text = matched.group(1), matched.group(2).strip()
    if name == "loop":
        raise TemplateError("{% for %} cannot bind the name 'loop'")
    path = _path(path_text)
    body, closer = _blocks(tokens, stop=frozenset({"endfor"}))
    if closer is None or closer[0] != "endfor":
        raise TemplateError("unclosed {% for %}")
    if closer[1].strip():
        raise TemplateError("{% endfor %} does not take a condition")
    return _For(name, path, tuple(body), trim_left, trim_right)


def _condition(text: str) -> tuple[bool, tuple[Step, ...], str | None, _Value | None]:
    body = text.strip()
    if not body:
        raise TemplateError("{% if %} needs a condition")
    negative = False
    if body.startswith("not ") or body == "not":
        negative = True
        body = body[3:].strip()
        if not body:
            raise TemplateError("{% if not %} needs a name")
    for op in _OPS:
        index = _find_op(body, op)
        if index < 0:
            continue
        if negative:
            raise TemplateError("write != rather than 'not' around a comparison")
        left = body[:index].strip()
        right = body[index + len(op) :].strip()
        if not left or not right:
            raise TemplateError(f"comparison {op} is missing a side")
        return False, _path(left), op, _value(right)
    return negative, _path(body), None, None


def _expression(body: str, trim_left: bool, trim_right: bool) -> _Expr:
    parts = _split_pipes(body)
    if not parts or not parts[0].strip():
        raise TemplateError("empty {{ }}")
    path = _path(parts[0].strip())
    filters = tuple(_filter(part) for part in parts[1:])
    return _Expr(path, filters, body.strip(), trim_left, trim_right)


def _filter(text: str) -> _Filter:
    body = text.strip()
    matched = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:\((.*)\))?\s*", body, re.DOTALL)
    if matched is None:
        raise TemplateError(f"bad filter {text!r}")
    name = matched.group(1)
    if name not in _FILTERS:
        known = ", ".join(sorted(_FILTERS))
        raise TemplateError(f"unknown filter {name!r}; known filters: {known}")
    raw_args = matched.group(2)
    args: tuple[Any, ...] = ()
    if raw_args is not None:
        args = tuple(_argument(part) for part in _split_args(raw_args) if part.strip())
    _check_filter_arity(name, args)
    return _Filter(name, args)


def _check_filter_arity(name: str, args: tuple[Any, ...]) -> None:
    if name in {"upper", "lower", "trim", "length", "json", "first"} and args:
        raise TemplateError(f"{name} takes no arguments")
    if name == "default" and len(args) != 1:
        raise TemplateError("default takes one argument")
    if name == "truncate" and (
        len(args) != 1 or isinstance(args[0], bool) or not isinstance(args[0], int)
    ):
        raise TemplateError("truncate takes one integer")
    if name == "truncate" and isinstance(args[0], int) and args[0] < 1:
        raise TemplateError("truncate length must be >= 1")
    if name == "join" and len(args) != 1:
        raise TemplateError("join takes one separator")
    if (
        name == "percent"
        and args
        and (isinstance(args[0], bool) or not isinstance(args[0], int) or not 0 <= args[0] <= 6)
    ):
        raise TemplateError("percent digits must be an integer from 0 to 6")
    if name == "percent" and len(args) > 1:
        raise TemplateError("percent takes at most one argument")


def _path(text: str) -> tuple[Step, ...]:
    if not text or any(char.isspace() for char in text):
        raise TemplateError(f"path {text!r} is not a name")
    steps: list[Step] = []
    index = 0
    matched = _IDENT.match(text)
    if matched is None:
        raise TemplateError(f"path {text!r} must start with a name")
    steps.append(matched.group())
    index = matched.end()
    while index < len(text):
        if text[index] == ".":
            matched = _IDENT.match(text, index + 1)
            if matched is None:
                raise TemplateError(f"path {text!r} has an empty component")
            steps.append(matched.group())
            index = matched.end()
            continue
        if text[index] == "[":
            end = text.find("]", index + 1)
            if end < 0:
                raise TemplateError(f"path {text!r} has an unclosed index")
            inside = text[index + 1 : end].strip()
            if inside.isdigit():
                steps.append(int(inside))
            elif len(inside) >= 2 and inside[0] == inside[-1] == '"':
                steps.append(_unquote(inside))
            else:
                raise TemplateError(f"path index {inside!r} must be a number or a quoted string")
            index = end + 1
            continue
        raise TemplateError(f"path {text!r} has an unexpected {text[index]!r}")
    return tuple(steps)


def _value(text: str) -> _Value:
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return _Value(_unquote(text), None)
    if re.fullmatch(r"-?\d+", text):
        return _Value(int(text), None)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return _Value(float(text), None)
    return _Value(None, _path(text))


def _argument(text: str) -> Any:
    body = text.strip()
    if len(body) >= 2 and body[0] == body[-1] == '"':
        return _unquote(body)
    if re.fullmatch(r"-?\d+", body):
        return int(body)
    if re.fullmatch(r"-?\d+\.\d+", body):
        return float(body)
    raise TemplateError(f"filter argument {body!r} must be a number or a quoted string")


def _unquote(text: str) -> str:
    body = text[1:-1]
    out: list[str] = []
    index = 0
    while index < len(body):
        if body[index] == "\\" and index + 1 < len(body):
            mapping = {'"': '"', "\\": "\\", "n": "\n", "t": "\t"}
            out.append(mapping.get(body[index + 1], body[index + 1]))
            index += 2
            continue
        out.append(body[index])
        index += 1
    return "".join(out)


def _split_pipes(text: str) -> list[str]:
    return _split_on(text, "|")


def _split_args(text: str) -> list[str]:
    if text.strip() == "":
        return []
    return _split_on(text, ",")


def _split_on(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"' and not _escaped(text, index):
            quoted = not quoted
        if char == separator and not quoted:
            parts.append("".join(buf))
            buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    if quoted:
        raise TemplateError("unclosed quote")
    parts.append("".join(buf))
    return parts


def _find_op(text: str, op: str) -> int:
    quoted = False
    index = 0
    while index < len(text):
        if text[index] == '"' and not _escaped(text, index):
            quoted = not quoted
        if not quoted and text.startswith(op, index):
            return index
        index += 1
    return -1


def _escaped(text: str, index: int) -> bool:
    slashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        slashes += 1
        cursor -= 1
    return slashes % 2 == 1


def _render(
    nodes: Sequence[Node],
    stack: list[dict[str, Any]],
    escape: Escape | None,
    *,
    depth: int,
) -> str:
    if depth > MAX_DEPTH:
        raise TemplateError(f"template is nested more than {MAX_DEPTH} levels")
    out: list[str] = []
    skip_leading = False
    for index, node in enumerate(nodes):
        if isinstance(node, _Text):
            text = node.text
            if skip_leading:
                text = text.lstrip(" \t\r\n")
                skip_leading = False
            if index + 1 < len(nodes) and _trim_left(nodes[index + 1]):
                text = text.rstrip(" \t\r\n")
            out.append(text)
            continue
        if _trim_left(node) and out:
            out[-1] = out[-1].rstrip(" \t\r\n")
        rendered = _render_node(node, stack, escape, depth)
        if _trim_right(node):
            rendered = rendered.rstrip(" \t\r\n")
            skip_leading = True
        out.append(rendered)
        if sum(len(part) for part in out) > MAX_OUTPUT:
            raise TemplateError(f"rendered template is longer than {MAX_OUTPUT} characters")
    return "".join(out)


def _trim_left(node: Node) -> bool:
    return bool(getattr(node, "trim_left", False))


def _trim_right(node: Node) -> bool:
    return bool(getattr(node, "trim_right", False))


def _render_node(
    node: Node,
    stack: list[dict[str, Any]],
    escape: Escape | None,
    depth: int,
) -> str:
    if isinstance(node, _Expr):
        return _render_expr(node, stack, escape)
    if isinstance(node, _If):
        truth = _condition_result(node, stack)
        branch = node.yes if truth else node.no
        return _render(branch, stack, escape, depth=depth + 1)
    if isinstance(node, _For):
        return _render_for(node, stack, escape, depth)
    return ""


def _render_expr(node: _Expr, stack: list[dict[str, Any]], escape: Escape | None) -> str:
    value: Any = _lookup(stack, node.path)
    for filt in node.filters:
        value = _apply(value, filt, node.raw)
    if value is _MISSING:
        raise TemplateError(f"unknown name in {{{{{node.raw}}}}}")
    if isinstance(value, str):
        text = value
    elif value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (date, datetime)):
        text = value.isoformat()
    elif isinstance(value, (list, tuple)):
        text = ", ".join(_render_expr_piece(item) for item in value)
    else:
        text = str(value)
    skip_escape = bool(node.filters) and node.filters[-1].name == "json"
    if escape is not None and not skip_escape:
        text = escape(text)
    return text


def _render_expr_piece(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _render_for(
    node: _For,
    stack: list[dict[str, Any]],
    escape: Escape | None,
    depth: int,
) -> str:
    found = _lookup(stack, node.path)
    if found is _MISSING or found is None:
        items: Sequence[Any] = ()
    elif isinstance(found, (list, tuple)):
        items = found
    else:
        shown = ".".join(str(step) for step in node.path)
        raise TemplateError(f"{shown} is not a list")
    total = len(items)
    parts: list[str] = []
    for index, item in enumerate(items):
        frame = {
            node.name: item,
            "loop": {
                "index": index + 1,
                "index0": index,
                "first": index == 0,
                "last": index == total - 1,
                "length": total,
            },
        }
        parts.append(_render(node.body, [*stack, frame], escape, depth=depth + 1))
    return "".join(parts)


def _condition_result(node: _If, stack: list[dict[str, Any]]) -> bool:
    left = _lookup(stack, node.path)
    if node.op is None or node.right is None:
        truth = _truthy(left)
    else:
        right = node.right.literal if node.right.path is None else _lookup(stack, node.right.path)
        truth = _compare(left, node.op, right)
    return not truth if node.negative else truth


def _truthy(value: Any) -> bool:
    if value is _MISSING or value is None:
        return False
    if isinstance(value, (str, list, tuple, dict)):
        return bool(value)
    return bool(value)


def _compare(left: Any, op: str, right: Any) -> bool:
    if left is _MISSING or right is _MISSING:
        return op == "!="
    if _both_numbers(left, right):
        first: Any = float(left)
        second: Any = float(right)
    else:
        first = _render_expr_piece(left)
        second = _render_expr_piece(right)
    if op == "==":
        return bool(first == second)
    if op == "!=":
        return bool(first != second)
    if op == ">":
        return bool(first > second)
    if op == "<":
        return bool(first < second)
    if op == ">=":
        return bool(first >= second)
    return bool(first <= second)


def _both_numbers(left: Any, right: Any) -> bool:
    return (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and isinstance(right, (int, float))
        and not isinstance(right, bool)
    )


def _lookup(stack: Sequence[Mapping[str, Any]], path: Sequence[Step]) -> Any:
    if not path or not isinstance(path[0], str):
        return _MISSING
    current: Any = _MISSING
    for frame in reversed(stack):
        if path[0] in frame:
            current = frame[path[0]]
            break
    if current is _MISSING:
        return _MISSING
    for step in path[1:]:
        current = _step(current, step)
        if current is _MISSING:
            return _MISSING
    return current


def _step(current: Any, step: Step) -> Any:
    if current is _MISSING or current is None:
        return _MISSING
    if isinstance(step, int):
        if isinstance(current, (list, tuple)) and 0 <= step < len(current):
            return current[step]
        return _MISSING
    if isinstance(current, Mapping):
        if step in current:
            return current[step]
        return _MISSING
    if step.startswith("_"):
        return _MISSING
    if hasattr(current, step):
        value = getattr(current, step)
        if callable(value):
            return _MISSING
        return value
    return _MISSING


def _apply(value: Any, filt: _Filter, raw: str) -> Any:
    if filt.name == "default":
        if value is _MISSING or value is None or value == "":
            return filt.args[0]
        return value
    if value is _MISSING:
        return _MISSING
    if filt.name == "upper":
        return _text(value, raw).upper()
    if filt.name == "lower":
        return _text(value, raw).lower()
    if filt.name == "trim":
        return _text(value, raw).strip()
    if filt.name == "truncate":
        return _truncate(_text(value, raw), int(filt.args[0]))
    if filt.name == "length":
        if isinstance(value, (str, list, tuple, dict)):
            return len(value)
        raise TemplateError(f"length needs a string or a list in {{{{{raw}}}}}")
    if filt.name == "join":
        if not isinstance(value, (list, tuple)):
            raise TemplateError(f"join needs a list in {{{{{raw}}}}}")
        return str(filt.args[0]).join(_render_expr_piece(item) for item in value)
    if filt.name == "first":
        if isinstance(value, (list, tuple)):
            return value[0] if value else _MISSING
        raise TemplateError(f"first needs a list in {{{{{raw}}}}}")
    if filt.name == "percent":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TemplateError(f"percent needs a number in {{{{{raw}}}}}")
        digits = int(filt.args[0]) if filt.args else 2
        return f"{float(value) * 100:.{digits}f}"
    if filt.name == "json":
        return json.dumps(_jsonable(value), ensure_ascii=False)
    raise TemplateError(f"unknown filter {filt.name!r}")


def _text(value: Any, raw: str) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise TemplateError(f"filter needs text in {{{{{raw}}}}}")


def _truncate(text: str, length: int) -> str:
    if len(text) <= length:
        return text
    if length == 1:
        return "…"
    return text[: length - 1] + "…"


def _jsonable(value: Any) -> Any:
    if value is _MISSING or value is None or isinstance(value, (str, int, float, bool)):
        return None if value is _MISSING else value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return str(value)
