"""JSON objects for the routes. Built from the snapshot, not a second corpus.

List counts are the occurrences that matched the filter. With no filter
they are the report's counts. ``since`` / ``until`` narrow those
occurrences before ``build_report`` runs again, so families and buckets
describe the same set as the rows.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from .. import __version__
from ..propose import Draft, build_drafts
from ..quarantine import (
    DEFAULT_LIMIT,
    DEFAULT_MIN_COUNT,
    DEFAULT_MIN_RATE,
    DEFAULT_QUIET_DAYS,
    DEFAULT_TTL_DAYS,
    KNOWN_BUCKETS,
    Entry,
    QuarantineError,
    audit,
    build,
    parse_toml,
)
from ..report import Family, IssueRef, ModelNote, Report, Row
from ..trend import (
    DEFAULT_HISTORY,
    DEFAULT_THRESHOLDS,
    DEFAULT_WINDOW_DAYS,
    Thresholds,
    to_dict,
    trends,
)
from .catalog import (
    FlakeRecord,
    Library,
    RunView,
    Snapshot,
    family_id,
    find_flakes,
    signature_id,
    week_counts,
)
from .config import ServeConfig
from .diffs import DiffView, attempt_diff
from .errors import HttpError
from .query import Listing, QueryError, link_header, page_window, require_float, require_int

_CONTEXT_LIMIT = 4000
_RAW_LIMIT = 2000

FLAKE_SORTS: dict[str, bool] = {
    "date": True,
    "job_id": True,
    "run_id": True,
    "job": False,
    "bucket": False,
    "oracle": False,
    "signature": False,
}
SIGNATURE_SORTS: dict[str, bool] = {
    "count": True,
    "signature": False,
    "bucket": False,
    "first": False,
    "last": True,
}
JOB_SORTS: dict[str, bool] = {
    "flakes": True,
    "name": False,
    "first": False,
    "last": True,
}
RUN_SORTS: dict[str, bool] = {
    "created": True,
    "run_id": True,
    "attempts": True,
    "flakes": True,
}
FAMILY_SORTS: dict[str, bool] = {
    "flakes": True,
    "bucket": False,
    "signatures": True,
}
TREND_SORTS: dict[str, bool] = {
    "status": False,
    "recent": True,
    "total": True,
    "signature": False,
    "last_seen": True,
}
DIFF_SORTS: dict[str, bool] = {"date": True, "job_id": True, "job": False}
PROPOSAL_SORTS: dict[str, bool] = {"total": True, "issue": False}
QUARANTINE_SORTS: dict[str, bool] = {
    "rate": True,
    "count": True,
    "signature": False,
    "expires": False,
}


def summary_payload(snapshot: Snapshot) -> dict[str, Any]:
    """Dashboard numbers, plus the known-flakes header and the weekly window."""
    model = snapshot.dashboard
    report = snapshot.report
    return {
        "repo": model.repo,
        "workflow": model.workflow,
        "generated": model.generated,
        "read_only": True,
        "window": {"start": model.window_start, "end": model.window_end},
        "runs": model.runs,
        "reruns": model.reruns,
        "flakes": model.flakes,
        "with_signature": model.with_signature,
        "signatures": model.signatures,
        "rerun_confirmed": model.rerun_confirmed,
        "corroborated": model.corroborated,
        "other_oracle": model.other_oracle,
        "pending": model.pending,
        "undated": model.undated,
        "summary": [{"label": item.label, "value": item.value} for item in model.summary],
        "buckets": [
            {
                "key": item.key,
                "label": item.label,
                "flakes": item.flakes,
                "signatures": item.signatures,
                "share": round(item.share, 2),
            }
            for item in model.buckets
        ],
        "daily": [{"date": day, "flakes": count} for day, count in model.daily],
        "caption": model.caption,
        "warning": report.warning,
        "week": week_counts(report),
        "report": {
            "flakes": report.flake_count,
            "with_signature": report.with_signature,
            "signatures": report.signature_count,
            "no_marker": report.no_marker,
            "no_log": report.no_log,
            "rerun": report.rerun,
            "corroborated": report.corroborated,
            "runs_rerun": report.runs_rerun,
            "run_from": report.run_from,
            "run_to": report.run_to,
        },
    }


def health_payload(snapshot: Snapshot) -> dict[str, Any]:
    model = snapshot.dashboard
    return {
        "status": "ok",
        "version": __version__,
        "read_only": True,
        "today": snapshot.today.isoformat(),
        "repo": model.repo,
        "workflow": model.workflow,
        "flakes": model.flakes,
        "runs": model.runs,
    }


def flake_page(library: Library, listing: Listing) -> dict[str, Any]:
    snapshot = library.snapshot()
    chosen = _matching_flakes(snapshot, listing)
    ordered = _order(
        list(chosen),
        listing,
        primary=_flake_key(listing.sort),
        secondary=lambda item: (item.job_id, item.run_id),
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    items = [flake_payload(item, detail=False) for item in ordered[start:stop]]
    return _listed(items, total, listing)


def flake_detail(snapshot: Snapshot, *, job_id: str, run_id: str | None) -> dict[str, Any]:
    return flake_payload(find_flakes(snapshot, job_id=job_id, run_id=run_id), detail=True)


def flake_payload(item: FlakeRecord, *, detail: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "job_id": item.job_id,
        "run_id": item.run_id,
        "job": item.job,
        "date": item.date,
        "oracle": item.oracle,
        "signature": item.signature,
        "signature_id": item.signature_id,
        "bucket": item.bucket,
        "bucket_title": item.bucket_title,
        "why": item.why,
        "extraction": item.extraction,
        "no_log": item.no_log,
        "attempts": item.attempts,
        "run_created": item.run_created,
        "url": item.url,
        "model": _public_model(item.model, detail=detail),
    }
    if item.confirmed_in_runs is not None:
        body["confirmed_in_runs"] = item.confirmed_in_runs
    if detail:
        raw, raw_cut = _clip(item.raw, _RAW_LIMIT)
        context, context_cut = _clip(item.context, _CONTEXT_LIMIT)
        body["raw"] = raw
        body["raw_truncated"] = raw_cut
        body["context"] = context
        body["context_truncated"] = context_cut
    return body


def signature_page(library: Library, listing: Listing) -> dict[str, Any]:
    report = _report(library, listing)
    pairs = [(bucket.key, bucket.title, row) for bucket in report.buckets for row in bucket.rows]
    ordered = _order(pairs, listing, primary=_sig_key(listing.sort), secondary=_sig_tie)
    total = len(ordered)
    start, stop = page_window(total, listing)
    items = [
        _row_payload(report, row, detail=False, bucket_key=key, bucket_title=title)
        for key, title, row in ordered[start:stop]
    ]
    return _listed(items, total, listing)


def signature_detail(snapshot: Snapshot, sig_id: str, listing: Listing) -> dict[str, Any]:
    found = _row_by_id(snapshot.report, sig_id)
    if found is None:
        raise HttpError(404, "not_found", "no signature with that id")
    _bucket, row = found
    body = _row_payload(snapshot.report, row, detail=True)
    occurrences = list(row.occurrences)
    total = len(occurrences)
    start, stop = page_window(total, listing)
    body["occurrence_total"] = total
    body["occurrences"] = [_occurrence_payload(item) for item in occurrences[start:stop]]
    body["limit"] = listing.limit
    body["offset"] = listing.offset
    return body


def family_page(library: Library, listing: Listing) -> dict[str, Any]:
    # ``q`` searches the family text. Date and bucket filters still narrow
    # the occurrences the families are built from.
    report = _report(library, replace(listing, q=""))
    families = _families(report)
    if listing.q:
        needle = listing.q.casefold()
        families = [item for item in families if needle in item["text"]]
    ordered = _order(
        families,
        listing,
        primary=_family_key(listing.sort),
        secondary=lambda item: item["id"],
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    items = [_family_public(item) for item in ordered[start:stop]]
    return _listed(items, total, listing)


def family_detail(snapshot: Snapshot, fam_id: str) -> dict[str, Any]:
    for item in _families(snapshot.report):
        if item["id"] == fam_id:
            return _family_public(item, full=True)
    raise HttpError(404, "not_found", "no family with that id")


def job_page(library: Library, listing: Listing) -> dict[str, Any]:
    snapshot = library.snapshot()
    flakes = _matching_flakes(snapshot, listing)
    grouped: dict[str, list[FlakeRecord]] = {}
    for item in flakes:
        grouped.setdefault(item.job, []).append(item)
    rows = [_job_row(name, members) for name, members in grouped.items()]
    ordered = _order(
        rows, listing, primary=_job_key(listing.sort), secondary=lambda row: row["name"]
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    return _listed(ordered[start:stop], total, listing)


def run_page(snapshot: Snapshot, listing: Listing) -> dict[str, Any]:
    rows = list(snapshot.runs)
    rows = [item for item in rows if _run_matches(item, listing)]
    ordered = _order(
        rows,
        listing,
        primary=_run_key(listing.sort),
        secondary=lambda item: item.run_id,
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    items = [_run_payload(item) for item in ordered[start:stop]]
    return _listed(items, total, listing)


def run_detail(snapshot: Snapshot, run_id: str, listing: Listing) -> dict[str, Any]:
    view = next((item for item in snapshot.runs if item.run_id == run_id), None)
    if view is None:
        raise HttpError(404, "not_found", "no run with that id")
    flakes = [item for item in snapshot.flakes if item.run_id == run_id]
    flakes = _order(
        flakes,
        listing,
        primary=_flake_key("date"),
        secondary=lambda item: item.job_id,
    )
    total = len(flakes)
    start, stop = page_window(total, listing)
    body = _run_payload(view)
    body["total"] = total
    body["limit"] = listing.limit
    body["offset"] = listing.offset
    body["items"] = [flake_payload(item, detail=False) for item in flakes[start:stop]]
    return body


def trend_payload(
    snapshot: Snapshot, params: Mapping[str, str], listing: Listing
) -> dict[str, Any]:
    window_days = require_int(params, "window", default=DEFAULT_WINDOW_DAYS, lower=1, upper=366)
    history = require_int(params, "history", default=DEFAULT_HISTORY, lower=2, upper=52)
    try:
        thresholds = Thresholds(
            new_min=require_int(
                params, "new_min", default=DEFAULT_THRESHOLDS.new_min, lower=1, upper=10_000
            ),
            rise_ratio=require_float(
                params,
                "rise_ratio",
                default=DEFAULT_THRESHOLDS.rise_ratio,
                lower=0.000001,
                upper=1_000_000,
            ),
            rise_min=require_int(
                params, "rise_min", default=DEFAULT_THRESHOLDS.rise_min, lower=1, upper=10_000
            ),
            quiet_min=require_int(
                params, "quiet_min", default=DEFAULT_THRESHOLDS.quiet_min, lower=1, upper=10_000
            ),
        )
        report = trends(
            snapshot.state,
            snapshot.today,
            window_days=window_days,
            history=history,
            thresholds=thresholds,
        )
    except (TypeError, ValueError) as exc:
        raise QueryError(str(exc)) from exc
    body = to_dict(report)
    rows = list(body["signatures"])
    status = params.get("status")
    if status is not None:
        known = set(body["counts"])
        if status not in known:
            raise QueryError(f"status must be one of {', '.join(sorted(known))}")
        rows = [row for row in rows if row["status"] == status]
    if listing.q:
        needle = listing.q.casefold()
        rows = [row for row in rows if needle in str(row["signature"]).casefold()]
    # ``to_dict`` already ordered the classes. Re-sort only when asked.
    if "sort" in params or "order" in params:
        rows = _order(
            rows, listing, primary=_trend_key(listing.sort), secondary=lambda row: row["signature"]
        )
    total = len(rows)
    start, stop = page_window(total, listing)
    body["matched"] = total
    body["limit"] = listing.limit
    body["offset"] = listing.offset
    body["signatures"] = rows[start:stop]
    return body


def quarantine_payload(
    snapshot: Snapshot,
    config: ServeConfig,
    params: Mapping[str, str],
    listing: Listing,
) -> dict[str, Any]:
    """Suggestion from ``quarantine.build``, and the audit of the configured file.

    Audit findings are the whole file. Paginating them would let a stale row
    sit on a page the operator did not open.
    """
    if "window" in params and "since" in params:
        raise QueryError("pass either window or since, not both")
    suggestion = _suggestion(snapshot, params, listing)
    return {
        "today": snapshot.today.isoformat(),
        "read_only": True,
        "suggestion": suggestion,
        "audit": _audit(snapshot, config, params.get("quiet_days")),
    }


def diff_page(snapshot: Snapshot, config: ServeConfig, listing: Listing) -> dict[str, Any]:
    flakes = _matching_flakes(snapshot, listing)
    rows = [_diff_row(config, item, read=False) for item in flakes]
    if "available" in listing.flags:
        want = listing.flags["available"]
        rows = [row for row in rows if row["available"] is want]
    ordered = _order(
        rows,
        listing,
        primary=_diff_key(listing.sort),
        secondary=lambda row: (row["job_id"], row["run_id"]),
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    return _listed(ordered[start:stop], total, listing)


def diff_detail(
    snapshot: Snapshot,
    config: ServeConfig,
    *,
    job_id: str,
    run_id: str | None,
    max_lines: int,
    window: int,
) -> dict[str, Any]:
    item = find_flakes(snapshot, job_id=job_id, run_id=run_id)
    return _diff_row(config, item, read=True, max_lines=max_lines, window=window)


def proposal_payload(
    snapshot: Snapshot, params: Mapping[str, str], listing: Listing
) -> dict[str, Any]:
    minimum = require_int(params, "min_count", default=3, lower=1, upper=10_000)
    if not snapshot.issues_loaded:
        return {
            "min_count": minimum,
            "issues_loaded": False,
            "reason": "no local issues file; this server does not call GitHub",
            "total": 0,
            "limit": listing.limit,
            "offset": listing.offset,
            "items": [],
        }
    drafts = list(build_drafts(snapshot.report, min_count=minimum))
    if "needs_check" in listing.flags:
        want = listing.flags["needs_check"]
        drafts = [draft for draft in drafts if draft.needs_human is want]
    if listing.q:
        needle = listing.q.casefold()
        drafts = [draft for draft in drafts if _draft_matches(draft, needle)]
    ordered = _order(
        drafts,
        listing,
        primary=_proposal_key(listing.sort),
        secondary=lambda draft: draft.issue,
    )
    total = len(ordered)
    start, stop = page_window(total, listing)
    return {
        "min_count": minimum,
        "issues_loaded": True,
        "reason": None,
        "total": total,
        "limit": listing.limit,
        "offset": listing.offset,
        "items": [_draft_payload(draft) for draft in ordered[start:stop]],
    }


def page_links(path: str, listing: Listing, total: int) -> str | None:
    return link_header(path, listing, total)


def _report(library: Library, listing: Listing) -> Report:
    snapshot = library.snapshot()
    if not _narrows_flakes(listing):
        return snapshot.report
    return library.report_for(_matching_flakes(snapshot, listing))


def _narrows_flakes(listing: Listing) -> bool:
    """Filters that change which occurrences a rebuilt report contains.

    ``available`` is a property of local log files, not of the corpus, so it
    does not rebuild the report.
    """
    exact = {key: value for key, value in listing.exact.items() if key != "bucket"}
    flags = {key: value for key, value in listing.flags.items() if key != "available"}
    return bool(
        listing.q or listing.since or listing.until or exact or flags or "bucket" in listing.exact
    )


def _matching_flakes(snapshot: Snapshot, listing: Listing) -> tuple[FlakeRecord, ...]:
    if not _narrows_flakes(listing):
        return snapshot.flakes
    needle = listing.q.casefold()
    return tuple(item for item in snapshot.flakes if _flake_matches(item, listing, needle))


def _flake_matches(item: FlakeRecord, listing: Listing, needle: str) -> bool:
    if listing.since and (not item.date or item.date < listing.since):
        return False
    if listing.until and (not item.date or item.date > listing.until):
        return False
    bucket = listing.exact.get("bucket")
    if bucket is not None and not _bucket_is(item, bucket):
        return False
    for field, value in listing.exact.items():
        if field == "bucket":
            continue
        if _flake_field(item, field) != value:
            return False
    if "no_log" in listing.flags and _is_no_log(item) is not listing.flags["no_log"]:
        return False
    return needle == "" or needle in _flake_haystack(item)


def _bucket_is(item: FlakeRecord, bucket: str) -> bool:
    if bucket == "pending":
        return item.extraction == "pending"
    return item.bucket == bucket


def _is_no_log(item: FlakeRecord) -> bool:
    return item.no_log or item.bucket == "no-log" or item.extraction == "no-log"


def _flake_field(item: FlakeRecord, field: str) -> str:
    if field == "oracle":
        return item.oracle
    if field == "job":
        return item.job
    if field == "job_id":
        return item.job_id
    if field == "run_id":
        return item.run_id
    if field == "signature":
        return item.signature or ""
    if field == "extraction":
        return item.extraction
    return ""


def _flake_haystack(item: FlakeRecord) -> str:
    parts = (
        item.signature or "",
        item.job,
        item.job_id,
        item.run_id,
        item.bucket,
        item.why,
        item.oracle,
    )
    return "\n".join(parts).casefold()


def _row_by_id(report: Report, sig_id: str) -> tuple[str, Row] | None:
    for bucket in report.buckets:
        for row in bucket.rows:
            if row.signature is not None and signature_id(row.signature) == sig_id:
                return bucket.key, row
    return None


def _row_payload(
    report: Report,
    row: Row,
    *,
    detail: bool,
    bucket_key: str | None = None,
    bucket_title: str | None = None,
) -> dict[str, Any]:
    if bucket_key is None or bucket_title is None:
        bucket_key = ""
        bucket_title = ""
        for bucket in report.buckets:
            if any(candidate is row for candidate in bucket.rows):
                bucket_key = bucket.key
                bucket_title = bucket.title
                break
    body: dict[str, Any] = {
        "id": signature_id(row.signature) if row.signature is not None else None,
        "signature": row.signature,
        "bucket": bucket_key,
        "bucket_title": bucket_title,
        "count": row.count,
        "rerun": row.rerun,
        "corroborated": row.corroborated,
        "window": {"start": row.start, "end": row.end},
        "jobs": list(row.jobs),
        "issue": _issue_payload(row.issue),
        "model": _note_payload(row.model),
    }
    if detail:
        body["occurrences"] = [_occurrence_payload(item) for item in row.occurrences]
    return body


def _occurrence_payload(item: Any) -> dict[str, str]:
    return {
        "run_id": item.run_id,
        "job_id": item.job_id,
        "job": item.job,
        "date": item.date,
        "oracle": item.oracle,
        "url": item.url,
    }


def _families(report: Report) -> list[dict[str, Any]]:
    counts = {
        row.signature: row.count
        for bucket in report.buckets
        for row in bucket.rows
        if row.signature is not None
    }
    found: list[dict[str, Any]] = []
    for bucket in report.buckets:
        for family in bucket.families:
            found.append(_family_row(bucket.key, bucket.title, family, counts))
    return found


def _family_row(
    bucket: str,
    title: str,
    family: Family,
    counts: Mapping[str, int],
) -> dict[str, Any]:
    members = [
        {
            "id": signature_id(sig),
            "signature": sig,
            "count": counts.get(sig, 0),
        }
        for sig in family.signatures
    ]
    text = "\n".join(sig for sig in family.signatures)
    return {
        "id": family_id(bucket, family.signatures),
        "bucket": bucket,
        "bucket_title": title,
        "flakes": family.total,
        "signatures": members,
        "size": len(family.signatures),
        "text": text,
    }


def _family_public(item: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    body = {
        "id": item["id"],
        "bucket": item["bucket"],
        "bucket_title": item["bucket_title"],
        "flakes": item["flakes"],
        "size": item["size"],
        "signatures": item["signatures"] if full else item["signatures"][:8],
    }
    if not full and item["size"] > 8:
        body["signatures_truncated"] = True
    return body


def _job_row(name: str, members: Sequence[FlakeRecord]) -> dict[str, Any]:
    dates = sorted(item.date for item in members if item.date)
    buckets: dict[str, int] = {}
    for item in members:
        buckets[item.bucket] = buckets.get(item.bucket, 0) + 1
    signatures = {item.signature_id for item in members if item.signature_id}
    return {
        "name": name,
        "flakes": len(members),
        "signatures": len(signatures),
        "first_seen": dates[0] if dates else "",
        "last_seen": dates[-1] if dates else "",
        "buckets": buckets,
        "job_ids": [item.job_id for item in sorted(members, key=lambda item: item.date)],
    }


def _run_payload(item: RunView) -> dict[str, Any]:
    return {
        "run_id": item.run_id,
        "attempts": item.attempts,
        "created": item.created,
        "corr": item.corr,
        "rerun": item.attempts is not None and item.attempts > 1,
        "flakes": item.flakes,
    }


def _run_matches(item: RunView, listing: Listing) -> bool:
    if listing.since and (not item.created or item.created < listing.since):
        return False
    if listing.until and (not item.created or item.created > listing.until):
        return False
    if "rerun" in listing.flags:
        is_rerun = item.attempts is not None and item.attempts > 1
        if is_rerun is not listing.flags["rerun"]:
            return False
    if "corr" in listing.flags and item.corr is not listing.flags["corr"]:
        return False
    folded = listing.q.casefold()
    return folded == "" or folded in item.run_id.casefold()


def _suggestion(
    snapshot: Snapshot,
    params: Mapping[str, str],
    listing: Listing,
) -> dict[str, Any]:
    since = _day(params.get("since"), "since")
    until = _day(params.get("until"), "until")
    window = (
        require_int(params, "window", default=1, lower=1, upper=3660)
        if "window" in params
        else None
    )
    quiet = params.get("quiet_days")
    quiet_days = (
        require_int(params, "quiet_days", default=DEFAULT_QUIET_DAYS, lower=1, upper=3650)
        if quiet is not None
        else DEFAULT_QUIET_DAYS
    )
    cap = require_int(params, "max", default=DEFAULT_LIMIT, lower=0, upper=10_000)
    try:
        document = build(
            snapshot.state,
            today=snapshot.today,
            issues=list(snapshot.issues),
            since=since,
            until=until,
            window_days=window,
            min_count=require_int(
                params, "min_count", default=DEFAULT_MIN_COUNT, lower=1, upper=10_000
            ),
            min_rate=require_float(params, "min_rate", default=DEFAULT_MIN_RATE, lower=0, upper=1),
            ttl_days=require_int(params, "ttl", default=DEFAULT_TTL_DAYS, lower=1, upper=3650),
            quiet_days=quiet_days,
            limit=cap,
            buckets=_buckets(params),
        )
    except QuarantineError as exc:
        return {"available": False, "error": str(exc), "total": 0, "entries": []}
    entries = list(document.entries)
    if listing.q:
        needle = listing.q.casefold()
        entries = [entry for entry in entries if needle in entry.signature.casefold()]
    entries = _order(
        entries,
        listing,
        primary=_entry_key(listing.sort),
        secondary=lambda entry: entry.signature,
    )
    total = len(entries)
    start, stop = page_window(total, listing)
    return {
        "available": True,
        "version": document.version,
        "generated": document.generated.isoformat(),
        "repo": document.repo,
        "workflow": document.workflow,
        "window": {
            "start": document.window_start.isoformat(),
            "end": document.window_end.isoformat(),
        },
        "runs": document.runs,
        "min_count": document.min_count,
        "min_rate": document.min_rate,
        "ttl_days": document.ttl_days,
        "quiet_days": document.quiet_days,
        "max": document.limit,
        "buckets": list(document.buckets),
        "total": total,
        "limit": listing.limit,
        "offset": listing.offset,
        "entries": [_entry_payload(entry) for entry in entries[start:stop]],
    }


def _audit(snapshot: Snapshot, config: ServeConfig, quiet_raw: str | None) -> dict[str, Any]:
    path = config.quarantine_path
    if path is None:
        return {
            "loaded": False,
            "reason": "no quarantine file was configured",
            "findings": [],
        }
    quiet_days = None
    if quiet_raw is not None:
        quiet_days = require_int(
            {"quiet_days": quiet_raw},
            "quiet_days",
            default=DEFAULT_QUIET_DAYS,
            lower=1,
            upper=3650,
        )
    try:
        document = parse_toml(path.read_text(encoding="utf-8"))
        result = audit(document, snapshot.state, today=snapshot.today, quiet_days=quiet_days)
    except (OSError, UnicodeError, QuarantineError) as exc:
        return {"loaded": False, "name": path.name, "error": str(exc), "findings": []}
    return {
        "loaded": True,
        "name": path.name,
        "ok": result.ok,
        "stale": result.stale,
        "entries": len(result.findings),
        "horizon": None if result.horizon is None else result.horizon.isoformat(),
        "quiet_days": result.quiet_days,
        "today": result.today.isoformat(),
        "findings": [
            {
                "signature": finding.signature,
                "signature_id": signature_id(finding.signature),
                "expired": finding.expired,
                "quiet": finding.quiet,
                "stale": finding.stale,
                "line": finding.line,
            }
            for finding in result.findings
        ],
    }


def _buckets(params: Mapping[str, str]) -> frozenset[str] | None:
    raw = params.get("buckets")
    if raw is None:
        return None
    names = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not names:
        raise QueryError("buckets must name at least one bucket")
    unknown = [name for name in names if name not in KNOWN_BUCKETS]
    if unknown:
        known = ", ".join(sorted(KNOWN_BUCKETS))
        raise QueryError(f"unknown bucket {unknown[0]}; known buckets are {known}")
    return frozenset(names)


def _day(raw: str | None, name: str) -> dt.date | None:
    if raw is None:
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise QueryError(f"{name} must be YYYY-MM-DD") from exc


def _entry_payload(entry: Entry) -> dict[str, Any]:
    return {
        "signature": entry.signature,
        "signature_id": signature_id(entry.signature),
        "expires": entry.expires.isoformat(),
        "reason": entry.reason,
        "bucket": entry.bucket,
        "count": entry.count,
        "rate": entry.rate,
        "first_seen": entry.first_seen.isoformat(),
        "last_seen": entry.last_seen.isoformat(),
        "jobs": list(entry.jobs),
        "issue": entry.issue,
        "issue_url": entry.issue_url,
        "issue_title": entry.issue_title,
        "issue_basis": entry.issue_basis,
        "issue_needs_check": entry.issue_needs_check,
    }


def _diff_row(
    config: ServeConfig,
    item: FlakeRecord,
    *,
    read: bool,
    max_lines: int = 40,
    window: int = 400,
) -> dict[str, Any]:
    view = attempt_diff(
        config.logs_path,
        job_id=item.job_id,
        oracle=item.oracle,
        max_lines=max_lines,
        window=window,
        read=read,
    )
    return _diff_payload(
        item, view, max_lines=max_lines if read else None, window=window if read else None
    )


def _diff_payload(
    item: FlakeRecord,
    view: DiffView,
    *,
    max_lines: int | None,
    window: int | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "job_id": item.job_id,
        "run_id": item.run_id,
        "job": item.job,
        "date": item.date,
        "oracle": item.oracle,
        "signature": item.signature,
        "signature_id": item.signature_id,
        "available": view.available,
        "reason": view.reason,
        "lines": list(view.lines),
        "line_count": len(view.lines),
        "line_truncated": view.line_truncated,
        "fail_bytes": view.fail_bytes,
        "pass_bytes": view.pass_bytes,
        "truncated": view.truncated,
    }
    if max_lines is not None:
        body["max_lines"] = max_lines
        body["window"] = window
    return body


def _draft_payload(draft: Draft) -> dict[str, Any]:
    return {
        "issue": draft.issue,
        "needs_check": draft.needs_human,
        "rerun": draft.rerun,
        "corroborated": draft.corroborated,
        "total": draft.rerun + draft.corroborated,
        "window": {"start": draft.start, "end": draft.end},
        "signatures": [
            {
                "signature": item.signature,
                "signature_id": signature_id(item.signature) if item.signature else None,
                "rerun": item.rerun,
                "corroborated": item.corroborated,
                "basis": item.basis,
                "needs_check": item.needs_human,
                "links": list(item.links),
            }
            for item in draft.signatures
        ],
    }


def _draft_matches(draft: Draft, needle: str) -> bool:
    if needle in str(draft.issue):
        return True
    return any(needle in item.signature.casefold() for item in draft.signatures)


def _issue_payload(issue: IssueRef | None) -> dict[str, Any] | None:
    if issue is None:
        return None
    return {
        "number": issue.number,
        "title": issue.title,
        "basis": issue.basis,
        "needs_check": issue.needs_human,
    }


def _note_payload(note: ModelNote | None) -> dict[str, str] | None:
    if note is None:
        return None
    return {"cause": note.cause, "confidence": note.confidence}


def _public_model(model: dict[str, str] | None, *, detail: bool) -> dict[str, str] | None:
    if model is None:
        return None
    if detail:
        return dict(model)
    kept: dict[str, str] = {key: model[key] for key in ("cause", "confidence") if key in model}
    return kept or None


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _listed(items: list[Any], total: int, listing: Listing) -> dict[str, Any]:
    return {
        "total": total,
        "limit": listing.limit,
        "offset": listing.offset,
        "items": items,
    }


def _order(
    items: list[Any],
    listing: Listing,
    *,
    primary: Callable[[Any], Any],
    secondary: Callable[[Any], Any],
) -> list[Any]:
    """Stable: ``secondary`` ascending, then ``primary`` in the requested direction."""
    ordered = sorted(items, key=secondary)
    return sorted(ordered, key=primary, reverse=listing.descending)


def _flake_key(field: str) -> Callable[[FlakeRecord], Any]:
    if field == "date":
        return lambda item: item.date
    if field == "job_id":
        return lambda item: item.job_id
    if field == "run_id":
        return lambda item: item.run_id
    if field == "job":
        return lambda item: item.job.casefold()
    if field == "bucket":
        return lambda item: item.bucket
    if field == "oracle":
        return lambda item: item.oracle
    return lambda item: item.signature or ""


def _sig_key(field: str) -> Callable[[tuple[str, str, Row]], Any]:
    if field == "count":
        return lambda item: item[2].count
    if field == "bucket":
        return lambda item: item[0]
    if field == "first":
        return lambda item: item[2].start
    if field == "last":
        return lambda item: item[2].end
    return lambda item: item[2].signature or ""


def _sig_tie(item: tuple[str, str, Row]) -> tuple[str, int]:
    return (item[2].signature or "", -item[2].count)


def _family_key(field: str) -> Callable[[dict[str, Any]], Any]:
    if field == "flakes":
        return lambda item: item["flakes"]
    if field == "bucket":
        return lambda item: item["bucket"]
    return lambda item: item["size"]


def _job_key(field: str) -> Callable[[dict[str, Any]], Any]:
    if field == "flakes":
        return lambda item: item["flakes"]
    if field == "first":
        return lambda item: item["first_seen"]
    if field == "last":
        return lambda item: item["last_seen"]
    return lambda item: str(item["name"]).casefold()


def _run_key(field: str) -> Callable[[RunView], Any]:
    if field == "created":
        return lambda item: item.created
    if field == "attempts":
        return lambda item: -1 if item.attempts is None else item.attempts
    if field == "flakes":
        return lambda item: item.flakes
    return lambda item: item.run_id


def _trend_key(field: str) -> Callable[[dict[str, Any]], Any]:
    if field == "recent":
        return lambda row: row["recent"]
    if field == "total":
        return lambda row: row["total"]
    if field == "last_seen":
        return lambda row: row["last_seen"]
    if field == "signature":
        return lambda row: row["signature"]
    return lambda row: row["status"]


def _entry_key(field: str) -> Callable[[Entry], Any]:
    # Rate descending keeps the higher count ahead of a tie, which is the
    # order ``quarantine.build`` writes.
    if field == "rate":
        return lambda entry: (entry.rate, entry.count)
    if field == "count":
        return lambda entry: entry.count
    if field == "expires":
        return lambda entry: entry.expires.toordinal()
    return lambda entry: entry.signature


def _diff_key(field: str) -> Callable[[dict[str, Any]], Any]:
    if field == "date":
        return lambda row: row["date"]
    if field == "job":
        return lambda row: str(row["job"]).casefold()
    return lambda row: row["job_id"]


def _proposal_key(field: str) -> Callable[[Draft], Any]:
    if field == "issue":
        return lambda draft: draft.issue
    return lambda draft: draft.rerun + draft.corroborated
