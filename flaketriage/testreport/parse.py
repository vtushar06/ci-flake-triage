"""Dispatch a stream to the parser its bytes ask for.

``auto`` reads a prefix, sniffs it, and replays that prefix so the
parser still sees the start of the file. Zip archives are not sniffed
as a whole: each member is its own report, and directory entries are
ignored. Selecting one member by basename goes through
``artifacts.pick_zip_member``, which will not treat a sibling file or
a directory entry as the report.
"""

from __future__ import annotations

import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, cast

from .errors import ReportError, UnrecognisedReport
from .gotest import parse_gotest
from .junit import parse_junit
from .limits import Limits
from .members import candidate_members, is_zip_path, member_is_strong, open_zip
from .model import FAIL_STATUSES, PASS_STATUSES, TestResult
from .pytestjson import parse_pytest_json, parse_pytest_log
from .sniff import known_format, sniff
from .streamio import PrefixReader

_SNIFF_BYTES = 8192


@dataclass(frozen=True, slots=True)
class ParsedFile:
    """One report after parsing and the intra-attempt annotation."""

    format: str
    member: str
    results: tuple[TestResult, ...]
    warnings: tuple[str, ...]
    truncated: bool

    def to_json(self) -> dict[str, object]:
        return {
            "format": self.format,
            "member": self.member,
            "warnings": list(self.warnings),
            "truncated": self.truncated,
            "results": [result.to_json() for result in self.results],
        }


def parse_stream(
    stream: BinaryIO,
    *,
    fmt: str = "auto",
    member: str = "",
    limits: Limits | None = None,
) -> ParsedFile:
    """Parse one report. ``fmt`` is ``auto`` or one of the known formats."""
    caps = limits or Limits()
    reader: BinaryIO = stream
    if fmt == "auto":
        prefix = stream.read(_SNIFF_BYTES)
        detected = sniff(prefix)
        if detected is None:
            label = member or "report"
            raise UnrecognisedReport(f"{label} is not a JUnit, go test, or pytest JSON report")
        fmt = detected
        reader = cast(BinaryIO, PrefixReader(prefix, stream))
    else:
        try:
            fmt = known_format(fmt)
        except ValueError as exc:
            raise ReportError(str(exc), exit_code=2) from exc
    if fmt == "junit":
        parsed_xml = parse_junit(reader, caps)
        return _parsed_file(
            member,
            parsed_xml.format,
            parsed_xml.results,
            parsed_xml.warnings,
            parsed_xml.truncated,
        )
    if fmt == "gotest":
        parsed_go = parse_gotest(reader, caps)
        return _parsed_file(
            member, parsed_go.format, parsed_go.results, parsed_go.warnings, parsed_go.truncated
        )
    if fmt == "pytest-json":
        parsed_json = parse_pytest_json(reader, caps)
        return _parsed_file(
            member,
            parsed_json.format,
            parsed_json.results,
            parsed_json.warnings,
            parsed_json.truncated,
        )
    if fmt == "pytest-log":
        parsed_log = parse_pytest_log(reader, caps)
        return _parsed_file(
            member,
            parsed_log.format,
            parsed_log.results,
            parsed_log.warnings,
            parsed_log.truncated,
        )
    raise ReportError(f"unknown format {fmt}", exit_code=2)


def parse_path(
    path: Path,
    *,
    fmt: str = "auto",
    members: Sequence[str] = (),
    limits: Limits | None = None,
) -> tuple[ParsedFile, ...]:
    """Parse a file or, when ``path`` is a zip, the report members inside it."""
    if not path.is_file():
        raise ReportError(f"{path} is not a file", exit_code=2)
    caps = limits or Limits()
    if is_zip_path(path):
        return _parse_zip(path, fmt=fmt, members=members, limits=caps)
    with path.open("rb") as handle:
        return (parse_stream(handle, fmt=fmt, member=path.name, limits=caps),)


def _parsed_file(
    member: str,
    fmt: str,
    results: Sequence[TestResult],
    warnings: Sequence[str],
    truncated: bool,
) -> ParsedFile:
    return ParsedFile(
        format=fmt,
        member=member,
        results=tuple(annotate_intra(results)),
        warnings=tuple(warnings),
        truncated=truncated,
    )


def annotate_intra(results: Sequence[TestResult]) -> list[TestResult]:
    """Mark executions where an earlier try failed and a later one passed.

    The mark is per file. Cross-attempt flakes are a different question
    and are decided from the ledger, where each attempt is its own file.
    Surefire's ``<flakyFailure>`` arrives already marked; this pass ORs
    that with what the ordinals show.
    """
    groups: dict[str, list[int]] = {}
    indexed = list(results)
    for index, result in enumerate(indexed):
        groups.setdefault(result.key, []).append(index)
    flip: set[int] = set()
    for indexes in groups.values():
        saw_fail = False
        recovered = False
        for index in indexes:
            status = indexed[index].status
            if status in FAIL_STATUSES:
                saw_fail = True
            elif saw_fail and status in PASS_STATUSES:
                recovered = True
                break
        if recovered:
            flip.update(indexes)
    if not flip:
        return indexed
    out: list[TestResult] = []
    for index, result in enumerate(indexed):
        if index in flip and not result.intra_flake:
            out.append(replace(result, intra_flake=True))
        else:
            out.append(result)
    return out


def _parse_zip(
    path: Path,
    *,
    fmt: str,
    members: Sequence[str],
    limits: Limits,
) -> tuple[ParsedFile, ...]:
    try:
        archive = open_zip(path)
    except zipfile.BadZipFile as exc:
        raise ReportError(f"{path} is not a zip archive") from exc
    parsed: list[ParsedFile] = []
    with archive:
        chosen = candidate_members(archive.namelist(), wanted=members, artifact_name=path.name)
        if members and not chosen:
            raise ReportError(f"{path} has no member named {', '.join(members)}")
        for name in chosen:
            info = archive.getinfo(name)
            if info.file_size > limits.max_member_bytes:
                raise ReportError(f"{name} exceeds {limits.max_member_bytes} bytes")
            with archive.open(name) as handle:
                try:
                    parsed.append(
                        parse_stream(cast(BinaryIO, handle), fmt=fmt, member=name, limits=limits)
                    )
                except ReportError as exc:
                    if _strong_member(name) or fmt != "auto":
                        raise ReportError(f"{name}: {exc}") from exc
                    # A weak candidate that is not a report is skipped.
                    continue
    if not parsed and not members:
        raise ReportError(f"{path} contains no test report")
    return tuple(parsed)


def _strong_member(name: str) -> bool:
    return member_is_strong(name)
