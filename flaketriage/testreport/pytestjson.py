"""Pytest's two JSON reports.

``pytest-json-report`` (``--json-report``) writes one object with a
``tests`` array. Each element already has the outcome pytest settled on:
``passed``, ``failed``, ``skipped``, ``xfailed``, ``xpassed``, and
sometimes ``error`` or ``rerun``. The array is walked without loading
the rest of the document, because ``environment`` in front of it can be
larger than the tests.

``pytest --report-log`` writes one JSON object per line. A test is three
lines (``setup``, ``call``, ``teardown``), and a rerun plugin writes
that trio again. Lines for one node id are folded into one result per
execution. A failed collector is stored as ``__collect__``: a collection
error that disappears on the next attempt is a flake, and it has no test
row otherwise.

``rerun`` (pytest-rerunfailures) is a failed try that will be repeated.
It is stored as ``failed``. The next execution of the same node id is
the following ordinal; fail-then-pass is decided later, with the other
formats.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, BinaryIO

from .errors import ReportError, ReportLimitError
from .jsonstream import OVERFLOW, iter_object_fields
from .limits import Limits
from .model import (
    TestResult,
    make_result,
    parse_line_number,
    parse_seconds,
    pytest_node_identity,
)
from .streamio import iter_capped_lines

_OUTCOMES = {
    "passed": "passed",
    "failed": "failed",
    "error": "error",
    "skipped": "skipped",
    "xfailed": "xfailed",
    "xpassed": "xpassed",
    "rerun": "failed",
}
_KNOWN_LOG_TYPES = frozenset(
    {"SessionStart", "SessionFinish", "CollectReport", "TestReport", "WarningMessage"}
)


@dataclass
class PytestDocument:
    """Results from one pytest JSON file."""

    results: tuple[TestResult, ...]
    warnings: tuple[str, ...]
    truncated: bool
    format: str


@dataclass
class _Phase:
    outcome: str
    duration: float | None
    message: str
    wasxfail: str


@dataclass
class _Execution:
    nodeid: str
    line: int | None
    phases: dict[str, _Phase] = field(default_factory=dict)
    ordinal: int = 0


def parse_pytest_json(stream: BinaryIO, limits: Limits | None = None) -> PytestDocument:
    """Parse a pytest-json-report document."""
    caps = limits or Limits()
    warnings: list[str] = []
    results: list[TestResult] = []
    truncated = False
    summary: dict[str, Any] | None = None
    ordinals: dict[str, int] = {}
    try:
        fields = iter_object_fields(
            stream,
            keep=frozenset({"summary", "created", "duration", "exitcode", "root"}),
            arrays=frozenset({"tests", "collectors"}),
            max_bytes=caps.max_bytes,
            max_element=caps.max_element_bytes,
            max_depth=caps.max_json_depth,
        )
        for key, value in fields:
            if value is OVERFLOW:
                truncated = True
                warnings.append(f"skipped a {key} value that exceeded the element cap")
                continue
            if key == "summary" and isinstance(value, dict):
                summary = value
                continue
            if key == "collectors" and isinstance(value, dict):
                _collector(value, results, warnings, caps, variant="pytest-json", fmt="pytest-json")
                continue
            if key != "tests" or not isinstance(value, dict):
                continue
            if len(results) >= caps.max_cases:
                truncated = True
                warnings.append(f"stopped after {caps.max_cases} tests")
                break
            _json_test(value, results, ordinals, warnings, caps)
    except ReportLimitError as exc:
        truncated = True
        warnings.append(str(exc))
    if summary is not None:
        _check_summary(summary, results, warnings)
    return PytestDocument(
        results=tuple(results), warnings=tuple(warnings), truncated=truncated, format="pytest-json"
    )


def parse_pytest_log(stream: BinaryIO, limits: Limits | None = None) -> PytestDocument:
    """Parse a ``pytest --report-log`` JSON lines stream."""
    caps = limits or Limits()
    warnings: list[str] = []
    results: list[TestResult] = []
    truncated = False
    malformed = 0
    unknown = 0
    ordinals: dict[str, int] = {}
    open_tests: dict[str, _Execution] = {}
    try:
        for raw, cut in iter_capped_lines(
            stream, max_line=caps.max_line_bytes, max_bytes=caps.max_bytes
        ):
            if cut:
                truncated = True
                warnings.append("skipped a pytest report-log line that exceeded the line cap")
                continue
            line = raw.strip()
            if not line:
                continue
            if not line.startswith(b"{"):
                malformed += 1
                continue
            try:
                event = json_loads(line)
            except ReportError:
                malformed += 1
                continue
            if not isinstance(event, dict):
                malformed += 1
                continue
            kind = event.get("$report_type")
            if not isinstance(kind, str):
                malformed += 1
                continue
            if kind not in _KNOWN_LOG_TYPES:
                unknown += 1
                continue
            if kind == "CollectReport":
                if event.get("outcome") == "failed":
                    _collector(
                        event, results, warnings, caps, variant="pytest-log", fmt="pytest-log"
                    )
                continue
            if kind != "TestReport":
                continue
            if len(results) >= caps.max_cases:
                truncated = True
                warnings.append(f"stopped after {caps.max_cases} tests")
                break
            _log_phase(event, open_tests, ordinals, results, caps)
    except ReportLimitError as exc:
        truncated = True
        warnings.append(str(exc))
    for execution in open_tests.values():
        if execution.phases:
            _emit_execution(execution, results, caps)
    if malformed:
        warnings.append(f"skipped {malformed} malformed lines")
    if unknown:
        warnings.append(f"skipped {unknown} unrecognised report-log records")
    return PytestDocument(
        results=tuple(results), warnings=tuple(warnings), truncated=truncated, format="pytest-log"
    )


def json_loads(raw: bytes) -> Any:
    """``json.loads`` with the module's error type."""
    import json

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReportError(f"invalid JSON: {exc}") from exc


def _json_test(
    test: dict[str, Any],
    results: list[TestResult],
    ordinals: dict[str, int],
    warnings: list[str],
    caps: Limits,
) -> None:
    nodeid = test.get("nodeid")
    if not isinstance(nodeid, str) or not nodeid.strip():
        warnings.append("skipped a pytest JSON test with no nodeid")
        return
    outcome = test.get("outcome")
    status = _outcome_status(outcome, test)
    if status is None:
        warnings.append(f"skipped {nodeid}: unrecognised outcome {outcome!r}")
        return
    phase_name = _failing_phase(test, status)
    phase = test.get(phase_name) if isinstance(phase_name, str) else None
    message = ""
    if status != "passed" and status != "xpassed":
        message = _phase_message(phase if isinstance(phase, dict) else test)
    duration = parse_seconds(test.get("duration"))
    if duration is None:
        duration = _sum_durations(test)
    line = parse_line_number(test.get("lineno"))
    if line is None and isinstance(phase, dict):
        line = parse_line_number(
            (phase.get("crash") or {}).get("lineno")
            if isinstance(phase.get("crash"), dict)
            else None
        )
    ordinal = ordinals.get(nodeid, 0)
    ordinals[nodeid] = ordinal + 1
    suite, name, parameters, file, key = pytest_node_identity(nodeid)
    results.append(
        make_result(
            framework="pytest",
            suite=suite,
            name=name,
            parameters=parameters,
            file=file,
            line=line,
            key=key,
            status=status,
            variant="pytest-json",
            format="pytest-json",
            duration_s=duration,
            message=message,
            message_type="",
            ordinal=ordinal,
            position=len(results),
            intra_flake=False,
            truncated=False,
            limits=caps,
        )
    )


def _collector(
    collector: dict[str, Any],
    results: list[TestResult],
    warnings: list[str],
    caps: Limits,
    *,
    variant: str,
    fmt: str,
) -> None:
    outcome = collector.get("outcome")
    if outcome != "failed":
        return
    nodeid = collector.get("nodeid")
    if not isinstance(nodeid, str) or not nodeid:
        warnings.append("skipped a failed collector with no nodeid")
        return
    message = _longrepr(collector.get("longrepr"))
    # The collector node id is the module. The synthetic name keeps it
    # distinct from a test that happens to be called the same thing.
    suite, _name, _parameters, file, _key = pytest_node_identity(nodeid)
    key = f"pytest:{nodeid}::__collect__"
    results.append(
        make_result(
            framework="pytest",
            suite=suite or nodeid,
            name="__collect__",
            parameters="",
            file=file,
            line=None,
            key=key,
            status="error",
            variant=variant,
            format=fmt,
            duration_s=None,
            message=message,
            message_type="collection",
            ordinal=0,
            position=len(results),
            intra_flake=False,
            truncated=False,
            limits=caps,
        )
    )


def _log_phase(
    event: dict[str, Any],
    open_tests: dict[str, _Execution],
    ordinals: dict[str, int],
    results: list[TestResult],
    caps: Limits,
) -> None:
    nodeid = event.get("nodeid")
    if not isinstance(nodeid, str) or not nodeid:
        return
    when = event.get("when")
    if not isinstance(when, str) or when not in {"setup", "call", "teardown"}:
        return
    current = open_tests.get(nodeid)
    # A new setup after the call or teardown of the previous try is a rerun.
    if (
        current is not None
        and when == "setup"
        and ("call" in current.phases or "teardown" in current.phases)
    ):
        _emit_execution(current, results, caps)
        current = None
    if current is None:
        ordinal = ordinals.get(nodeid, 0)
        ordinals[nodeid] = ordinal + 1
        location = event.get("location")
        line = None
        if isinstance(location, list) and len(location) >= 2:
            line = parse_line_number(location[1])
        current = _Execution(nodeid=nodeid, line=line, ordinal=ordinal)
        open_tests[nodeid] = current
    outcome = event.get("outcome")
    status = outcome if isinstance(outcome, str) else ""
    wasxfail = event.get("wasxfail")
    current.phases[when] = _Phase(
        outcome=status,
        duration=parse_seconds(event.get("duration")),
        message=_log_message(event),
        wasxfail=wasxfail if isinstance(wasxfail, str) else "",
    )
    if when == "teardown":
        _emit_execution(current, results, caps)
        open_tests.pop(nodeid, None)


def _emit_execution(execution: _Execution, results: list[TestResult], caps: Limits) -> None:
    status, phase_name = _execution_status(execution)
    phase = execution.phases.get(phase_name)
    message = ""
    if status in {"failed", "error", "skipped"} and phase is not None:
        message = phase.message
    duration = 0.0
    saw = False
    for item in execution.phases.values():
        if item.duration is not None:
            duration += item.duration
            saw = True
    suite, name, parameters, file, key = pytest_node_identity(execution.nodeid)
    results.append(
        make_result(
            framework="pytest",
            suite=suite,
            name=name,
            parameters=parameters,
            file=file,
            line=execution.line,
            key=key,
            status=status,
            variant="pytest-log",
            format="pytest-log",
            duration_s=round(duration, 6) if saw else None,
            message=message,
            message_type="",
            ordinal=execution.ordinal,
            position=len(results),
            intra_flake=False,
            truncated=False,
            limits=caps,
        )
    )


def _execution_status(execution: _Execution) -> tuple[str, str]:
    """Pytest's overall outcome, and which phase explains it."""
    setup = execution.phases.get("setup")
    call = execution.phases.get("call")
    teardown = execution.phases.get("teardown")
    if call is not None and call.outcome == "failed":
        return "failed", "call"
    if setup is not None and setup.outcome == "failed":
        return "error", "setup"
    if teardown is not None and teardown.outcome == "failed":
        return "error", "teardown"
    if call is not None and call.outcome == "skipped":
        if call.wasxfail or (setup is not None and setup.wasxfail):
            return "xfailed", "call"
        return "skipped", "call"
    if setup is not None and setup.outcome == "skipped":
        if setup.wasxfail:
            return "xfailed", "setup"
        return "skipped", "setup"
    xpass = False
    for phase in (call, teardown, setup):
        if phase is not None and phase.wasxfail and phase.outcome == "passed":
            xpass = True
    if xpass:
        return "xpassed", "call" if call is not None else "setup"
    return "passed", "call" if call is not None else "setup"


def _outcome_status(outcome: object, test: dict[str, Any]) -> str | None:
    if not isinstance(outcome, str):
        return None
    mapped = _OUTCOMES.get(outcome.lower())
    if mapped is None:
        return None
    if mapped == "skipped" and (_has_keyword(test, "xfail") or _wasxfail(test)):
        return "xfailed"
    if mapped == "passed" and _wasxfail(test):
        return "xpassed"
    return mapped


def _wasxfail(test: dict[str, Any]) -> bool:
    for key in ("setup", "call", "teardown"):
        phase = test.get(key)
        if isinstance(phase, dict) and phase.get("wasxfail"):
            return True
    return bool(test.get("wasxfail"))


def _has_keyword(test: dict[str, Any], name: str) -> bool:
    keywords = test.get("keywords")
    if isinstance(keywords, dict):
        return name in keywords
    if isinstance(keywords, list):
        return name in keywords
    return False


def _failing_phase(test: dict[str, Any], status: str) -> str | None:
    if status == "error":
        for name in ("setup", "teardown", "call"):
            phase = test.get(name)
            if isinstance(phase, dict) and phase.get("outcome") in {"failed", "error"}:
                return name
        return "setup"
    if status == "failed":
        return "call"
    if status in {"skipped", "xfailed"}:
        return "setup" if isinstance(test.get("setup"), dict) else "call"
    return None


def _sum_durations(test: dict[str, Any]) -> float | None:
    total = 0.0
    saw = False
    for name in ("setup", "call", "teardown"):
        phase = test.get(name)
        if isinstance(phase, dict):
            duration = parse_seconds(phase.get("duration"))
            if duration is not None:
                total += duration
                saw = True
    if not saw:
        return None
    return round(total, 6)


def _phase_message(phase: dict[str, Any]) -> str:
    crash = phase.get("crash")
    short = ""
    if isinstance(crash, dict):
        message = crash.get("message")
        if isinstance(message, str):
            short = message.strip()
    longrepr = _longrepr(phase.get("longrepr"))
    if not longrepr:
        longrepr = _longrepr(phase.get("longreprtext"))
    if short and longrepr:
        if longrepr.startswith(short) or short.startswith(longrepr):
            return longrepr if len(longrepr) >= len(short) else short
        return short + "\n" + longrepr
    return short or longrepr


def _log_message(event: dict[str, Any]) -> str:
    text = _longrepr(event.get("longrepr"))
    if text:
        return text
    sections = event.get("sections")
    if not isinstance(sections, list):
        return ""
    chunks: list[str] = []
    for section in sections:
        if isinstance(section, list) and len(section) == 2 and isinstance(section[1], str):
            chunks.append(section[1])
        elif isinstance(section, dict) and isinstance(section.get("content"), str):
            chunks.append(section["content"])
    return "\n".join(chunks).strip()


def _longrepr(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        crash = value.get("reprcrash")
        crash_message = crash.get("message") if isinstance(crash, dict) else None
        if isinstance(crash_message, str):
            return crash_message.strip()
        message = value.get("message")
        if isinstance(message, str):
            return message.strip()
        chain = value.get("chain")
        if isinstance(chain, list):
            parts = [_longrepr(item) for item in chain]
            return "\n".join(part for part in parts if part)
        return ""
    if isinstance(value, list):
        parts = [_longrepr(item) for item in value]
        return "\n".join(part for part in parts if part)
    return ""


def _check_summary(summary: dict[str, Any], results: list[TestResult], warnings: list[str]) -> None:
    total = summary.get("total")
    if isinstance(total, bool) or not isinstance(total, int):
        return
    # Collectors are not part of pytest-json-report's test total.
    counted = sum(1 for result in results if result.name != "__collect__")
    if counted != total:
        warnings.append(f"parsed {counted} tests but the summary says {total}")
