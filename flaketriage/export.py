"""Write known flake signatures as JUnit, CSV, SARIF, or JSON.

The corpus keeps one record per confirmed flake, including failures that
never produced a signature. An export is one record per signature: a
dashboard wants the flake, not every night it fired. Records with no
signature are counted and left out. They have no test name to attach to.

Designed failures stay in the file, because the known-flakes report lists
them, but they are not marked flaky. The tests-included gate fails on
purpose; calling it a flake is the mistake the designed bucket exists to
prevent.

A missing oracle is the rerun oracle. Corpora written before that field
existed contain only rerun-confirmed flakes, and that is the same default
corroborate uses.

Dates are the UTC day already stored on the flake. ``--since`` is
inclusive and compares those days as dates. Nothing in this module talks
to GitHub; job URLs are built from ids the corpus already holds.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .classify import classify
from .providers.links import job_url

FORMATS: tuple[str, ...] = ("junit", "csv", "sarif", "json")

CSV_COLUMNS: tuple[str, ...] = (
    "repo",
    "workflow",
    "since",
    "signature",
    "bucket",
    "count",
    "first_seen",
    "last_seen",
    "rerun_count",
    "corroborated_count",
    "jobs",
    "sample_run_id",
    "sample_job_id",
    "sample_url",
)

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
TOOL_URI = "https://github.com/vtushar06/ci-flake-triage"

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ORACLE_RERUN = "rerun"
_ORACLE_CORROBORATED = "corroborated"
_DESIGNED = "designed"


class ExportError(Exception):
    """Arguments or a corpus this command cannot export.

    ``exit_code`` 2 is a usage error (``--since``, ``--format``).
    ``exit_code`` 1 is a corpus record or an output path.
    """

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class Occurrence:
    """One confirmed flake, already reduced to the fields an export shows."""

    date: str
    run_id: str
    job_id: str
    job: str
    oracle: str
    url: str


@dataclass(frozen=True)
class SignatureExport:
    """Every occurrence of one signature inside the requested window."""

    signature: str
    bucket: str
    why: str
    count: int
    first_seen: str
    last_seen: str
    rerun_count: int
    corroborated_count: int
    jobs: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]

    @property
    def sample(self) -> Occurrence:
        """Latest occurrence. CSV and SARIF cite this one as the location."""
        return self.occurrences[-1]


@dataclass(frozen=True)
class Report:
    """The whole export, independent of which format renders it."""

    repo: str | None
    workflow: str | None
    since: str | None
    omitted_without_signature: int
    signatures: tuple[SignatureExport, ...]


def parse_since(value: str | None) -> str | None:
    """Return ``value`` when it is a real ``YYYY-MM-DD``, else None.

    Zero-padded, four-digit years only. A looser parse would make the
    string comparison against flake dates wrong (``2026-6-01`` sorts
    after ``2026-12-01``).
    """
    if value is None:
        return None
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ExportError(f"since must be YYYY-MM-DD, not {value!r}", exit_code=2)
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ExportError(f"since must be YYYY-MM-DD, not {value!r}", exit_code=2) from None
    return value


def render(
    state: Mapping[str, Any],
    fmt: str,
    since: str | None = None,
    today: date | None = None,
) -> str:
    """Render ``state`` in ``fmt``.

    ``today`` is the JUnit timestamp. The other formats do not contain a
    clock, so two runs over the same corpus are byte-identical.
    """
    if fmt not in FORMATS:
        raise ExportError(f"unknown format {fmt!r}", exit_code=2)
    report = build_report(state, since)
    if fmt == "junit":
        return _render_junit(report, today if today is not None else _utc_today())
    if fmt == "csv":
        return _render_csv(report)
    if fmt == "sarif":
        return _render_sarif(report)
    return _render_json(report)


def build_report(state: Mapping[str, Any], since: str | None = None) -> Report:
    """Group a corpus into signature rows.

    Does not modify ``state``. ``since`` None keeps every dated flake.
    """
    if not isinstance(state, Mapping):
        raise ExportError("corpus state is not an object")
    window = parse_since(since)
    flakes = state.get("flakes", [])
    if flakes is None:
        flakes = []
    if not isinstance(flakes, list):
        raise ExportError("corpus flakes field is not a list")

    repo = _optional_str(state, "repo")
    workflow = _optional_str(state, "workflow")
    provider = _optional_str(state, "provider") or "github"
    endpoint = _optional_str(state, "endpoint")
    grouped: dict[str, list[tuple[Occurrence, str]]] = {}
    omitted = 0
    for flake in flakes:
        if not isinstance(flake, Mapping):
            raise ExportError("corpus flakes contains a non-object record")
        day = _flake_date(flake)
        if window is not None and day < window:
            continue
        signature = _signature_of(flake)
        if signature is None:
            omitted += 1
            continue
        grouped.setdefault(signature, []).append(
            (
                _occurrence(flake, repo, day, provider=provider, endpoint=endpoint),
                _raw_of(flake),
            )
        )

    rows: list[SignatureExport] = []
    for signature, drafts in grouped.items():
        drafts.sort(key=lambda item: _occurrence_key(item[0]))
        occurrences = tuple(item[0] for item in drafts)
        raw = drafts[-1][1]
        bucket, why = _bucket(signature, raw)
        rows.append(
            SignatureExport(
                signature=signature,
                bucket=bucket,
                why=why,
                count=len(occurrences),
                first_seen=occurrences[0].date,
                last_seen=occurrences[-1].date,
                rerun_count=sum(1 for item in occurrences if item.oracle == _ORACLE_RERUN),
                corroborated_count=sum(
                    1 for item in occurrences if item.oracle == _ORACLE_CORROBORATED
                ),
                jobs=tuple(sorted({item.job for item in occurrences})),
                occurrences=occurrences,
            )
        )
    rows.sort(key=lambda row: (-row.count, row.signature))
    return Report(
        repo=repo,
        workflow=workflow,
        since=window,
        omitted_without_signature=omitted,
        signatures=tuple(rows),
    )


def assign_rule_ids(
    signatures: Sequence[str],
    digest: Callable[[str], str] | None = None,
) -> list[str]:
    """SARIF rule ids, one per signature, unique inside a single document.

    The id is ``flake/`` plus the first 16 hex digits of SHA-256 over the
    UTF-8 signature. A collision in that prefix gets ``-2``, ``-3``, ...
    so a document never contains two rules with one id.
    """

    def sha16(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    finger = digest if digest is not None else sha16
    used: set[str] = set()
    out: list[str] = []
    for signature in signatures:
        base = f"flake/{finger(signature)}"
        ident = base
        n = 2
        while ident in used:
            ident = f"{base}-{n}"
            n += 1
        used.add(ident)
        out.append(ident)
    return out


def write_output(text: str, path: str | None) -> None:
    """Write ``text`` to ``path``, or to stdout when ``path`` is None or ``-``.

    The file is replaced atomically. A missing parent directory is an
    error rather than a directory this command creates on its own.
    """
    if path is None or path == "-":
        sys.stdout.buffer.write(text.encode("utf-8"))
        return
    dest = Path(path)
    if dest.exists() and dest.is_dir():
        raise ExportError(f"output path is a directory: {dest}", exit_code=1)
    parent = dest.parent
    if not parent.is_dir():
        raise ExportError(f"directory does not exist: {parent}", exit_code=1)
    tmp = parent / f".{dest.name}.{os.getpid()}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, dest)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _optional_str(state: Mapping[str, Any], key: str) -> str | None:
    value = state.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise ExportError(f"corpus {key} is not a string")


def _ident(flake: Mapping[str, Any]) -> str:
    run_id = flake.get("run_id")
    job_id = flake.get("job_id")
    if run_id is None and job_id is None:
        return "(no run id)"
    return f"run {run_id} job {job_id}"


def _flake_date(flake: Mapping[str, Any]) -> str:
    value = flake.get("date")
    ident = _ident(flake)
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ExportError(f"{ident} has date {value!r}, want YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ExportError(f"{ident} has date {value!r}, want YYYY-MM-DD") from None
    return value


def _signature_of(flake: Mapping[str, Any]) -> str | None:
    sig = flake.get("sig")
    if not isinstance(sig, str) or not sig.strip():
        return None
    return sig


def _raw_of(flake: Mapping[str, Any]) -> str:
    raw = flake.get("raw")
    if isinstance(raw, str):
        return raw
    return ""


def _required_text(flake: Mapping[str, Any], key: str) -> str:
    value = flake.get(key)
    if value is None or value == "":
        raise ExportError(f"{_ident(flake)} is missing {key}")
    return str(value)


def _occurrence(
    flake: Mapping[str, Any],
    repo: str | None,
    day: str,
    *,
    provider: str = "github",
    endpoint: str | None = None,
) -> Occurrence:
    run_id = _required_text(flake, "run_id")
    job_id = _required_text(flake, "job_id")
    job = _required_text(flake, "job")
    remembered = flake.get("web_url")
    return Occurrence(
        date=day,
        run_id=run_id,
        job_id=job_id,
        job=job,
        oracle=_oracle(flake),
        url=_job_url(
            repo,
            run_id,
            job_id,
            provider=provider,
            endpoint=endpoint,
            web_url=remembered if isinstance(remembered, str) else None,
        ),
    )


def _oracle(flake: Mapping[str, Any]) -> str:
    value = flake.get("oracle")
    if value is None or value == "":
        return _ORACLE_RERUN
    return str(value)


def _job_url(
    repo: str | None,
    run_id: str,
    job_id: str,
    *,
    provider: str = "github",
    endpoint: str | None = None,
    web_url: str | None = None,
) -> str:
    if provider != "gitlab":
        if not repo:
            return ""
        return f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}"
    return job_url(
        repo or "",
        run_id,
        job_id,
        provider="gitlab",
        endpoint=endpoint,
        web_url=web_url,
    )


def _occurrence_key(item: Occurrence) -> tuple[str, str, str, str]:
    # Opaque strings, not integers. Run and job ids are not guaranteed to
    # be numeric, and a numeric sort would disagree with a text one.
    return (item.date, item.run_id, item.job_id, item.job)


def _bucket(signature: str, raw: str) -> tuple[str, str]:
    bucket, why = classify(signature, raw)
    return str(bucket), str(why)


def _times(n: int) -> str:
    return "1 time" if n == 1 else f"{n} times"


def _when(row: SignatureExport) -> str:
    if row.first_seen == row.last_seen:
        return f"on {row.first_seen}"
    return f"from {row.first_seen} to {row.last_seen}"


def _seen(row: SignatureExport) -> str:
    if row.bucket == _DESIGNED:
        head = "Designed failure, not a flake"
    else:
        head = "Confirmed flake"
    return f"{head}, seen {_times(row.count)} {_when(row)}"


def _one_line(text: str, limit: int = 400) -> str:
    line = " ".join(text.split())
    if len(line) <= limit:
        return line
    return line[: limit - 3] + "..."


def _render_json(report: Report) -> str:
    payload = {
        "version": 1,
        "repo": report.repo,
        "workflow": report.workflow,
        "since": report.since,
        "omitted_without_signature": report.omitted_without_signature,
        "signatures": [_signature_json(row) for row in report.signatures],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _signature_json(row: SignatureExport) -> dict[str, Any]:
    return {
        "signature": row.signature,
        "bucket": row.bucket,
        "why": row.why,
        "count": row.count,
        "first_seen": row.first_seen,
        "last_seen": row.last_seen,
        "rerun_count": row.rerun_count,
        "corroborated_count": row.corroborated_count,
        "jobs": list(row.jobs),
        "occurrences": [_occurrence_json(item) for item in row.occurrences],
    }


def _occurrence_json(item: Occurrence) -> dict[str, str]:
    return {
        "date": item.date,
        "run_id": item.run_id,
        "job_id": item.job_id,
        "job": item.job,
        "oracle": item.oracle,
        "url": item.url,
    }


def _render_csv(report: Report) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in report.signatures:
        writer.writerow(_csv_values(report, row))
    return buffer.getvalue()


def _csv_values(report: Report, row: SignatureExport) -> list[str]:
    sample = row.sample
    values = {
        "repo": report.repo or "",
        "workflow": report.workflow or "",
        "since": report.since or "",
        "signature": row.signature,
        "bucket": row.bucket,
        "count": str(row.count),
        "first_seen": row.first_seen,
        "last_seen": row.last_seen,
        "rerun_count": str(row.rerun_count),
        "corroborated_count": str(row.corroborated_count),
        "jobs": "; ".join(row.jobs),
        "sample_run_id": sample.run_id,
        "sample_job_id": sample.job_id,
        "sample_url": sample.url,
    }
    return [values[column] for column in CSV_COLUMNS]


def _render_junit(report: Report, today: date) -> str:
    skipped = sum(1 for row in report.signatures if row.bucket == _DESIGNED)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<testsuites name="flaketriage">',
        "  <testsuite"
        + _attrs(
            (
                ("name", "known-flakes"),
                ("tests", str(len(report.signatures))),
                ("failures", "0"),
                ("errors", "0"),
                ("skipped", str(skipped)),
                ("time", "0"),
                ("timestamp", f"{today.isoformat()}T00:00:00Z"),
            )
        )
        + ">",
        "    <properties>",
        _property("      ", "repo", report.repo or ""),
        _property("      ", "workflow", report.workflow or ""),
        _property("      ", "since", report.since or ""),
        _property("      ", "omitted_without_signature", str(report.omitted_without_signature)),
        "    </properties>",
    ]
    for row in report.signatures:
        lines.extend(_junit_case(row))
    lines.append("  </testsuite>")
    lines.append("</testsuites>")
    return "\n".join(lines) + "\n"


def _junit_case(row: SignatureExport) -> list[str]:
    lines = [
        "    <testcase"
        + _attrs(
            (
                ("name", row.signature),
                ("classname", f"flaketriage.{row.bucket}"),
                ("time", "0"),
            )
        )
        + ">",
        "      <properties>",
        _property("        ", "flaky", "false" if row.bucket == _DESIGNED else "true"),
        _property("        ", "bucket", row.bucket),
        _property("        ", "count", str(row.count)),
        _property("        ", "first_seen", row.first_seen),
        _property("        ", "last_seen", row.last_seen),
        _property("        ", "rerun_count", str(row.rerun_count)),
        _property("        ", "corroborated_count", str(row.corroborated_count)),
        _property("        ", "jobs", "; ".join(row.jobs)),
        _property("        ", "sample_url", row.sample.url),
        "      </properties>",
    ]
    body = _detail(row)
    if row.bucket == _DESIGNED:
        lines.append(f"      <skipped{_attrs((('message', _seen(row)),))}/>")
        lines.append(f"      <system-out>{_xml_text(body)}</system-out>")
    else:
        lines.append(
            "      <flakyFailure"
            + _attrs((("message", _seen(row)), ("type", row.bucket)))
            + f">{_xml_text(body)}</flakyFailure>"
        )
    lines.append("    </testcase>")
    return lines


def _detail(row: SignatureExport) -> str:
    lines = [row.signature, f"bucket: {row.bucket}", f"why: {row.why}"]
    if row.jobs:
        lines.append("jobs: " + "; ".join(row.jobs))
    for item in row.occurrences:
        lines.append(f"{item.date} {item.oracle} {item.job} {item.url}".rstrip())
    return "\n".join(lines)


def _attrs(pairs: Sequence[tuple[str, str]]) -> str:
    return "".join(f' {name}="{_xml_text(value, attr=True)}"' for name, value in pairs)


def _property(indent: str, name: str, value: str) -> str:
    return (
        f"{indent}<property"
        f' name="{_xml_text(name, attr=True)}"'
        f' value="{_xml_text(value, attr=True)}"/>'
    )


def _xml_text(text: str, *, attr: bool = False) -> str:
    """Escape text for XML 1.0.

    Control characters other than tab, newline and carriage return are
    illegal in XML 1.0. They become U+FFFD so one bad log line cannot
    make the document unreadable. Newlines inside attributes are written
    as character references; the parser turns them back into newlines.
    """
    parts: list[str] = []
    for char in text:
        code = ord(char)
        if char == "&":
            parts.append("&amp;")
        elif char == "<":
            parts.append("&lt;")
        elif char == ">":
            parts.append("&gt;")
        elif attr and char == '"':
            parts.append("&quot;")
        elif attr and char in "\n\r\t":
            parts.append(f"&#{code};")
        elif (code < 0x20 and char not in "\n\r\t") or code in (0xFFFE, 0xFFFF):
            parts.append("\ufffd")
        else:
            parts.append(char)
    return "".join(parts)


def _render_sarif(report: Report) -> str:
    names = [row.signature for row in report.signatures]
    rule_ids = assign_rule_ids(names)
    rules: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for index, row in enumerate(report.signatures):
        digest = hashlib.sha256(row.signature.encode("utf-8")).hexdigest()
        rules.append(
            {
                "id": rule_ids[index],
                "shortDescription": {"text": _one_line(row.signature, 120)},
                "fullDescription": {"text": row.signature},
                "help": {"text": row.why or "confirmed flake"},
                "properties": {"bucket": row.bucket},
            }
        )
        results.append(_sarif_result(row, rule_ids[index], index, digest))
    document = {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "flaketriage",
                        "informationUri": TOOL_URI,
                        "rules": rules,
                    }
                },
                "results": results,
                "properties": {
                    "repo": report.repo,
                    "workflow": report.workflow,
                    "since": report.since,
                    "omitted_without_signature": report.omitted_without_signature,
                },
            }
        ],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _sarif_result(row: SignatureExport, rule_id: str, index: int, digest: str) -> dict[str, Any]:
    sample = row.sample
    result: dict[str, Any] = {
        "ruleId": rule_id,
        "ruleIndex": index,
        "level": _sarif_level(row.bucket),
        "kind": _sarif_kind(row.bucket),
        "message": {"text": f"{_seen(row)} ({row.bucket}): {_one_line(row.signature)}"},
        "locations": [
            {
                "physicalLocation": {"artifactLocation": {"uri": _artifact_uri(sample)}},
                "message": {"text": f"{sample.date} {sample.job}"},
            }
        ],
    }
    related = _related_locations(row)
    if related:
        result["relatedLocations"] = related
    if sample.url.startswith("https://"):
        result["hostedViewerUri"] = sample.url
    result["partialFingerprints"] = {"signatureSha256": digest}
    result["properties"] = {
        "signature": row.signature,
        "bucket": row.bucket,
        "why": row.why,
        "count": row.count,
        "first_seen": row.first_seen,
        "last_seen": row.last_seen,
        "rerun_count": row.rerun_count,
        "corroborated_count": row.corroborated_count,
        "jobs": list(row.jobs),
        "sample_url": sample.url,
    }
    return result


def _related_locations(row: SignatureExport) -> list[dict[str, Any]]:
    earlier = row.occurrences[:-1]
    locations: list[dict[str, Any]] = []
    for index, item in enumerate(earlier, start=1):
        locations.append(
            {
                "id": index,
                "message": {"text": f"{item.date} {item.oracle} {item.job}"},
                "physicalLocation": {"artifactLocation": {"uri": _artifact_uri(item)}},
            }
        )
    return locations


def _artifact_uri(item: Occurrence) -> str:
    if item.url:
        return item.url
    return f"urn:flaketriage:{item.run_id}:{item.job_id}"


def _sarif_level(bucket: str) -> str:
    if bucket == _DESIGNED:
        return "none"
    if bucket == "infra":
        return "note"
    return "warning"


def _sarif_kind(bucket: str) -> str:
    if bucket == _DESIGNED:
        return "informational"
    return "review"
