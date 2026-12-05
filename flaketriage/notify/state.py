"""Dedup memory and the digest queue.

Both files are versioned JSON. A file that is not that shape is an
error: deleting it would renotify everything the broken file was holding,
so the command stops and names the path instead.

A duration is ``30s``, ``12m``, ``24h``, ``7d``, or ``2w``. ``0s`` turns
the window off.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .events import EventError, validate_event

_DURATION = re.compile(r"(\d+)([smhdw])\Z")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


class StateError(ValueError):
    """A duration or a state file cannot be used."""


@dataclass(frozen=True)
class DedupRecord:
    key: str
    at: datetime
    sink: str
    fingerprint: str


@dataclass(frozen=True)
class PendingItem:
    sink: str
    key: str
    queued_at: datetime
    event: dict[str, Any]
    fingerprint: str


@dataclass
class DedupBook:
    path: Path
    records: dict[str, DedupRecord]

    def active(self, key: str, now: datetime, window: timedelta) -> DedupRecord | None:
        """The record that still suppresses ``key``, or none."""
        if window.total_seconds() <= 0:
            return None
        record = self.records.get(key)
        if record is None:
            return None
        if now < record.at:
            return record
        if now - record.at >= window:
            return None
        return record

    def remember(self, key: str, sink: str, fingerprint: str, now: datetime) -> None:
        self.records[key] = DedupRecord(key=key, at=now, sink=sink, fingerprint=fingerprint)

    def prune(self, now: datetime, window: timedelta) -> None:
        if window.total_seconds() <= 0:
            self.records.clear()
            return
        stale = [
            key
            for key, record in self.records.items()
            if now >= record.at and now - record.at >= window
        ]
        for key in stale:
            del self.records[key]

    def save(self) -> None:
        payload = {
            "version": 1,
            "entries": [
                {
                    "key": record.key,
                    "at": _dump_time(record.at),
                    "sink": record.sink,
                    "fingerprint": record.fingerprint,
                }
                for record in sorted(self.records.values(), key=lambda item: item.key)
            ],
        }
        _atomic_write(
            self.path, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        )


@dataclass
class PendingBook:
    path: Path
    items: dict[tuple[str, str], PendingItem]

    def add(self, item: PendingItem) -> bool:
        identity = (item.sink, item.key)
        if identity in self.items:
            return False
        self.items[identity] = item
        return True

    def remove(self, sink: str, key: str) -> None:
        self.items.pop((sink, key), None)

    def flush(
        self,
        now: datetime,
        *,
        window: timedelta,
        max_items: int,
        group_of: Callable[[PendingItem], str],
        force: bool,
    ) -> tuple[PendingItem, ...]:
        """Items that should leave the queue on this run.

        ``window`` of zero, or ``force``, flushes everything. Otherwise a
        group flushes when it reaches ``max_items`` (zero means no count
        limit) or when its oldest item is at least ``window`` old.
        """
        groups: dict[tuple[str, str], list[PendingItem]] = {}
        for item in self.items.values():
            groups.setdefault((item.sink, group_of(item)), []).append(item)
        chosen: list[PendingItem] = []
        for group in groups.values():
            group.sort(key=lambda item: (item.queued_at, item.key))
            oldest = group[0].queued_at
            due = force or window.total_seconds() <= 0
            if not due and max_items > 0 and len(group) >= max_items:
                due = True
            if not due and oldest <= now - window:
                due = True
            if due:
                chosen.extend(group)
        chosen.sort(key=lambda item: (item.sink, item.queued_at, item.key))
        return tuple(chosen)

    def save(self) -> None:
        payload = {
            "version": 1,
            "items": [
                {
                    "sink": item.sink,
                    "key": item.key,
                    "queued_at": _dump_time(item.queued_at),
                    "fingerprint": item.fingerprint,
                    "event": item.event,
                }
                for item in sorted(self.items.values(), key=lambda row: (row.sink, row.key))
            ],
        }
        _atomic_write(
            self.path, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        )


def parse_duration(value: str, *, what: str = "duration") -> timedelta:
    matched = _DURATION.fullmatch(value.strip())
    if matched is None:
        raise StateError(f"{what} {value!r} must look like 30m, 12h, 7d, or 0s")
    return timedelta(seconds=int(matched.group(1)) * _UNIT[matched.group(2)])


def load_dedup(path: Path) -> DedupBook:
    raw = _load_object(path)
    if raw is None:
        return DedupBook(path, {})
    _version(raw, path)
    entries = raw.get("entries", [])
    if not isinstance(entries, list):
        raise StateError(f"{path}: entries is not an array")
    records: dict[str, DedupRecord] = {}
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            raise StateError(f"{path}: entries[{index}] is not an object")
        key = _text(item.get("key"), path, f"entries[{index}].key")
        sink = _text(item.get("sink"), path, f"entries[{index}].sink")
        fingerprint = _text(item.get("fingerprint"), path, f"entries[{index}].fingerprint")
        at = _time(item.get("at"), path, f"entries[{index}].at")
        records[key] = DedupRecord(key=key, at=at, sink=sink, fingerprint=fingerprint)
    return DedupBook(path, records)


def load_pending(path: Path) -> PendingBook:
    raw = _load_object(path)
    if raw is None:
        return PendingBook(path, {})
    _version(raw, path)
    rows = raw.get("items", [])
    if not isinstance(rows, list):
        raise StateError(f"{path}: items is not an array")
    items: dict[tuple[str, str], PendingItem] = {}
    for index, item in enumerate(rows):
        if not isinstance(item, dict):
            raise StateError(f"{path}: items[{index}] is not an object")
        sink = _text(item.get("sink"), path, f"items[{index}].sink")
        key = _text(item.get("key"), path, f"items[{index}].key")
        fingerprint = _text(item.get("fingerprint"), path, f"items[{index}].fingerprint")
        queued_at = _time(item.get("queued_at"), path, f"items[{index}].queued_at")
        try:
            event = validate_event(item.get("event"), where=f"{path}: items[{index}].event")
        except EventError as exc:
            raise StateError(str(exc)) from exc
        items[(sink, key)] = PendingItem(
            sink=sink,
            key=key,
            queued_at=queued_at,
            event=event,
            fingerprint=fingerprint,
        )
    return PendingBook(path, items)


def _load_object(path: Path) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise StateError(f"{path}: not valid UTF-8") from exc
    except OSError as exc:
        raise StateError(f"{path}: {exc.strerror or exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StateError(f"{path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise StateError(f"{path}: the file must be a JSON object")
    return raw


def _version(raw: Mapping[str, Any], path: Path) -> None:
    version = raw.get("version")
    if version != 1:
        raise StateError(f"{path}: unsupported state version {version!r}")


def _text(value: object, path: Path, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise StateError(f"{path}: {what} is not a non-empty string")
    return value


def _time(value: object, path: Path, what: str) -> datetime:
    if not isinstance(value, str):
        raise StateError(f"{path}: {what} is not a timestamp")
    try:
        return _parse_time(value)
    except ValueError as exc:
        raise StateError(f"{path}: {what} is not a timestamp") from exc


def _dump_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise
