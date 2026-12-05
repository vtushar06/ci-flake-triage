"""Normalised test results.

Reporters disagree about class names, parameter lists, and file paths.
What flake detection needs is one key that is the same on every attempt
of the same test, and a status that means the same thing for all of
them. The key is derived from the reporter's own coordinates. It is not
a fuzzy match between JUnit and ``go test``.

Pytest is the exception that is worth the special case: a JUnit file
written by pytest and a pytest JSON report of the same run name tests
differently, and both are common in one repository. Those two are
folded onto ``pytest:<nodeid>`` when the file and the classname agree.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .limits import Limits
from .messages import bound_text, fingerprint

FORMATS: tuple[str, ...] = ("junit", "gotest", "pytest-json", "pytest-log")
ATTEMPT_BASES: tuple[str, ...] = ("field", "window", "name", "solo", "local", "unknown")

FAIL_STATUSES = frozenset({"failed", "error"})
PASS_STATUSES = frozenset({"passed", "xpassed"})

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_JAVA_CLASS = re.compile(r"^[A-Za-z_][\w$]*(?:\.[A-Za-z_][\w$]*)+\Z")

_OBSERVATION_KEYS = (
    "v",
    "repo",
    "run_id",
    "attempt",
    "attempt_basis",
    "head_sha",
    "date",
    "job",
    "job_id",
    "artifact_id",
    "artifact_name",
    "member",
    "scope",
    "format",
    "variant",
    "framework",
    "suite",
    "name",
    "parameters",
    "file",
    "line",
    "test_key",
    "status",
    "duration_s",
    "message",
    "message_type",
    "fingerprint",
    "ordinal",
    "position",
    "intra_flake",
    "truncated",
    "labels",
)


def parse_day(value: str) -> date | None:
    """``YYYY-MM-DD`` as a real calendar day, or None."""
    if not _DAY.fullmatch(value):
        return None
    year_s, month_s, day_s = value.split("-")
    try:
        return date(int(year_s), int(month_s), int(day_s))
    except ValueError:
        return None


def parse_seconds(value: object) -> float | None:
    """A non-negative finite duration in seconds, rounded to microseconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return round(number, 6)


def parse_line_number(value: object) -> int | None:
    """A source line, when the reporter actually had one."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    if number < 0 or number > 10_000_000:
        return None
    return number


def split_display_name(name: str) -> tuple[str, str]:
    """Split a trailing ``[params]`` and a Gradle ``()`` suffix.

    ``test_a[b[1]]`` keeps ``b[1]`` as the parameter text. ``foo()`` is
    the Gradle method form and has no parameters. ``foo(String)`` is a
    parameterised Java name and stays intact, so two signatures do not
    collapse into one test.
    """
    text = name.strip()
    parameters = ""
    if text.endswith("]"):
        base, inner = _split_brackets(text)
        if inner or base != text:
            text = base
            parameters = inner
    if text.endswith("()") and text.count("(") == 1:
        text = text[:-2]
    return text, parameters


def _split_brackets(name: str) -> tuple[str, str]:
    depth = 0
    for index in range(len(name) - 1, -1, -1):
        char = name[index]
        if char == "]":
            depth += 1
        elif char == "[":
            depth -= 1
            if depth == 0:
                if index == 0:
                    return name, ""
                return name[:index], name[index + 1 : -1]
    return name, ""


def classname_looks_java(classname: str) -> bool:
    """A dotted Java class name, not a path and not a Jest title."""
    if not classname or " " in classname or "/" in classname or "\\" in classname:
        return False
    return _JAVA_CLASS.fullmatch(classname) is not None


def normalise_file(file: str) -> str:
    """Forward slashes, no ``./`` prefix. Absolute paths stay absolute."""
    text = file.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _bound_field(value: str, limit: int) -> tuple[str, bool]:
    return bound_text(value, limit)


@dataclass(frozen=True, slots=True)
class TestResult:
    """One execution of one test, as one reporter described it."""

    framework: str
    suite: str
    name: str
    parameters: str
    file: str
    line: int | None
    key: str
    status: str
    variant: str
    format: str
    duration_s: float | None
    message: str
    message_type: str
    fingerprint: str
    ordinal: int
    position: int
    intra_flake: bool
    truncated: bool
    labels: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        """The parse command's shape. No CI coordinates: those are added at ingest."""
        return {
            "framework": self.framework,
            "variant": self.variant,
            "format": self.format,
            "key": self.key,
            "suite": self.suite,
            "name": self.name,
            "parameters": self.parameters,
            "file": self.file,
            "line": self.line,
            "status": self.status,
            "duration_s": self.duration_s,
            "message": self.message,
            "message_type": self.message_type,
            "fingerprint": self.fingerprint,
            "ordinal": self.ordinal,
            "position": self.position,
            "intra_flake": self.intra_flake,
            "truncated": self.truncated,
            "labels": list(self.labels),
        }


def make_result(
    *,
    framework: str,
    suite: str,
    name: str,
    parameters: str,
    file: str,
    line: int | None,
    key: str,
    status: str,
    variant: str,
    format: str,
    duration_s: float | None,
    message: str,
    message_type: str,
    ordinal: int,
    position: int,
    intra_flake: bool,
    truncated: bool,
    labels: tuple[str, ...] = (),
    limits: Limits | None = None,
) -> TestResult:
    """Bound the free-text fields and compute the fingerprint from what is kept."""
    caps = limits or Limits()
    suite_b, cut_s = _bound_field(suite, caps.max_field_chars)
    name_b, cut_n = _bound_field(name, caps.max_field_chars)
    params_b, cut_p = _bound_field(parameters, caps.max_field_chars)
    file_b, cut_f = _bound_field(file, caps.max_field_chars)
    key_b, cut_k = _bound_field(key, caps.max_field_chars)
    message_b, cut_m = bound_text(message, caps.max_message_chars)
    type_b, cut_t = _bound_field(message_type, caps.max_field_chars)
    kept_labels: list[str] = []
    cut_l = False
    for label in labels:
        if len(kept_labels) >= caps.max_labels:
            cut_l = True
            break
        text, cut = _bound_field(label, 100)
        cut_l = cut_l or cut
        if text and text not in kept_labels:
            kept_labels.append(text)
    return TestResult(
        framework=framework,
        suite=suite_b,
        name=name_b,
        parameters=params_b,
        file=file_b,
        line=line,
        key=key_b,
        status=status,
        variant=variant,
        format=format,
        duration_s=duration_s,
        message=message_b,
        message_type=type_b,
        fingerprint=fingerprint(message_b),
        ordinal=ordinal,
        position=position,
        intra_flake=intra_flake,
        truncated=truncated or cut_s or cut_n or cut_p or cut_f or cut_k or cut_m or cut_t or cut_l,
        labels=tuple(kept_labels),
    )


def java_identity(classname: str, name: str) -> tuple[str, str, str, str]:
    """Return suite, name, parameters, key for a JVM test.

    Gradle's ``method()`` and Surefire's ``method`` share a key. A
    non-empty parameter list stays in the key so overloads do not merge.
    """
    class_name = classname.strip()
    base, parameters = split_display_name(name)
    if not base:
        base = name.strip() or "(unnamed)"
    if class_name:
        key = f"java:{class_name}#{base}"
    else:
        key = f"java:{base}"
    if parameters:
        key += f"[{parameters}]"
    return class_name, base, parameters, key


def jest_identity(classname: str, name: str, file: str) -> tuple[str, str, str, str, str]:
    """Return suite, name, parameters, file, key.

    Jest-junit puts the describe-block path in ``classname`` and, when
    configured, the source file in ``file``. Both are kept: two files
    can share a describe title.
    """
    title = classname.strip()
    test_name = name.strip() or "(unnamed)"
    file_norm = normalise_file(file)
    title_as_file = title.replace("\\", "/")
    if file_norm and title and title_as_file != file_norm:
        key = f"jest:{file_norm}::{title}::{test_name}"
        suite = title
    elif file_norm:
        key = f"jest:{file_norm}::{test_name}"
        suite = title or file_norm
    elif title:
        key = f"jest:{title}::{test_name}"
        suite = title
    else:
        key = f"jest::{test_name}"
        suite = ""
    return suite, test_name, "", file_norm, key


def ctest_identity(classname: str, name: str) -> tuple[str, str, str]:
    """Return suite, name, key. CTest's classname is the project, often."""
    project = classname.strip()
    test_name = name.strip() or "(unnamed)"
    if project:
        key = f"ctest:{project}::{test_name}"
    else:
        key = f"ctest::{test_name}"
    return project, test_name, key


def junit_identity(classname: str, name: str, file: str) -> tuple[str, str, str, str, str]:
    """A JUnit case that did not match a known producer."""
    class_name = classname.strip()
    test_name = name.strip()
    file_norm = normalise_file(file)
    if class_name and test_name:
        key = f"junit:{class_name}::{test_name}"
    elif test_name:
        key = f"junit::{test_name}"
    else:
        key = f"junit:{class_name or file_norm or 'unnamed'}"
        test_name = test_name or "(unnamed)"
    return class_name or file_norm, test_name, "", file_norm, key


def go_identity(package: str, test: str) -> tuple[str, str, str]:
    """Return suite, name, key. Subtest names stay as Go printed them."""
    pkg = package.strip()
    test_name = test.strip()
    if test_name:
        key = f"go:{pkg}::{test_name}"
    else:
        key = f"go:{pkg}"
        test_name = pkg or "(package)"
    return pkg, test_name, key


def pytest_node_identity(nodeid: str) -> tuple[str, str, str, str, str]:
    """Return suite, name, parameters, file, key for a pytest node id."""
    node = nodeid.strip().replace("\\", "/")
    file, separator, rest = node.partition("::")
    if not separator:
        name, parameters = split_display_name(node)
        return "", name, parameters, "", "pytest:" + node
    parts = rest.split("::")
    raw_name = parts[-1]
    name, parameters = split_display_name(raw_name)
    classes = parts[:-1]
    suite = file if not classes else file + "::" + "::".join(classes)
    return suite, name, parameters, file, "pytest:" + node


def pytest_junit_identity(classname: str, name: str, file: str) -> tuple[str, str, str, str, str]:
    """Build the same key ``pytest_node_identity`` would, when the XML allows it.

    Pytest's JUnit writer stores the module as a dotted classname and the
    path in ``file``. An absolute path and a relative one name the same
    test when the classname's module is a suffix of that path. When the
    two disagree, the classname wins: it does not contain the runner's
    checkout directory.
    """
    class_name = classname.strip()
    raw_name = name.strip() or "(unnamed)"
    base, parameters = split_display_name(raw_name)
    shown = f"{base}[{parameters}]" if parameters else base
    relative = _pytest_relative_file(file, class_name)
    if relative is not None:
        module = relative[: -len(".py")].replace("/", ".")
        classes: list[str] = []
        if class_name.startswith(module + "."):
            classes = [part for part in class_name[len(module) + 1 :].split(".") if part]
        node = relative
        for cls in classes:
            node += "::" + cls
        node += "::" + shown
        suite = relative if not classes else relative + "::" + "::".join(classes)
        return suite, base, parameters, relative, "pytest:" + node
    file_norm = normalise_file(file)
    if class_name:
        return class_name, base, parameters, file_norm, f"pytest:{class_name}::{shown}"
    if file_norm and not file_norm.startswith("/"):
        return file_norm, base, parameters, file_norm, f"pytest:{file_norm}::{shown}"
    return "", base, parameters, file_norm, f"pytest::{shown}"


def _pytest_relative_file(file: str, classname: str) -> str | None:
    norm = normalise_file(file)
    if not norm.endswith(".py"):
        return None
    module = norm[: -len(".py")].replace("/", ".")
    if not classname:
        if norm.startswith("/"):
            return None
        return norm
    parts = module.split(".")
    for index in range(len(parts)):
        suffix = ".".join(parts[index:])
        if not suffix:
            continue
        if classname == suffix or classname.startswith(suffix + "."):
            return "/".join(parts[index:]) + ".py"
    return None


@dataclass(frozen=True, slots=True)
class Origin:
    """Where one parsed report came from. Passed in by ingest; never read off the clock."""

    repo: str = ""
    run_id: str = ""
    attempt: int = 1
    attempt_basis: str = "local"
    head_sha: str = ""
    date: str = ""
    job: str = ""
    job_id: str = ""
    artifact_id: str = ""
    artifact_name: str = ""
    member: str = ""
    scope: str = ""


@dataclass(frozen=True, slots=True)
class Observation:
    """One stored execution: a result plus the CI coordinates it was ingested with."""

    v: int
    repo: str
    run_id: str
    attempt: int
    attempt_basis: str
    head_sha: str
    date: str
    job: str
    job_id: str
    artifact_id: str
    artifact_name: str
    member: str
    scope: str
    format: str
    variant: str
    framework: str
    suite: str
    name: str
    parameters: str
    file: str
    line: int | None
    test_key: str
    status: str
    duration_s: float | None
    message: str
    message_type: str
    fingerprint: str
    ordinal: int
    position: int
    intra_flake: bool
    truncated: bool
    labels: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {}
        for key in _OBSERVATION_KEYS:
            value = getattr(self, key)
            if key == "labels":
                body[key] = list(self.labels)
            else:
                body[key] = value
        return body

    @classmethod
    def from_json(cls, data: object) -> Observation | None:
        """None when the line cannot be a result. Callers count those and move on."""
        if not isinstance(data, dict):
            return None
        version = data.get("v", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version != 1:
            return None
        test_key = data.get("test_key")
        status = data.get("status")
        run_id = data.get("run_id")
        attempt = data.get("attempt")
        if not isinstance(test_key, str) or not test_key:
            return None
        if not isinstance(status, str) or not status:
            return None
        if not isinstance(run_id, str):
            return None
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
            return None
        labels_raw = data.get("labels") or ()
        labels: list[str] = []
        if isinstance(labels_raw, list):
            labels = [item for item in labels_raw if isinstance(item, str)]
        return cls(
            v=1,
            repo=_str(data.get("repo")),
            run_id=run_id,
            attempt=attempt,
            attempt_basis=_str(data.get("attempt_basis")),
            head_sha=_str(data.get("head_sha")),
            date=_str(data.get("date")),
            job=_str(data.get("job")),
            job_id=_str(data.get("job_id")),
            artifact_id=_str(data.get("artifact_id")),
            artifact_name=_str(data.get("artifact_name")),
            member=_str(data.get("member")),
            scope=_str(data.get("scope")),
            format=_str(data.get("format")),
            variant=_str(data.get("variant")),
            framework=_str(data.get("framework")),
            suite=_str(data.get("suite")),
            name=_str(data.get("name")),
            parameters=_str(data.get("parameters")),
            file=_str(data.get("file")),
            line=parse_line_number(data.get("line")),
            test_key=test_key,
            status=status,
            duration_s=parse_seconds(data.get("duration_s")),
            message=_str(data.get("message")),
            message_type=_str(data.get("message_type")),
            fingerprint=_str(data.get("fingerprint")),
            ordinal=_int(data.get("ordinal")),
            position=_int(data.get("position")),
            intra_flake=bool(data.get("intra_flake")),
            truncated=bool(data.get("truncated")),
            labels=tuple(labels),
        )


def observe(result: TestResult, origin: Origin) -> Observation:
    """Attach CI coordinates to a parsed result. The result's text is already bounded."""
    return Observation(
        v=1,
        repo=origin.repo,
        run_id=origin.run_id,
        attempt=origin.attempt,
        attempt_basis=origin.attempt_basis,
        head_sha=origin.head_sha,
        date=origin.date,
        job=origin.job,
        job_id=origin.job_id,
        artifact_id=origin.artifact_id,
        artifact_name=origin.artifact_name,
        member=origin.member,
        scope=origin.scope,
        format=result.format,
        variant=result.variant,
        framework=result.framework,
        suite=result.suite,
        name=result.name,
        parameters=result.parameters,
        file=result.file,
        line=result.line,
        test_key=result.key,
        status=result.status,
        duration_s=result.duration_s,
        message=result.message,
        message_type=result.message_type,
        fingerprint=result.fingerprint,
        ordinal=result.ordinal,
        position=result.position,
        intra_flake=result.intra_flake,
        truncated=result.truncated,
        labels=result.labels,
    )


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value
