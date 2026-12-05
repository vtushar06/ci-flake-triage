"""JUnit XML, including the shapes pytest, Surefire, Gradle, Jest, and CTest write.

The element names are the same. The differences that matter for a flake
key are the classname, the file attribute, a Gradle ``()`` suffix, and
Surefire's rerun elements:

- ``<flakyFailure>`` / ``<flakyError>`` mean the test failed and a later
  rerun inside that one invocation passed. The case is a pass, and it
  is an intra-attempt flake. The failure text is kept so the report can
  show what flaked.
- ``<rerunFailure>`` / ``<rerunError>`` followed by ``<failure>`` or
  ``<error>`` means every rerun failed. The case is a failure. It is
  not a flake.
- CTest sets ``status`` (``run``, ``fail``, ``notrun``, ``disabled``)
  and often a ``cmake_labels`` property.
- pytest sets the suite name to ``pytest``, puts the path in ``file``,
  and types skips as ``pytest.skip`` or ``pytest.xfail``.
- Jest-junit puts the describe path in ``classname`` (spaces included)
  and the source file in ``file`` when the reporter was told to.

Suite-level ``<system-out>`` is ignored. It is not attributable to a
test, and Surefire in particular writes a lot of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import BinaryIO

from .errors import ReportLimitError
from .limits import Limits
from .messages import TextCap, join_parts
from .model import (
    TestResult,
    classname_looks_java,
    ctest_identity,
    java_identity,
    jest_identity,
    junit_identity,
    make_result,
    parse_line_number,
    parse_seconds,
    pytest_junit_identity,
)
from .xmlsafe import XmlTarget, local_name, parse_xml

_RERUN_TAGS = frozenset({"flakyFailure", "flakyError", "rerunFailure", "rerunError"})
_FAILURE_TAGS = frozenset(
    {"failure", "error", "flakyFailure", "flakyError", "rerunFailure", "rerunError"}
)
_SKIP_STATUS = frozenset({"notrun", "disabled", "skipped", "skip"})
_FAIL_STATUS = frozenset({"fail", "failed", "failure"})
_JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")


@dataclass
class JunitDocument:
    """Every case in document order, plus warnings that did not abort the parse."""

    results: tuple[TestResult, ...]
    warnings: tuple[str, ...]
    truncated: bool
    format: str = "junit"


@dataclass
class _Piece:
    tag: str
    message: str
    type_name: str
    body: TextCap


@dataclass
class _Suite:
    name: str
    prop_names: set[str] = field(default_factory=set)
    labels: list[str] = field(default_factory=list)


@dataclass
class _Case:
    attrib: dict[str, str]
    suite_names: list[str]
    prop_names: set[str]
    labels: list[str]
    failures: list[_Piece] = field(default_factory=list)
    errors: list[_Piece] = field(default_factory=list)
    flaky: list[_Piece] = field(default_factory=list)
    reruns: list[_Piece] = field(default_factory=list)
    skipped: _Piece | None = None
    stdout: TextCap | None = None
    stderr: TextCap | None = None
    child_tags: set[str] = field(default_factory=set)
    truncated: bool = False


class _JunitTarget(XmlTarget):
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.results: list[TestResult] = []
        self.warnings: list[str] = []
        self.truncated = False
        self.depth = 0
        self.suites: list[_Suite] = []
        self.cases: list[_Case] = []
        self._open: _Piece | None = None
        self._stdout: TextCap | None = None
        self._stderr: TextCap | None = None
        self._prop_name = ""
        self._prop_value = ""
        self._prop_body: TextCap | None = None
        self._in_properties = 0
        self._ordinals: dict[str, int] = {}

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.depth += 1
        if self.depth > self.limits.max_depth:
            raise ReportLimitError(f"XML nesting exceeds {self.limits.max_depth}")
        name = local_name(tag)
        attrs, cut = _bound_attrs(attrib, self.limits.max_attr_chars, self.limits.max_attributes)
        if cut:
            self.truncated = True
        if name == "testsuite":
            parent = self.suites[-1] if self.suites else None
            suite = _Suite(name=attrs.get("name", "").strip())
            if parent is not None:
                suite.prop_names.update(parent.prop_names)
                suite.labels.extend(parent.labels)
            self.suites.append(suite)
            return
        if name == "testcase":
            self._start_case(attrs)
            return
        case = self.cases[-1] if self.cases else None
        if case is not None:
            case.child_tags.add(name)
        if name in _FAILURE_TAGS and case is not None:
            self._open = _Piece(
                tag=name,
                message=attrs.get("message", ""),
                type_name=attrs.get("type", ""),
                body=TextCap(self.limits.max_capture_chars),
            )
            return
        if name == "skipped" and case is not None:
            self._open = _Piece(
                tag="skipped",
                message=attrs.get("message", ""),
                type_name=attrs.get("type", ""),
                body=TextCap(self.limits.max_capture_chars),
            )
            return
        if name == "system-out" and case is not None:
            cap = TextCap(self.limits.max_capture_chars, tail=True)
            case.stdout = cap
            self._stdout = cap
            return
        if name == "system-err" and case is not None:
            cap = TextCap(self.limits.max_capture_chars, tail=True)
            case.stderr = cap
            self._stderr = cap
            return
        if name == "properties":
            self._in_properties += 1
            return
        if name == "property" and self._in_properties:
            self._prop_name = attrs.get("name", "").strip()
            self._prop_value = attrs.get("value", "")
            self._prop_body = TextCap(self.limits.max_attr_chars)

    def end(self, tag: str) -> None:
        name = local_name(tag)
        if name == "testsuite" and self.suites:
            self.suites.pop()
        elif name == "testcase" and self.cases:
            self._finish_case(self.cases.pop())
        elif name in _FAILURE_TAGS and self._open is not None and self.cases:
            self._store_piece(self.cases[-1], name, self._open)
            self._open = None
        elif name == "skipped" and self._open is not None and self.cases:
            self.cases[-1].skipped = self._open
            self._open = None
        elif name == "system-out":
            self._stdout = None
        elif name == "system-err":
            self._stderr = None
        elif name == "properties" and self._in_properties:
            self._in_properties -= 1
        elif name == "property" and self._prop_name:
            value = self._prop_value
            if not value and self._prop_body is not None:
                value = self._prop_body.value()
            self._record_property(self._prop_name, value)
            self._prop_name = ""
            self._prop_value = ""
            self._prop_body = None
        self.depth -= 1

    def data(self, text: str) -> None:
        if self._open is not None:
            self._open.body.add(text)
            return
        if self._stdout is not None:
            self._stdout.add(text)
            return
        if self._stderr is not None:
            self._stderr.add(text)
            return
        if self._prop_body is not None and not self._prop_value:
            self._prop_body.add(text)

    def _start_case(self, attrs: dict[str, str]) -> None:
        if len(self.results) >= self.limits.max_cases:
            self.truncated = True
            raise ReportLimitError(f"more than {self.limits.max_cases} test cases")
        suite = self.suites[-1] if self.suites else None
        case = _Case(
            attrib=attrs,
            suite_names=[item.name for item in self.suites if item.name],
            prop_names=set(suite.prop_names) if suite else set(),
            labels=list(suite.labels) if suite else [],
        )
        self.cases.append(case)

    def _store_piece(self, case: _Case, name: str, piece: _Piece) -> None:
        if piece.body.truncated:
            case.truncated = True
        if name == "failure":
            case.failures.append(piece)
        elif name == "error":
            case.errors.append(piece)
        elif name in {"flakyFailure", "flakyError"}:
            case.flaky.append(piece)
        else:
            case.reruns.append(piece)

    def _record_property(self, name: str, value: str) -> None:
        target_names: set[str]
        target_labels: list[str]
        if self.cases:
            target_names = self.cases[-1].prop_names
            target_labels = self.cases[-1].labels
        elif self.suites:
            target_names = self.suites[-1].prop_names
            target_labels = self.suites[-1].labels
        else:
            return
        target_names.add(name)
        if name == "cmake_labels":
            for label in _split_labels(value, self.limits.max_labels):
                if label not in target_labels and len(target_labels) < self.limits.max_labels:
                    target_labels.append(label)

    def _finish_case(self, case: _Case) -> None:
        if case.stdout is not None and case.stdout.truncated:
            case.truncated = True
        if case.stderr is not None and case.stderr.truncated:
            case.truncated = True
        attrs = case.attrib
        classname = attrs.get("classname", "").strip()
        raw_name = attrs.get("name", "").strip()
        file_attr = attrs.get("file", "") or attrs.get("filename", "")
        status_attr = attrs.get("status", "").strip().lower()
        skipped_type = case.skipped.type_name if case.skipped is not None else ""
        variant = detect_variant(
            suite_names=case.suite_names,
            classname=classname,
            file=file_attr,
            test_name=raw_name,
            status_attr=status_attr,
            child_tags=case.child_tags,
            prop_names=case.prop_names,
            skipped_type=skipped_type,
        )
        suite, name, parameters, file, key, framework = _identity(
            variant, classname, raw_name, file_attr
        )
        if not raw_name and not classname and not file:
            self.warnings.append("skipped a testcase with no name, classname, or file")
            return
        status, intra = _status(case, status_attr)
        message, message_type, cut = _message(case, status, self.limits.max_message_chars)
        ordinal = self._ordinals.get(key, 0)
        self._ordinals[key] = ordinal + 1
        result = make_result(
            framework=framework,
            suite=suite,
            name=name,
            parameters=parameters,
            file=file,
            line=parse_line_number(attrs.get("line", attrs.get("lineno"))),
            key=key,
            status=status,
            variant=variant,
            format="junit",
            duration_s=parse_seconds(attrs.get("time")),
            message=message,
            message_type=message_type,
            ordinal=ordinal,
            position=len(self.results),
            intra_flake=intra,
            truncated=case.truncated or cut or self.truncated,
            labels=tuple(case.labels),
            limits=self.limits,
        )
        self.results.append(result)


def parse_junit(stream: BinaryIO, limits: Limits | None = None) -> JunitDocument:
    """Parse one JUnit document from ``stream``."""
    caps = limits or Limits()
    target = _JunitTarget(caps)
    try:
        parse_xml(stream, target, caps)
    except ReportLimitError as exc:
        target.truncated = True
        target.warnings.append(str(exc))
    return JunitDocument(
        results=tuple(target.results),
        warnings=tuple(target.warnings),
        truncated=target.truncated,
    )


def detect_variant(
    *,
    suite_names: list[str],
    classname: str,
    file: str,
    test_name: str,
    status_attr: str,
    child_tags: set[str],
    prop_names: set[str],
    skipped_type: str,
) -> str:
    """Which producer wrote this case.

    The order is most specific first. Surefire and Gradle both become
    the ``java:`` key, so mixing those two labels up does not split one
    test into two. Pytest, Jest, and CTest do not share a key with them.
    """
    if status_attr or "cmake_labels" in prop_names:
        return "ctest"
    if any(name.lower() == "pytest" for name in suite_names) or skipped_type.lower().startswith(
        "pytest."
    ):
        return "pytest"
    if file.lower().endswith(".py"):
        return "pytest"
    file_lower = file.lower()
    class_lower = classname.lower()
    if (
        any("jest" in name.lower() for name in suite_names)
        or file_lower.endswith(_JS_SUFFIXES)
        or class_lower.endswith(_JS_SUFFIXES)
        or (" " in classname and not classname_looks_java(classname))
    ):
        return "jest"
    if child_tags & _RERUN_TAGS:
        return "surefire"
    if test_name.endswith("()"):
        return "gradle"
    if classname_looks_java(classname):
        return "surefire"
    return "junit"


def _identity(
    variant: str, classname: str, name: str, file: str
) -> tuple[str, str, str, str, str, str]:
    """Suite, display name, parameters, file, key, framework."""
    if variant == "pytest":
        suite, test_name, parameters, file_norm, key = pytest_junit_identity(classname, name, file)
        return suite, test_name, parameters, file_norm, key, "pytest"
    if variant == "jest":
        suite, test_name, parameters, file_norm, key = jest_identity(classname, name, file)
        return suite, test_name, parameters, file_norm, key, "jest"
    if variant == "ctest":
        suite, test_name, key = ctest_identity(classname, name)
        return suite, test_name, "", "", key, "ctest"
    if variant in {"surefire", "gradle"}:
        suite, test_name, parameters, key = java_identity(classname, name)
        return suite, test_name, parameters, "", key, "java"
    suite, test_name, parameters, file_norm, key = junit_identity(classname, name, file)
    return suite, test_name, parameters, file_norm, key, "junit"


def _status(case: _Case, status_attr: str) -> tuple[str, bool]:
    """The normalised status, and whether Surefire recorded an intra-attempt flake.

    ``rerunFailure`` without a final ``<failure>`` is still a failure: the
    rerun did not pass. ``flakyFailure`` without a final failure is the
    opposite, a pass that took more than one try.
    """
    rerun_error = any(piece.tag == "rerunError" for piece in case.reruns)
    rerun_failure = any(piece.tag == "rerunFailure" for piece in case.reruns)
    if case.failures or rerun_failure:
        return "failed", False
    if case.errors or rerun_error:
        return "error", False
    if case.flaky:
        return "passed", True
    if status_attr in _FAIL_STATUS:
        return "failed", False
    if status_attr == "error":
        return "error", False
    if case.skipped is not None:
        return _skipped_status(case.skipped.type_name), False
    if status_attr in _SKIP_STATUS:
        return "skipped", False
    return "passed", False


def _skipped_status(type_name: str) -> str:
    lowered = type_name.lower()
    if "xpass" in lowered:
        return "xpassed"
    if "xfail" in lowered:
        return "xfailed"
    return "skipped"


def _message(case: _Case, status: str, limit: int) -> tuple[str, str, bool]:
    pieces = _message_pieces(case)
    if pieces:
        parts: list[str] = []
        type_name = ""
        truncated = False
        for piece in pieces:
            if piece.type_name and not type_name:
                type_name = piece.type_name
            body = piece.body.value()
            if piece.body.truncated:
                truncated = True
            text = _prefer(piece.message, body)
            if text:
                parts.append(text)
        message, cut = join_parts(parts, type_name, limit)
        return message, type_name, truncated or cut
    if case.skipped is not None:
        text = _prefer(case.skipped.message, case.skipped.body.value())
        message, cut = join_parts([text] if text else [], "", limit)
        return message, case.skipped.type_name, cut or case.skipped.body.truncated
    if status in {"failed", "error"}:
        stderr = case.stderr.value() if case.stderr is not None else ""
        stdout = case.stdout.value() if case.stdout is not None else ""
        text = stderr.strip() or stdout.strip()
        if not text and status == "failed":
            text = "status=fail"
        message, cut = join_parts([text] if text else [], "", limit)
        return message, "", cut
    return "", "", False


def _message_pieces(case: _Case) -> list[_Piece]:
    """Reruns first, then the final failure, else the flaky attempts."""
    if case.failures or case.errors or case.reruns:
        final = case.failures or case.errors
        return [*case.reruns, *final]
    return list(case.flaky)


def _prefer(attr: str, body: str) -> str:
    left = attr.strip()
    right = body.strip()
    if not left:
        return right
    if not right or right.startswith(left) or left.startswith(right):
        return right if len(right) >= len(left) else left
    return left + "\n" + right


def _split_labels(value: str, limit: int) -> list[str]:
    found: list[str] = []
    for raw in value.replace(";", ",").split(","):
        item = raw.strip()
        if item and item not in found:
            found.append(item)
        if len(found) >= limit:
            break
    return found


def _bound_attrs(
    attrib: dict[str, str], max_chars: int, max_count: int
) -> tuple[dict[str, str], bool]:
    """Copy attributes, truncating oversized values.

    The bool is true when a name, a value, or the attribute count was cut.
    A hostile attribute is still bounded by the document cap; this only
    stops it being stored whole.
    """
    items = list(attrib.items())
    truncated = len(items) > max_count
    out: dict[str, str] = {}
    for key, value in items[:max_count]:
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        name = local_name(key)
        if len(value) > max_chars:
            value = value[:max_chars]
            truncated = True
        if len(name) > max_chars:
            name = name[:max_chars]
            truncated = True
        out[name] = value
    return out, truncated
