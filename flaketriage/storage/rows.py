"""Columns and scans derived from a corpus document.

Sqlite stores each run and flake as the canonical JSON object, plus a
copy of the fields the read commands actually filter on. The copy is
produced by the functions in this module. ``store check`` rejects a
database whose columns disagree with them, and the JSON backend answers
the same queries by calling them directly, so the two backends cannot
drift apart.

Trend and quarantine do not use the same date rule. Trend accepts a
``YYYY-MM-DD`` day and the day prefix of a ``YYYY-MM-DDT...`` timestamp.
Quarantine parses the whole string with :meth:`datetime.date.fromisoformat`,
which is a calendar day only. A timestamp therefore shows up in a trend
scan and not in a quarantine scan.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, cast

from ..store import CORROBORATED, RERUN
from ..types import Flake
from .errors import StoreError
from .protocol import QuarantineHit, RunDay, SignatureGroup, TrendPoint

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")

_STATE_KEYS = frozenset({"schema", "repo", "workflow", "runs", "flakes"})


def dump_document(value: Mapping[str, Any]) -> str:
    """Compact JSON for a row. Key order is the mapping's order."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def load_document(text: str, *, what: str) -> dict[str, Any]:
    """Parse a row document. ``what`` names the row in the error."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StoreError(f"{what} is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise StoreError(f"{what} is not an object")
    return parsed


def calendar_day(value: object) -> str | None:
    """The day trend would count, or None when trend would call it a bad date.

    The text is stripped first, matching ``trend._parse_flake_date``. A
    value that is not a string does not count.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 10 and _DAY.fullmatch(text):
        day = text
    elif len(text) > 10 and text[10] == "T" and _DAY.fullmatch(text[:10]):
        day = text[:10]
    else:
        return None
    try:
        date.fromisoformat(day)
    except ValueError:
        return None
    return day


def plain_day(value: object) -> str | None:
    """A calendar day quarantine accepts, with no stripping and no time."""
    if not isinstance(value, str) or _DAY.fullmatch(value) is None:
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def trend_signature(value: object) -> str | None:
    """The signature trend groups on, after the same cleanup trend applies.

    A newline or a tab becomes a space so a one-line report stays one
    line. The ends are stripped. Internal double spaces stay, and a
    signature that is empty after that is ignored. A non-string is ignored.
    """
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    if not cleaned:
        return None
    return cleaned


def text_field(value: object) -> str:
    """A stored string, or ``\"\"`` when the field is missing or not text."""
    if isinstance(value, str):
        return value
    return ""


def require_window(start: str | None, end: str | None) -> tuple[str | None, str | None]:
    """Inclusive ``YYYY-MM-DD`` bounds. None means that side is open."""
    start_day = _require_day(start, "start")
    end_day = _require_day(end, "end")
    if start_day is not None and end_day is not None and start_day > end_day:
        raise StoreError(f"start {start_day} is after end {end_day}")
    return start_day, end_day


def _require_day(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or plain_day(value) is None:
        raise StoreError(f"{name} must be YYYY-MM-DD")
    return value


def _in_window(day: str, start: str | None, end: str | None) -> bool:
    if start is not None and day < start:
        return False
    return end is None or day <= end


def grouping_key(value: object) -> str | None:
    """Report groups by the stored signature. Null and missing are one group.

    Anything else is not a signature this corpus can group. The JSON
    file can still round-trip it; the group query refuses it so a number
    cannot be silently counted as "no signature".
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise StoreError("a flake signature is not a string")


def flake_columns(flake: Mapping[str, Any]) -> dict[str, object]:
    """The indexed columns for one canonical flake. The document is separate."""
    signature = flake.get("sig")
    stored_sig = signature if isinstance(signature, str) else None
    raw_date = flake.get("date")
    date_text = raw_date if isinstance(raw_date, str) else ""
    oracle = flake.get("oracle")
    oracle_text = oracle if isinstance(oracle, str) and oracle else RERUN
    sig_ok = 1 if signature is None or isinstance(signature, str) else 0
    return {
        "run_id": str(flake.get("run_id", "")),
        "job_id": str(flake.get("job_id", "")),
        "job": text_field(flake.get("job")),
        "date": date_text,
        "day": calendar_day(raw_date),
        "oracle": oracle_text,
        "sig": stored_sig,
        "trend_sig": trend_signature(signature),
        "raw_text": text_field(flake.get("raw")),
        "sig_ok": sig_ok,
    }


def run_columns(record: Mapping[str, Any]) -> dict[str, object]:
    """The indexed columns for one run record. ``run_id`` is the dict key."""
    attempts = record.get("attempts")
    # bool is an int, and it is not an attempt count.
    if isinstance(attempts, bool) or not isinstance(attempts, int):
        stored_attempts: int | None = None
    else:
        stored_attempts = attempts
    created = record.get("created")
    created_text = created if isinstance(created, str) else ""
    return {
        "attempts": stored_attempts,
        "created": created_text,
        "created_day": plain_day(created),
    }


def meta_items(state: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The four meta rows. Extras keep the order ``migrate`` already sorted."""
    extras = {key: value for key, value in state.items() if key not in _STATE_KEYS}
    schema = state.get("schema")
    return [
        ("corpus_schema", json.dumps(schema)),
        ("repo", json.dumps(state.get("repo"))),
        ("workflow", json.dumps(state.get("workflow"))),
        ("extras", json.dumps(extras, ensure_ascii=False, separators=(",", ":"))),
    ]


def trend_points_from(
    flakes: Sequence[Mapping[str, Any]],
    start: str | None,
    end: str | None,
) -> tuple[TrendPoint, ...]:
    """One point per occurrence trend would count, in signature then day order."""
    start, end = require_window(start, end)
    chosen: list[tuple[int, str, str]] = []
    for index, flake in enumerate(flakes):
        signature = trend_signature(flake.get("sig"))
        day = calendar_day(flake.get("date"))
        if signature is None or day is None or not _in_window(day, start, end):
            continue
        chosen.append((index, signature, day))
    chosen.sort(key=lambda item: (item[1], item[2], item[0]))
    return tuple(TrendPoint(signature=item[1], day=item[2]) for item in chosen)


def quarantine_hits_from(
    flakes: Sequence[Mapping[str, Any]],
    start: str | None,
    end: str | None,
) -> tuple[QuarantineHit, ...]:
    """Rows a quarantine window counts. A blank signature is skipped.

    A signature that is not text raises, because quarantine refuses the
    corpus rather than dropping the row. A date quarantine cannot parse
    is skipped here; ``quarantine`` itself raises while walking the
    loaded corpus. The scan is the indexed subset, and ``store check``
    reports how those two views differ only when the columns do.
    """
    start, end = require_window(start, end)
    chosen: list[tuple[int, QuarantineHit]] = []
    for index, flake in enumerate(flakes):
        signature = flake.get("sig")
        if signature is None or signature == "":
            continue
        if not isinstance(signature, str):
            raise StoreError("a flake signature is not a string")
        day = plain_day(flake.get("date"))
        if day is None or not _in_window(day, start, end):
            continue
        chosen.append(
            (
                index,
                QuarantineHit(
                    signature=signature,
                    day=day,
                    job=text_field(flake.get("job")),
                    raw=text_field(flake.get("raw")),
                ),
            )
        )
    chosen.sort(key=lambda item: (item[1].day, item[1].signature, item[0]))
    return tuple(item[1] for item in chosen)


def run_days_from(
    runs: Mapping[str, Mapping[str, Any]],
    start: str | None,
    end: str | None,
) -> tuple[RunDay, ...]:
    """Runs whose ``created`` is a calendar day inside the window.

    Dict order is the corpus order. The result is ordered by that day,
    then by the original position, which is the order sqlite stores.
    """
    start, end = require_window(start, end)
    chosen: list[tuple[int, RunDay]] = []
    for index, (run_id, record) in enumerate(runs.items()):
        if not isinstance(record, Mapping):
            continue
        day = plain_day(record.get("created"))
        if day is None or not _in_window(day, start, end):
            continue
        created = record.get("created")
        created_text = created if isinstance(created, str) else day
        chosen.append((index, RunDay(run_id=str(run_id), created=created_text, day=day)))
    chosen.sort(key=lambda item: (item[1].day, item[0]))
    return tuple(item[1] for item in chosen)


def signature_groups_from(flakes: Sequence[Mapping[str, Any]]) -> tuple[SignatureGroup, ...]:
    """One group per stored signature, including the group with no signature.

    Dates are compared as text. Every date in the corpus is ``YYYY-MM-DD``,
    so the minimum is the earliest day. Jobs are the full job name, not
    the short name the report prints.
    """
    buckets: dict[str | None, _Group] = {}
    for flake in flakes:
        key = grouping_key(flake.get("sig"))
        group = buckets.get(key)
        if group is None:
            group = _Group()
            buckets[key] = group
        group.count += 1
        oracle = flake.get("oracle")
        if oracle == RERUN:
            group.rerun += 1
        elif oracle == CORROBORATED:
            group.corroborated += 1
        else:
            group.other += 1
        raw_date = flake.get("date")
        date_text = raw_date if isinstance(raw_date, str) else ""
        if group.count == 1:
            group.first = date_text
            group.last = date_text
        else:
            group.first = min(group.first, date_text)
            group.last = max(group.last, date_text)
        job = flake.get("job")
        if isinstance(job, str) and job != "":
            group.jobs.add(job)
    built = (
        SignatureGroup(
            signature=key,
            count=group.count,
            rerun=group.rerun,
            corroborated=group.corroborated,
            other=group.other,
            first_date=group.first,
            last_date=group.last,
            jobs=tuple(sorted(group.jobs)),
        )
        for key, group in buckets.items()
    )
    return order_groups(built)


def order_groups(groups: Iterable[SignatureGroup]) -> tuple[SignatureGroup, ...]:
    """Largest group first. A missing signature sorts before any text."""
    return tuple(sorted(groups, key=_group_key))


def flakes_with_signature_from(
    flakes: Sequence[Mapping[str, Any]], signature: str | None
) -> tuple[Flake, ...]:
    """Flakes whose stored signature is ``signature``, in corpus order."""
    if signature is not None and not isinstance(signature, str):
        raise StoreError("signature must be a string or None")
    matched: list[Flake] = []
    for flake in flakes:
        key = grouping_key(flake.get("sig"))
        if key == signature:
            matched.append(cast(Flake, flake))
    return tuple(matched)


def _group_key(group: SignatureGroup) -> tuple[int, int, str]:
    # None sorts before every string. Count is descending, then the text.
    if group.signature is None:
        return (-group.count, 0, "")
    return (-group.count, 1, group.signature)


class _Group:
    """Accumulator for one signature. Not part of the public result."""

    __slots__ = (
        "corroborated",
        "count",
        "first",
        "jobs",
        "last",
        "other",
        "rerun",
    )

    def __init__(self) -> None:
        self.count = 0
        self.rerun = 0
        self.corroborated = 0
        self.other = 0
        self.first = ""
        self.last = ""
        self.jobs: set[str] = set()
