"""One read of the corpus, expressed with the models the reports already use.

``dashboard.build_model`` and ``report.build_report`` decide the numbers.
This module does not count flakes a second way. A date filter rebuilds the
report from the occurrences that survived the filter, so a filtered count
is still that report's count. Issue matches are computed only when a local
issues file was loaded; nothing here calls GitHub.

``extraction`` is the dashboard's split between "not extracted yet" and
"no retrievable log". The report's ``classify`` treats a missing ``sig``
key as no-log. Both are kept, because collapsing them is how a failed
fetch once disappeared into the no-log bucket.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..dashboard import DashboardModel, build_model
from ..report import BUCKETS, Report, _quality_warning, build_report
from ..store import migrate
from ..types import Corpus
from .config import ServeConfig
from .errors import HttpError

# The report walks occurrences whose date string is >= this cutoff. The
# weekly markdown uses the same comparison, so the overview week and
# weekly.md cannot disagree.
WEEK_DAYS = 7

_BUCKET_TITLES = dict(BUCKETS)


@dataclass(frozen=True, slots=True)
class FlakeRecord:
    """One corpus flake, with the report's bucket and the dashboard's extraction."""

    job_id: str
    run_id: str
    job: str
    date: str
    oracle: str
    signature: str | None
    signature_id: str | None
    bucket: str
    bucket_title: str
    why: str
    extraction: str
    no_log: bool
    attempts: int | None
    run_created: str | None
    run_corr: bool
    url: str
    model: dict[str, str] | None
    raw: str
    context: str
    confirmed_in_runs: int | None
    source: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RunView:
    run_id: str
    attempts: int | None
    created: str
    corr: bool
    flakes: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Immutable. A request holds one of these and never sees a later reload."""

    token: tuple[object, ...]
    today: dt.date
    state: Corpus
    issues: tuple[dict[str, Any], ...]
    issues_loaded: bool
    dashboard: DashboardModel
    report: Report
    flakes: tuple[FlakeRecord, ...]
    runs: tuple[RunView, ...]


def signature_id(signature: str) -> str:
    """SHA-256 hex of the signature's UTF-8 bytes, as stored on the flake."""
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def family_id(bucket: str, signatures: Sequence[str]) -> str:
    """SHA-256 of the JSON array ``[bucket, *signatures]``.

    The array is the identity. A signature that contains a newline cannot
    collide with a neighbour the way a joined string could.
    """
    raw = json.dumps([bucket, *signatures], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def week_counts(report: Report) -> dict[str, Any]:
    """The weekly header, counted the way ``render_weekly`` counts it.

    The window is ``today`` and the seven days before it, inclusive. A
    no-log flake stays inside its oracle; ``no_log`` is reported as well,
    not instead.
    """
    cutoff = (report.today - dt.timedelta(days=WEEK_DAYS)).isoformat()
    groups: dict[str | None, list[Any]] = {}
    kind: dict[str | None, str] = {}
    for bucket in report.buckets:
        for row in bucket.rows:
            chosen = [item for item in row.occurrences if item.date >= cutoff]
            if not chosen:
                continue
            groups.setdefault(row.signature, []).extend(chosen)
            kind.setdefault(row.signature, bucket.key)
    total = sum(len(items) for items in groups.values())
    rerun = sum(1 for items in groups.values() for item in items if item.oracle == "rerun")
    corroborated = sum(
        1 for items in groups.values() for item in items if item.oracle == "corroborated"
    )
    no_log = sum(len(items) for sig, items in groups.items() if kind.get(sig) == "no-log")
    signatures = sum(1 for sig in groups if sig)
    return {
        "start": cutoff,
        "end": report.today.isoformat(),
        "flakes": total,
        "rerun": rerun,
        "corroborated": corroborated,
        "no_log": no_log,
        "signatures": signatures,
        "warning": _quality_warning(no_log, total),
    }


def build_snapshot(
    state: Corpus,
    today: dt.date,
    issues: Sequence[Mapping[str, Any]],
    token: tuple[object, ...],
    *,
    issues_loaded: bool,
) -> Snapshot:
    """Pure. ``state`` is migrated and not modified."""
    corpus = migrate(state)
    issue_list = [dict(item) for item in issues]
    dashboard = build_model(corpus, today=today)
    report = build_report(corpus, issue_list, today)
    flakes = _records(corpus, report)
    counts: dict[str, int] = {}
    for flake in flakes:
        counts[flake.run_id] = counts.get(flake.run_id, 0) + 1
    runs = tuple(
        _run_view(run_id, record, counts.get(run_id, 0))
        for run_id, record in corpus["runs"].items()
    )
    return Snapshot(
        token=token,
        today=today,
        state=corpus,
        issues=tuple(issue_list),
        issues_loaded=issues_loaded,
        dashboard=dashboard,
        report=report,
        flakes=flakes,
        runs=runs,
    )


def filtered_report(snapshot: Snapshot, flakes: Sequence[FlakeRecord]) -> Report:
    """The same ``build_report`` the unfiltered page uses, on fewer flakes.

    Counts, buckets, and families then describe the filter. The full
    snapshot's report stays the page with no filter.
    """
    state: dict[str, Any] = dict(snapshot.state)
    state["flakes"] = [dict(item.source) for item in flakes]
    return build_report(migrate(state), list(snapshot.issues), snapshot.today)


class Library:
    """Reload the corpus when its file changes. Reads stay lock-stepped.

    A request keeps the ``Snapshot`` it was given. The next request sees a
    replacement if the corpus or the issues file changed. A read error
    leaves the previous snapshot in place and fails that request, so a
    half-written corpus does not wipe the server.
    """

    def __init__(self, config: ServeConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._token: tuple[object, ...] | None = None
        self._snapshot: Snapshot | None = None
        self._filtered: dict[tuple[object, ...], Report] = {}

    def snapshot(self) -> Snapshot:
        token = _input_token(self._config)
        with self._lock:
            if self._snapshot is not None and token == self._token:
                return self._snapshot
            try:
                state = self._config.load_state()
                issues = _load_issues(self._config.issues_path)
                built = build_snapshot(
                    state,
                    self._config.today,
                    issues,
                    token,
                    issues_loaded=self._config.issues_path is not None,
                )
            except HttpError:
                raise
            except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
                raise HttpError(500, "corpus", f"could not read the corpus: {exc}") from exc
            self._snapshot = built
            self._token = token
            self._filtered.clear()
            return built

    def report_for(self, flakes: Sequence[FlakeRecord] | None) -> Report:
        """``None`` is the cached full report. A sequence is rebuilt and cached."""
        current = self.snapshot()
        if flakes is None:
            return current.report
        key = (current.token, tuple((item.run_id, item.job_id) for item in flakes))
        with self._lock:
            cached = self._filtered.get(key)
            if cached is not None:
                return cached
            built = filtered_report(current, flakes)
            if len(self._filtered) >= 32:
                self._filtered.clear()
            self._filtered[key] = built
            return built


def find_flakes(
    snapshot: Snapshot,
    *,
    job_id: str,
    run_id: str | None = None,
) -> FlakeRecord:
    """One flake. Two runs sharing a job id is a 409, not a silent pick."""
    matches = [
        item
        for item in snapshot.flakes
        if item.job_id == job_id and (run_id is None or item.run_id == run_id)
    ]
    if not matches:
        raise HttpError(404, "not_found", "no flake with that id")
    if len(matches) > 1:
        raise HttpError(
            409,
            "ambiguous",
            "that job id is in more than one run",
            details={"run_ids": [item.run_id for item in matches]},
        )
    return matches[0]


def _records(state: Corpus, report: Report) -> tuple[FlakeRecord, ...]:
    index: dict[tuple[str, str], Mapping[str, Any]] = {}
    for flake in state["flakes"]:
        index[(str(flake["run_id"]), str(flake["job_id"]))] = flake
    records: list[FlakeRecord] = []
    for bucket in report.buckets:
        title = _BUCKET_TITLES.get(bucket.key, bucket.title)
        for row in bucket.rows:
            for occurrence in row.occurrences:
                source = index.get((occurrence.run_id, occurrence.job_id))
                if source is None:
                    continue
                raw = source.get("raw")
                raw_text = raw if isinstance(raw, str) else ""
                records.append(
                    _record(
                        source,
                        state,
                        bucket=bucket.key,
                        bucket_title=title,
                        why=_why(row.signature, raw_text),
                        url=occurrence.url,
                    )
                )
    return tuple(records)


def _record(
    source: Mapping[str, Any],
    state: Corpus,
    *,
    bucket: str,
    bucket_title: str,
    why: str,
    url: str,
) -> FlakeRecord:
    job_id = str(source["job_id"])
    run_id = str(source["run_id"])
    run = state["runs"].get(run_id)
    attempts: int | None = None
    created = ""
    corr = False
    if isinstance(run, Mapping):
        raw_attempts = run.get("attempts")
        if isinstance(raw_attempts, int) and not isinstance(raw_attempts, bool):
            attempts = raw_attempts
        raw_created = run.get("created")
        created = raw_created if isinstance(raw_created, str) else ""
        corr = bool(run.get("corr"))
    sig = source.get("sig")
    signature = sig if isinstance(sig, str) else None
    # "" is a log with no marker. None is no log. Only None has no id.
    sig_id = signature_id(signature) if signature is not None else None
    raw = source.get("raw")
    context = source.get("context")
    confirmed = source.get("confirmed_in_runs")
    return FlakeRecord(
        job_id=job_id,
        run_id=run_id,
        job=str(source.get("job") or ""),
        date=str(source.get("date") or ""),
        oracle=_oracle(source),
        signature=signature,
        signature_id=sig_id,
        bucket=bucket,
        bucket_title=bucket_title,
        why=why,
        extraction=_extraction(source),
        no_log=bool(source.get("no_log")),
        attempts=attempts,
        run_created=created,
        run_corr=corr,
        url=url,
        model=_model(source.get("model")),
        raw=raw if isinstance(raw, str) else "",
        context=context if isinstance(context, str) else "",
        confirmed_in_runs=confirmed if isinstance(confirmed, int) and confirmed >= 0 else None,
        source=source,
    )


def _why(signature: str | None, raw: str) -> str:
    from ..classify import classify

    _bucket, why = classify(signature, raw)
    return why


def _oracle(source: Mapping[str, Any]) -> str:
    text = source.get("oracle")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return "rerun"


def _extraction(source: Mapping[str, Any]) -> str:
    """The dashboard rule: a missing key is not a null signature.

    ``dashboard._bucket_of`` returns ``pending`` when ``sig`` was never
    written and ``no-log`` when it was written as null. A fetch that failed
    before extract is the first; a log that is gone is the second.
    """
    if "sig" not in source:
        return "pending"
    if source.get("sig") is None:
        return "no-log"
    return "extracted"


def _model(value: object) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    out: dict[str, str] = {}
    for key in ("cause", "confidence", "deciding_line", "note", "model"):
        item = value.get(key)
        if isinstance(item, str) and item:
            out[key] = item
    if "cause" not in out:
        return None
    return out


def _run_view(run_id: str, record: Mapping[str, Any], flakes: int) -> RunView:
    raw_attempts = record.get("attempts")
    attempts = (
        raw_attempts
        if isinstance(raw_attempts, int) and not isinstance(raw_attempts, bool)
        else None
    )
    created = record.get("created")
    return RunView(
        run_id=str(run_id),
        attempts=attempts,
        created=created if isinstance(created, str) else "",
        corr=bool(record.get("corr")),
        flakes=flakes,
    )


def _input_token(config: ServeConfig) -> tuple[object, ...]:
    return (_file_token(_corpus_path()), _file_token(config.issues_path))


def _corpus_path() -> Path:
    from ..paths import corpus_path

    return corpus_path()


def _file_token(path: Path | None) -> tuple[object, ...]:
    if path is None or not path.is_file():
        return ("missing",)
    info = path.stat()
    return (str(path), info.st_mtime_ns, info.st_size, info.st_ino)


def _load_issues(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HttpError(500, "issues", f"could not read the issues file: {exc}") from exc
    if not isinstance(data, list):
        raise HttpError(500, "issues", "issues file must be a JSON list")
    issues: list[dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise HttpError(500, "issues", f"issues[{index}] is not an object")
        number = item.get("number")
        title = item.get("title")
        body = item.get("body", "")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise HttpError(500, "issues", f"issues[{index}].number must be a positive integer")
        if not isinstance(title, str) or not isinstance(body, str):
            raise HttpError(500, "issues", f"issues[{index}] title and body must be strings")
        issues.append({"number": number, "title": title, "body": body})
    return issues
