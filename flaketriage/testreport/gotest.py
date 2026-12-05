"""``go test -json`` streams.

Each line is one event. Events from parallel tests are interleaved, so
output is accumulated per ``(package, test)`` until that test's
``pass``, ``fail``, or ``skip``. A later ``run`` of the same name is
another execution (``go test -count``, or a rerun wrapper) and gets the
next ordinal.

Package-level events are not copies of test failures. A package
``fail`` that follows a failed test is Go echoing that test, and
storing it again would make one flake look like two. A package that
failed with no test event (compile error, ``TestMain``) is stored as
``__package__``. Every package ``pass`` is stored the same way, because
that pass is what a later attempt needs in order to show that the
compile error went away.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import BinaryIO

from .errors import ReportLimitError
from .limits import Limits
from .model import TestResult, go_identity, make_result, parse_seconds
from .streamio import iter_capped_lines

_PACKAGE = "__package__"
_RESULT_ACTIONS = frozenset({"pass", "fail", "skip"})


class _Output:
    """Keep the start and the end of a test's output. The middle is the log."""

    def __init__(self, head: int, tail: int) -> None:
        self.head_limit = head
        self.tail_limit = tail
        self.head = ""
        self.tail = ""
        self.total = 0
        self.truncated = False

    def add(self, text: str) -> None:
        if not text:
            return
        self.total += len(text)
        if not self.truncated:
            room = self.head_limit - len(self.head)
            if len(text) <= room:
                self.head += text
                return
            if room > 0:
                self.head += text[:room]
                text = text[room:]
            self.truncated = True
        if text and self.tail_limit:
            self.tail = (self.tail + text)[-self.tail_limit :]

    def value(self) -> str:
        if not self.truncated or not self.tail:
            return self.head
        return self.head + "\n…\n" + self.tail


@dataclass
class _Open:
    output: _Output
    ordinal: int
    saw_result: bool = False


@dataclass
class _Package:
    output: _Output
    had_test: bool = False
    test_failed: bool = False
    build_failed: bool = False
    # Last package-level action that settled a result, if any.
    action: str = ""
    elapsed: float | None = None


@dataclass
class GoDocument:
    """Tests in the order they finished, plus lines that were not events."""

    results: tuple[TestResult, ...]
    warnings: tuple[str, ...]
    truncated: bool
    format: str = "gotest"


def parse_gotest(stream: BinaryIO, limits: Limits | None = None) -> GoDocument:
    """Parse a ``go test -json`` byte stream."""
    caps = limits or Limits()
    warnings: list[str] = []
    truncated = False
    results: list[TestResult] = []
    ordinals: dict[tuple[str, str], int] = {}
    opens: dict[tuple[str, str], _Open] = {}
    packages: dict[str, _Package] = {}
    malformed = 0
    benchmarks = 0
    stopped = False
    try:
        lines = iter_capped_lines(stream, max_line=caps.max_line_bytes, max_bytes=caps.max_bytes)
        for raw, cut in lines:
            if cut:
                truncated = True
                warnings.append("skipped a go test line that exceeded the line cap")
                continue
            line = raw.strip()
            if not line:
                continue
            if not line.startswith(b"{"):
                malformed += 1
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                continue
            if not isinstance(event, dict):
                malformed += 1
                continue
            action = event.get("Action")
            if not isinstance(action, str):
                continue
            if action == "bench":
                benchmarks += 1
                continue
            raw_package = event.get("Package")
            raw_test = event.get("Test")
            package = raw_package if isinstance(raw_package, str) else ""
            test = raw_test if isinstance(raw_test, str) else ""
            if test:
                _on_test(
                    action,
                    package,
                    test,
                    event,
                    opens=opens,
                    ordinals=ordinals,
                    results=results,
                    packages=packages,
                    caps=caps,
                )
            else:
                _on_package(action, package, event, packages, caps)
            if len(results) >= caps.max_cases:
                truncated = True
                warnings.append(f"stopped after {caps.max_cases} tests")
                stopped = True
                break
    except ReportLimitError as exc:
        truncated = True
        warnings.append(str(exc))
    if not stopped:
        for key, open_test in opens.items():
            if not open_test.saw_result:
                warnings.append(f"{key[0]}::{key[1]} had no pass, fail, or skip event")
        for package, state in packages.items():
            emitted = _emit_package(package, state, results, caps)
            if emitted and len(results) >= caps.max_cases:
                truncated = True
                break
    if malformed:
        warnings.append(f"skipped {malformed} malformed lines")
    if benchmarks:
        warnings.append(f"skipped {benchmarks} benchmark events")
    return GoDocument(results=tuple(results), warnings=tuple(warnings), truncated=truncated)


def _on_test(
    action: str,
    package: str,
    test: str,
    event: dict[str, object],
    *,
    opens: dict[tuple[str, str], _Open],
    ordinals: dict[tuple[str, str], int],
    results: list[TestResult],
    packages: dict[str, _Package],
    caps: Limits,
) -> None:
    key = (package, test)
    state = _package(packages, package, caps)
    if action == "output":
        current = _ensure(opens, ordinals, key, caps, force_new=False)
        current.output.add(_output_text(event))
        state.had_test = True
        return
    if action == "run":
        # A run after a finished result is the next execution. A second
        # run before any result is the same execution (output may already
        # have arrived) and must not invent a failure.
        existing = opens.get(key)
        if existing is None or existing.saw_result:
            _ensure(opens, ordinals, key, caps, force_new=True)
        state.had_test = True
        return
    if action in _RESULT_ACTIONS:
        current = _ensure(opens, ordinals, key, caps, force_new=False)
        status = "passed" if action == "pass" else "skipped" if action == "skip" else "failed"
        if status == "failed":
            state.test_failed = True
        state.had_test = True
        _emit_test(
            package,
            test,
            status,
            parse_seconds(event.get("Elapsed")),
            current,
            results,
            caps,
        )
        current.saw_result = True


def _on_package(
    action: str,
    package: str,
    event: dict[str, object],
    packages: dict[str, _Package],
    caps: Limits,
) -> None:
    state = _package(packages, package, caps)
    if action in {"output", "build-output"}:
        state.output.add(_output_text(event))
    if action == "build-fail":
        state.build_failed = True
        state.action = "build-fail"
        state.elapsed = parse_seconds(event.get("Elapsed"))
        failed = event.get("FailedBuild")
        if isinstance(failed, str) and failed.strip():
            state.output.add(failed.strip() + "\n")
        return
    if action in _RESULT_ACTIONS:
        state.action = action
        state.elapsed = parse_seconds(event.get("Elapsed"))


def _emit_test(
    package: str,
    test: str,
    status: str,
    elapsed: float | None,
    current: _Open,
    results: list[TestResult],
    caps: Limits,
) -> None:
    suite, name, ident = go_identity(package, test)
    message = "" if status == "passed" else _go_message(current.output.value(), status)
    results.append(
        make_result(
            framework="go",
            suite=suite,
            name=name,
            parameters="",
            file="",
            line=None,
            key=ident,
            status=status,
            variant="gotest",
            format="gotest",
            duration_s=elapsed,
            message=message,
            message_type="",
            ordinal=current.ordinal,
            position=len(results),
            intra_flake=False,
            truncated=current.output.truncated,
            limits=caps,
        )
    )


def _emit_package(package: str, state: _Package, results: list[TestResult], caps: Limits) -> bool:
    if not state.action and not state.build_failed:
        return False
    # The package failed because a test failed. The test row is the flake.
    if state.action == "fail" and state.test_failed and not state.build_failed:
        return False
    if state.build_failed or state.action == "build-fail":
        status = "error"
    elif state.action == "pass":
        status = "passed"
    elif state.action == "skip":
        status = "skipped"
    elif state.action == "fail":
        status = "error"
    else:
        return False
    message = ""
    if status != "passed":
        message = state.output.value().strip() or "package failed"
    suite, name, ident = go_identity(package, _PACKAGE)
    results.append(
        make_result(
            framework="go",
            suite=suite,
            name=name,
            parameters="",
            file="",
            line=None,
            key=ident,
            status=status,
            variant="gotest",
            format="gotest",
            duration_s=state.elapsed,
            message=message,
            message_type="build" if state.build_failed else "",
            ordinal=0,
            position=len(results),
            intra_flake=False,
            truncated=state.output.truncated,
            limits=caps,
        )
    )
    return True


def _package(packages: dict[str, _Package], package: str, caps: Limits) -> _Package:
    state = packages.get(package)
    if state is None:
        state = _Package(output=_Output(caps.max_output_head, caps.max_output_tail))
        packages[package] = state
    return state


def _ensure(
    opens: dict[tuple[str, str], _Open],
    ordinals: dict[tuple[str, str], int],
    key: tuple[str, str],
    caps: Limits,
    *,
    force_new: bool,
) -> _Open:
    current = opens.get(key)
    if current is not None and not current.saw_result and not force_new:
        return current
    if current is not None and not current.saw_result and force_new:
        return current
    ordinal = ordinals.get(key, 0)
    ordinals[key] = ordinal + 1
    current = _Open(output=_Output(caps.max_output_head, caps.max_output_tail), ordinal=ordinal)
    opens[key] = current
    return current


def _output_text(event: dict[str, object]) -> str:
    output = event.get("Output")
    return output if isinstance(output, str) else ""


def _go_message(output: str, status: str) -> str:
    """Failure text, from the last ``--- FAIL`` / ``--- SKIP`` / panic line."""
    if status == "passed" or not output.strip():
        return ""
    lines = output.splitlines()
    start = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("--- FAIL", "--- SKIP", "panic")):
            start = index
    return "\n".join(lines[start:]).strip()
