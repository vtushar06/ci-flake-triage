"""Facts a notification is about.

The mapping is JSON-serialisable so a digest can be held on disk and
rendered later. Dates are ISO strings. ``rate`` stays a float; ``rate_percent``
is the display form templates use without a filter.
"""

from __future__ import annotations

from typing import Any

from ..policy import SEVERITIES, Decision

_REQUIRED = (
    "job",
    "signature",
    "action",
    "rule",
    "severity",
    "bucket",
    "owners",
    "owners_text",
    "paths",
    "count",
    "runs",
    "rate",
    "rate_percent",
    "clean_runs",
    "window_start",
    "window_end",
    "first_seen",
    "last_seen",
    "reason",
    "note",
    "repo",
    "workflow",
    "rerun",
    "corroborated",
    "links",
    "ttl_days",
)


class EventError(ValueError):
    """A stored event is missing a field or has the wrong type."""


def event_from_decision(decision: Decision) -> dict[str, Any]:
    owners = list(decision.owners)
    return {
        "job": decision.job,
        "signature": decision.signature,
        "action": decision.action,
        "rule": decision.rule or "",
        "severity": decision.severity,
        "bucket": decision.bucket,
        "owners": owners,
        "owners_text": ", ".join(owners) if owners else "unassigned",
        "paths": list(decision.paths),
        "count": decision.count,
        "runs": decision.runs,
        "rate": decision.rate,
        "rate_percent": f"{decision.rate * 100:.2f}",
        "clean_runs": decision.clean_runs,
        "window_start": _iso(decision.window_start),
        "window_end": _iso(decision.window_end),
        "first_seen": _iso(decision.first_seen),
        "last_seen": _iso(decision.last_seen),
        "reason": decision.why,
        "note": decision.note,
        "repo": decision.repo or "",
        "workflow": decision.workflow or "",
        "rerun": decision.rerun,
        "corroborated": decision.corroborated,
        "links": list(decision.links),
        "ttl_days": decision.ttl_days,
    }


def validate_event(value: object, *, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EventError(f"{where} is not an object")
    missing = [key for key in _REQUIRED if key not in value]
    if missing:
        raise EventError(f"{where} is missing {missing[0]}")
    for key in ("job", "signature", "action", "rule", "severity", "bucket", "owners_text"):
        if not isinstance(value[key], str):
            raise EventError(f"{where}.{key} is not a string")
    for key in ("reason", "note", "repo", "workflow", "rate_percent"):
        if not isinstance(value[key], str):
            raise EventError(f"{where}.{key} is not a string")
    for key in ("window_start", "window_end", "first_seen", "last_seen"):
        if not isinstance(value[key], str):
            raise EventError(f"{where}.{key} is not a string")
    if value["severity"] not in SEVERITIES:
        raise EventError(f"{where}.severity {value['severity']!r} is unknown")
    for key in ("owners", "paths", "links"):
        items = value[key]
        if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            raise EventError(f"{where}.{key} is not an array of strings")
    for key in ("count", "runs", "clean_runs", "rerun", "corroborated", "ttl_days"):
        if isinstance(value[key], bool) or not isinstance(value[key], int):
            raise EventError(f"{where}.{key} is not an integer")
    if isinstance(value["rate"], bool) or not isinstance(value["rate"], (int, float)):
        raise EventError(f"{where}.rate is not a number")
    return value


def severity_rank(name: str) -> int:
    return SEVERITIES.index(name)


def at_least(severity: str, minimum: str) -> bool:
    return severity_rank(severity) >= severity_rank(minimum)


def _iso(value: object) -> str:
    if value is None:
        return ""
    text = getattr(value, "isoformat", None)
    if callable(text):
        return str(text())
    return str(value)
