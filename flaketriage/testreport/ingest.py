"""Ingest test reports from a path or from a rerun's artifacts.

Local files never touch GitHub. A corpus ingest lists the artifacts of
each re-run, downloads the ones whose names look like test reports, and
parses every matching member. The attempt comes from the artifact's
``run_attempt`` when GitHub sent one, otherwise from the job window
(see ``assign``). The date is the run's ``created_at``, or the corpus
date when that is all we have. It is never the wall clock.

Already-ingested sources are skipped. ``--force`` forgets them first.
A member that fails to parse is recorded as a failed source so the next
run does not download it again; the first run still exits non-zero.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, cast

from .. import gh
from ..store import load_state
from .assign import ArtifactRef, Assignment, JobSpan, assign_artifacts
from .errors import ReportError, ReportLimitError, UnrecognisedReport
from .ledger import Ledger
from .limits import Limits
from .members import (
    candidate_members,
    is_zip_path,
    member_is_candidate,
    member_is_strong,
    open_zip_bytes,
    safe_member_name,
)
from .model import Observation, Origin, observe, parse_day
from .parse import parse_stream
from .streamio import BoundedReader

_ARTIFACT_HINT = re.compile(
    r"(junit|surefire|test-results|test_results|pytest|ctest|go-?test|jest|test-report|test_report)",
    re.IGNORECASE,
)
_JOURNAL = re.compile(r"\Ajournal-.+\.log\Z", re.IGNORECASE)
_SKIP_DIR = frozenset({"__pycache__", ".git"})


@dataclass
class IngestSummary:
    """What one ingest call did. ``errors`` make the command exit 1."""

    sources: int = 0
    observations: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def merge(self, other: IngestSummary) -> None:
        self.sources += other.sources
        self.observations += other.observations
        self.skipped += other.skipped
        self.errors.extend(other.errors)
        self.notes.extend(other.notes)

    @property
    def exit_code(self) -> int:
        return 1 if self.errors else 0

    def text(self) -> str:
        lines = [
            f"ingested {self.sources} sources, {self.observations} tests, skipped {self.skipped}"
        ]
        lines.extend(self.notes)
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class LocalRequest:
    """Coordinates for files that are already on disk. All of them are required."""

    path: Path
    run_id: str
    attempt: int
    date: str
    repo: str = ""
    head_sha: str = ""
    job: str = ""
    job_id: str = ""
    artifact_name: str = ""
    artifact_id: str = ""
    members: tuple[str, ...] = ()
    fmt: str = "auto"


def ingest_path(
    request: LocalRequest,
    *,
    ledger: Ledger | None = None,
    limits: Limits | None = None,
    force: bool = False,
) -> IngestSummary:
    """Parse ``request.path`` (a file, a zip, or a directory) into the ledger."""
    _require_local(request)
    store = ledger or Ledger()
    caps = limits or Limits()
    summary = IngestSummary()
    path = request.path
    if not path.exists():
        raise ReportError(f"{path} does not exist", exit_code=2)
    if path.is_dir():
        _ingest_directory(request, store, caps, force, summary)
        return summary
    if not path.is_file():
        raise ReportError(f"{path} is not a file or directory", exit_code=2)
    if is_zip_path(path):
        blob = _read_file(path, caps.max_bytes)
        _ingest_blob(
            blob,
            name=request.artifact_name or path.name,
            artifact_id=request.artifact_id or "local",
            origin_for=_local_origin(request),
            wanted=request.members,
            fmt=request.fmt,
            ledger=store,
            limits=caps,
            force=force,
            summary=summary,
        )
        return summary
    _ingest_one(
        _read_file(path, caps.max_bytes),
        member=path.name,
        fmt=request.fmt,
        origin=_file_origin(request, path.name),
        key=_file_key(request, path.name),
        ledger=store,
        limits=caps,
        force=force,
        summary=summary,
        strong=True,
    )
    return summary


def ingest_run(
    repo: str,
    run_id: str,
    *,
    created: str | None = None,
    ledger: Ledger | None = None,
    limits: Limits | None = None,
    force: bool = False,
    artifact_regex: str | None = None,
    all_artifacts: bool = False,
    grace: timedelta | None = None,
) -> IngestSummary:
    """Download test-report artifacts for one workflow run and ingest each attempt."""
    if not repo or "/" not in repo:
        raise ReportError("repo must be owner/name", exit_code=2)
    if not run_id:
        raise ReportError("run id is required", exit_code=2)
    store = ledger or Ledger()
    caps = limits or Limits()
    window = grace if grace is not None else timedelta(seconds=600)
    pattern = _compile_regex(artifact_regex)
    payload = gh.api(f"repos/{repo}/actions/runs/{run_id}")
    if not isinstance(payload, dict):
        raise ReportError(f"run {run_id} is gone")
    attempt_count = _attempt_count(payload)
    if attempt_count is None:
        raise ReportError(f"run {run_id} did not include run_attempt")
    day = _run_day(payload, created)
    if day is None:
        raise ReportError(f"run {run_id} has no created_at and no corpus date")
    raw_sha = payload.get("head_sha")
    sha = raw_sha if isinstance(raw_sha, str) else ""
    artifacts = [
        _artifact_ref(item)
        for item in gh.paginate(f"repos/{repo}/actions/runs/{run_id}/artifacts", "artifacts")
        if isinstance(item, dict)
    ]
    jobs: list[JobSpan] = []
    for attempt in range(1, attempt_count + 1):
        path = f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
        for item in gh.paginate(path, "jobs"):
            if isinstance(item, dict):
                jobs.append(_job_span(item, attempt))
    assigned = assign_artifacts(artifacts, jobs, attempt_count=attempt_count, grace=window)
    summary = IngestSummary()
    for assignment in assigned:
        _ingest_assignment(
            repo=repo,
            run_id=run_id,
            sha=sha,
            day=day,
            assignment=assignment,
            pattern=pattern,
            all_artifacts=all_artifacts,
            ledger=store,
            limits=caps,
            force=force,
            summary=summary,
        )
    if not assigned:
        summary.notes.append(f"run {run_id} has no artifacts")
    return summary


def ingest_corpus(
    *,
    run_id: str | None = None,
    repo: str | None = None,
    ledger: Ledger | None = None,
    limits: Limits | None = None,
    force: bool = False,
    artifact_regex: str | None = None,
    all_artifacts: bool = False,
    grace: timedelta | None = None,
) -> IngestSummary:
    """Ingest one run, or every re-run recorded in the corpus.

    The corpus supplies the repo and the run list. It is not modified.
    ``--run`` without a corpus still works when ``repo`` is passed: the
    run is fetched on its own.
    """
    state = load_state()
    corpus_repo = state.get("repo") if isinstance(state.get("repo"), str) else ""
    if run_id is None and not corpus_repo:
        raise ReportError("pass --repo and --run, or scan a corpus first", exit_code=2)
    if repo and corpus_repo and repo != corpus_repo and run_id is None:
        raise ReportError(
            f"corpus is for {corpus_repo}; pass --run to ingest {repo} without it",
            exit_code=2,
        )
    chosen = repo or corpus_repo
    if not chosen:
        raise ReportError("pass --repo and --run, or scan a corpus first", exit_code=2)
    store = ledger or Ledger()
    caps = limits or Limits()
    if run_id:
        created = _corpus_created(state, run_id)
        return ingest_run(
            chosen,
            run_id,
            created=created,
            ledger=store,
            limits=caps,
            force=force,
            artifact_regex=artifact_regex,
            all_artifacts=all_artifacts,
            grace=grace,
        )
    selected = _rerun_ids(state)
    summary = IngestSummary()
    if not selected:
        summary.notes.append("no re-run runs in the corpus")
        return summary
    for rid, created in selected:
        summary.merge(
            ingest_run(
                chosen,
                rid,
                created=created,
                ledger=store,
                limits=caps,
                force=force,
                artifact_regex=artifact_regex,
                all_artifacts=all_artifacts,
                grace=grace,
            )
        )
    return summary


def _ingest_directory(
    request: LocalRequest,
    ledger: Ledger,
    limits: Limits,
    force: bool,
    summary: IngestSummary,
) -> None:
    files = list(_iter_files(request.path, limits.max_directory_files))
    if not files:
        summary.notes.append(f"{request.path} contains no test reports")
        return
    for path in files:
        relative = path.relative_to(request.path).as_posix()
        if is_zip_path(path):
            blob = _read_file(path, limits.max_bytes)
            name = request.artifact_name or path.name
            _ingest_blob(
                blob,
                name=name,
                artifact_id=request.artifact_id or "local",
                origin_for=_local_origin(request, scope_name=name),
                wanted=request.members,
                fmt=request.fmt,
                ledger=ledger,
                limits=limits,
                force=force,
                summary=summary,
                key_prefix=relative,
            )
            continue
        _ingest_one(
            _read_file(path, limits.max_bytes),
            member=relative,
            fmt=request.fmt,
            origin=_file_origin(request, relative),
            key=_file_key(request, relative),
            ledger=ledger,
            limits=limits,
            force=force,
            summary=summary,
            strong=member_is_strong(path.name),
        )


def _ingest_assignment(
    *,
    repo: str,
    run_id: str,
    sha: str,
    day: str,
    assignment: Assignment,
    pattern: re.Pattern[str] | None,
    all_artifacts: bool,
    ledger: Ledger,
    limits: Limits,
    force: bool,
    summary: IngestSummary,
) -> None:
    artifact = assignment.artifact
    label = artifact.name or artifact.artifact_id
    if not _should_download(artifact.name, pattern=pattern, all_artifacts=all_artifacts):
        summary.skipped += 1
        return
    if artifact.expired:
        summary.skipped += 1
        summary.notes.append(f"{label} has expired")
        return
    if artifact.size is not None and artifact.size > limits.max_bytes:
        summary.errors.append(f"{label} is {artifact.size} bytes, over the {limits.max_bytes} cap")
        return
    blob = gh.api_bytes(f"repos/{repo}/actions/artifacts/{artifact.artifact_id}/zip")
    if not blob:
        summary.errors.append(f"{label}: download failed")
        return
    if len(blob) > limits.max_bytes:
        summary.errors.append(f"{label} download is {len(blob)} bytes, over the cap")
        return

    def origin_for(member: str) -> Origin:
        return Origin(
            repo=repo,
            run_id=run_id,
            attempt=assignment.attempt if assignment.attempt >= 1 else 0,
            attempt_basis=assignment.basis,
            head_sha=sha,
            date=day,
            job=assignment.job,
            job_id=assignment.job_id,
            artifact_id=artifact.artifact_id,
            artifact_name=artifact.name,
            member=member,
            scope=assignment.scope,
        )

    _ingest_blob(
        blob,
        name=artifact.name,
        artifact_id=artifact.artifact_id,
        origin_for=origin_for,
        wanted=(),
        fmt="auto",
        ledger=ledger,
        limits=limits,
        force=force,
        summary=summary,
        run_id=run_id,
    )


def _ingest_blob(
    blob: bytes,
    *,
    name: str,
    artifact_id: str,
    origin_for: Callable[[str], Origin],
    wanted: Sequence[str],
    fmt: str,
    ledger: Ledger,
    limits: Limits,
    force: bool,
    summary: IngestSummary,
    run_id: str = "",
    key_prefix: str = "",
) -> None:
    try:
        archive = open_zip_bytes(blob)
    except zipfile.BadZipFile:
        summary.errors.append(f"{name} is not a zip")
        return
    with archive:
        names = archive.namelist()
        chosen = candidate_members(names, wanted=wanted, artifact_name=name)
        if wanted and not chosen:
            summary.errors.append(f"{name} has no member named {', '.join(wanted)}")
            return
        if not chosen:
            summary.skipped += 1
            summary.notes.append(f"{name} contains no test report")
            return
        if len(chosen) > limits.max_artifact_members:
            summary.errors.append(f"{name} has {len(chosen)} report members, over the cap")
            return
        for member in chosen:
            info = archive.getinfo(member)
            stored = safe_member_name(member)
            if info.file_size > limits.max_member_bytes:
                summary.errors.append(f"{stored} exceeds {limits.max_member_bytes} bytes")
                continue
            try:
                payload = _read_member(archive, member, limits.max_member_bytes)
            except ReportLimitError as exc:
                summary.errors.append(f"{stored}: {exc}")
                continue
            origin = origin_for(stored)
            key = _artifact_key(
                origin.run_id or run_id,
                origin.attempt,
                artifact_id,
                stored,
                prefix=key_prefix,
            )
            _ingest_one(
                payload,
                member=stored,
                fmt=fmt,
                origin=origin,
                key=key,
                ledger=ledger,
                limits=limits,
                force=force,
                summary=summary,
                strong=member_is_strong(member) or bool(wanted) or fmt != "auto",
            )


def _ingest_one(
    payload: bytes,
    *,
    member: str,
    fmt: str,
    origin: Origin,
    key: str,
    ledger: Ledger,
    limits: Limits,
    force: bool,
    summary: IngestSummary,
    strong: bool,
) -> None:
    if not force and _already(ledger, key, summary, member):
        return
    if force:
        ledger.forget(key)
    digest = hashlib.sha256(payload).hexdigest()
    meta: dict[str, Any] = {
        "sha256": digest,
        "bytes": len(payload),
        "member": member,
        "run_id": origin.run_id,
        "attempt": origin.attempt,
        "repo": origin.repo,
        "date": origin.date,
        "artifact_id": origin.artifact_id,
        "artifact_name": origin.artifact_name,
    }
    try:
        parsed = parse_stream(io.BytesIO(payload), fmt=fmt, member=member, limits=limits)
    except UnrecognisedReport as exc:
        if not strong and fmt == "auto":
            summary.skipped += 1
            return
        meta["errors"] = [str(exc)]
        meta["warnings"] = []
        meta["format"] = ""
        meta["truncated"] = False
        ledger.remember(key, meta, [])
        summary.errors.append(f"{member}: {exc}")
        return
    except ReportError as exc:
        meta["errors"] = [str(exc)]
        meta["warnings"] = []
        meta["format"] = ""
        meta["truncated"] = False
        ledger.remember(key, meta, [])
        summary.errors.append(f"{member}: {exc}")
        return
    observations = [observe(result, origin) for result in parsed.results]
    meta["errors"] = []
    meta["warnings"] = list(parsed.warnings)
    meta["format"] = parsed.format
    meta["truncated"] = parsed.truncated
    _remember(ledger, key, meta, observations)
    summary.sources += 1
    summary.observations += len(observations)
    for warning in parsed.warnings:
        summary.notes.append(f"{member}: {warning}")


def _already(ledger: Ledger, key: str, summary: IngestSummary, member: str) -> bool:
    existing = ledger.get(key)
    if existing is None:
        return False
    errors = existing.get("errors")
    if isinstance(errors, list) and errors:
        summary.notes.append(f"{member} previously failed: {errors[0]}")
    summary.skipped += 1
    return True


def _remember(
    ledger: Ledger,
    key: str,
    meta: dict[str, Any],
    observations: list[Observation],
) -> None:
    ledger.remember(key, meta, observations)


def _artifact_key(run_id: str, attempt: int, artifact_id: str, member: str, *, prefix: str) -> str:
    head = f"artifact:{run_id}:{attempt}:{artifact_id}:{member}"
    if prefix:
        return f"{prefix}:{head}"
    return head


def _file_key(request: LocalRequest, member: str) -> str:
    scope = _local_scope(request, member)
    return f"file:{request.run_id}:{request.attempt}:{scope}:{member}"


def _file_origin(request: LocalRequest, member: str) -> Origin:
    return Origin(
        repo=request.repo,
        run_id=request.run_id,
        attempt=request.attempt,
        attempt_basis="local",
        head_sha=request.head_sha,
        date=request.date,
        job=request.job,
        job_id=request.job_id,
        artifact_id=request.artifact_id,
        artifact_name=request.artifact_name,
        member=member,
        scope=_local_scope(request, member),
    )


def _local_origin(request: LocalRequest, scope_name: str = "") -> Callable[[str], Origin]:
    def origin_for(member: str) -> Origin:
        scope = _local_scope(request, scope_name or member)
        return Origin(
            repo=request.repo,
            run_id=request.run_id,
            attempt=request.attempt,
            attempt_basis="local",
            head_sha=request.head_sha,
            date=request.date,
            job=request.job,
            job_id=request.job_id,
            artifact_id=request.artifact_id or "local",
            artifact_name=request.artifact_name or scope_name,
            member=member,
            scope=scope,
        )

    return origin_for


def _local_scope(request: LocalRequest, member: str) -> str:
    if request.job:
        return "job:" + request.job
    base = request.artifact_name or Path(member).name or "file"
    return "artifact:" + base


def _require_local(request: LocalRequest) -> None:
    if not request.run_id:
        raise ReportError("--run is required when ingesting a path", exit_code=2)
    if request.attempt < 1:
        raise ReportError("--attempt must be >= 1", exit_code=2)
    if parse_day(request.date) is None:
        raise ReportError("--date must be YYYY-MM-DD", exit_code=2)


def _should_download(name: str, *, pattern: re.Pattern[str] | None, all_artifacts: bool) -> bool:
    if _JOURNAL.match(name) and not _ARTIFACT_HINT.search(name):
        return False
    if all_artifacts:
        return True
    if pattern is not None:
        return pattern.search(name) is not None
    return _ARTIFACT_HINT.search(name) is not None


def _compile_regex(pattern: str | None) -> re.Pattern[str] | None:
    if not pattern:
        return None
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ReportError(f"invalid --artifact-regex: {exc}", exit_code=2) from exc


def _attempt_count(payload: dict[str, Any]) -> int | None:
    value = payload.get("run_attempt")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _run_day(payload: dict[str, Any], created: str | None) -> str | None:
    stamp = payload.get("created_at")
    parsed = _timestamp(stamp)
    if parsed is not None:
        return parsed.date().isoformat()
    if isinstance(stamp, str) and parse_day(stamp[:10] or "") is not None:
        return stamp[:10]
    if created and parse_day(created) is not None:
        return created
    return None


def _corpus_created(state: Any, run_id: str) -> str | None:
    runs = state.get("runs") if isinstance(state, dict) else None
    if not isinstance(runs, dict):
        return None
    record = runs.get(run_id)
    created = record.get("created") if isinstance(record, dict) else None
    if isinstance(created, str):
        return created
    return None


def _rerun_ids(state: Any) -> list[tuple[str, str | None]]:
    runs = state.get("runs") if isinstance(state, dict) else None
    if not isinstance(runs, dict):
        return []
    selected: list[tuple[str, str, str | None]] = []
    for run_id, record in runs.items():
        if not isinstance(record, dict):
            continue
        attempts = record.get("attempts")
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 2:
            continue
        created = record.get("created") if isinstance(record.get("created"), str) else None
        selected.append((created or "", str(run_id), created))
    selected.sort()
    return [(run_id, created) for _created_sort, run_id, created in selected]


def _artifact_ref(item: dict[str, Any]) -> ArtifactRef:
    size = item.get("size_in_bytes")
    return ArtifactRef(
        artifact_id=str(item.get("id", "")),
        name=item["name"] if isinstance(item.get("name"), str) else "",
        created_at=_timestamp(item.get("created_at")),
        expired=bool(item.get("expired")),
        size=size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else None,
        run_attempt=_run_attempt_field(item),
    )


def _run_attempt_field(item: dict[str, Any]) -> int | None:
    sources: list[dict[str, Any]] = [item]
    workflow = item.get("workflow_run")
    if isinstance(workflow, dict):
        sources.append(workflow)
    for source in sources:
        value = source.get("run_attempt")
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value >= 1:
            return value
        if isinstance(value, str) and value.isdigit() and int(value) >= 1:
            return int(value)
    return None


def _job_span(item: dict[str, Any], attempt: int) -> JobSpan:
    raw_name = item.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    job_id = item.get("id")
    return JobSpan(
        attempt=attempt,
        job=name,
        job_id="" if job_id is None else str(job_id),
        started=_timestamp(item.get("started_at")),
        completed=_timestamp(item.get("completed_at")),
    )


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _iter_files(root: Path, limit: int) -> Iterator[Path]:
    found = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if any(
            part in _SKIP_DIR or part.startswith(".") for part in path.relative_to(root).parts[:-1]
        ):
            continue
        if path.name.startswith("."):
            continue
        if not is_zip_path(path) and not member_is_candidate(path.name):
            continue
        found += 1
        if found > limit:
            raise ReportError(f"{root} has more than {limit} files", exit_code=2)
        yield path


def _read_file(path: Path, limit: int) -> bytes:
    with path.open("rb") as handle:
        reader = BoundedReader(handle, limit)
        return _read_all(reader)


def _read_member(archive: zipfile.ZipFile, member: str, limit: int) -> bytes:
    with archive.open(member) as handle:
        reader = BoundedReader(cast(BinaryIO, handle), limit)
        return _read_all(reader)


def _read_all(reader: BoundedReader) -> bytes:
    chunks: list[bytes] = []
    while True:
        chunk = reader.read(65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
