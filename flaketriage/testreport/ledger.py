"""The test-result ledger.

This is not the corpus. The corpus is one row per flaky job; a test
report is one row per test per attempt, and the two must be able to
move independently. Records live under ``data/test-results/``:

- ``sources.json`` is the index, rewritten atomically
- ``shards/<sha256 of the source key>.jsonl`` is that source's observations

A source is recorded only after its shard is in place. A crash between
the two leaves an orphan shard that the index does not name, and the
next ingest writes the same shard again. Re-ingesting a source that is
already in the index does nothing, unless the caller forgets it first
(``--force``).

Dates are whatever ingest stored. Nothing here reads the clock.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..paths import data_dir
from .errors import ReportError
from .model import Observation

SCHEMA = 1


class Ledger:
    """Read and write ``data/test-results`` for one workspace."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else data_dir() / "data" / "test-results"

    @property
    def index_path(self) -> Path:
        return self.root / "sources.json"

    @property
    def shard_dir(self) -> Path:
        return self.root / "shards"

    def keys(self) -> set[str]:
        return set(self._sources().keys())

    def get(self, key: str) -> dict[str, Any] | None:
        found = self._sources().get(key)
        if isinstance(found, dict):
            return found
        return None

    def remember(
        self, key: str, meta: Mapping[str, Any], observations: Sequence[Observation]
    ) -> None:
        """Store ``observations`` under ``key``. Replaces a shard that was half-written."""
        if not key:
            raise ReportError("refusing to store a test report with an empty source key")
        shard = _shard_name(key)
        self._write_shard(shard, observations)
        index = self._load()
        sources = index.setdefault("sources", {})
        if not isinstance(sources, dict):
            raise ReportError("test-result index is corrupt")
        record = dict(meta)
        record["shard"] = shard
        record["observations"] = len(observations)
        sources[key] = record
        self._save(index)

    def forget(self, key: str) -> bool:
        """Drop ``key`` and delete its shard. False when it was not there."""
        index = self._load()
        sources = index.get("sources")
        if not isinstance(sources, dict) or key not in sources:
            return False
        record = sources.pop(key)
        self._save(index)
        shard = ""
        if isinstance(record, dict) and isinstance(record.get("shard"), str):
            shard = record["shard"]
        if shard:
            path = self.shard_dir / shard
            if path.is_file():
                path.unlink()
        return True

    def iter_observations(self) -> Iterator[tuple[Observation | None, str | None]]:
        """Yield ``(observation, None)`` or ``(None, reason)`` for a bad line.

        Sources are walked in key order so a report does not depend on
        the order the files were ingested.
        """
        sources = self._sources()
        for key in sorted(sources):
            record = sources[key]
            if not isinstance(record, dict):
                yield None, f"{key}: index entry is not an object"
                continue
            shard = record.get("shard")
            if not isinstance(shard, str) or not shard:
                yield None, f"{key}: index entry has no shard"
                continue
            path = self.shard_dir / shard
            if not path.is_file():
                yield None, f"{key}: shard {shard} is missing"
                continue
            yield from _read_shard(path)

    def load(self) -> tuple[list[Observation], list[str]]:
        """Every observation, and one string per line or shard that could not be read."""
        found: list[Observation] = []
        problems: list[str] = []
        for observation, problem in self.iter_observations():
            if problem is not None:
                problems.append(problem)
            elif observation is not None:
                found.append(observation)
        return found, problems

    def _sources(self) -> dict[str, Any]:
        sources = self._load().get("sources")
        if not isinstance(sources, dict):
            raise ReportError("test-result index is corrupt")
        return sources

    def _load(self) -> dict[str, Any]:
        path = self.index_path
        if not path.is_file():
            return {"schema": SCHEMA, "sources": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ReportError(f"test-result index is not valid JSON ({exc})") from exc
        if not isinstance(data, dict):
            raise ReportError("test-result index is corrupt")
        schema = data.get("schema", SCHEMA)
        if schema != SCHEMA:
            raise ReportError(f"test-result index schema {schema} is not supported")
        if not isinstance(data.get("sources"), dict):
            raise ReportError("test-result index is corrupt")
        return data

    def _save(self, index: dict[str, Any]) -> None:
        index["schema"] = SCHEMA
        text = json.dumps(index, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        write_atomic(self.index_path, text)

    def _write_shard(self, shard: str, observations: Sequence[Observation]) -> None:
        lines = [
            json.dumps(item.to_json(), ensure_ascii=False, separators=(",", ":"))
            for item in observations
        ]
        body = "\n".join(lines)
        if body:
            body += "\n"
        write_atomic(self.shard_dir / shard, body)


def write_atomic(path: Path, text: str) -> None:
    """Replace ``path`` by writing a sibling temp file, then renaming it.

    A crash mid-write leaves the previous file in place. The temp file
    is in the same directory so the rename does not cross filesystems.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _shard_name(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest() + ".jsonl"


def _read_shard(path: Path) -> Iterator[tuple[Observation | None, str | None]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        yield None, f"{path.name}: {exc}"
        return
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            yield None, f"{path.name}:{number} is not JSON"
            continue
        observation = Observation.from_json(data)
        if observation is None:
            yield None, f"{path.name}:{number} is not a test observation"
            continue
        yield observation, None
