"""The JSON corpus, behind the store interface.

This is the backend ``load_state`` uses unless ``store.toml`` or
``FLAKETRIAGE_STORE`` says sqlite. The bytes on disk are still
``json.dumps(migrate(state), indent=1)``, written by
:func:`flaketriage.store._atomic_write`. The scans walk that document
with the same functions the sqlite indexes are checked against.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..paths import corpus_path
from ..store import SCHEMA, _atomic_write, corpus_text, empty_state, migrate
from ..types import Corpus, Flake
from .errors import StoreError
from .protocol import CheckResult, QuarantineHit, RunDay, SignatureGroup, TrendPoint, VacuumResult
from .rows import (
    flakes_with_signature_from,
    quarantine_hits_from,
    run_days_from,
    signature_groups_from,
    trend_points_from,
)


class JsonStore:
    """``data/corpus.json``. A missing file is an empty corpus and is not created."""

    backend: str = "json"

    @property
    def path(self) -> Path:
        return corpus_path()

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> Corpus:
        path = self.path
        if not path.is_file():
            return empty_state()
        with path.open(encoding="utf-8") as handle:
            return migrate(json.load(handle))

    def save(self, state: Corpus) -> None:
        _atomic_write(self.path, corpus_text(state))

    def migrate_schema(self) -> tuple[int, ...]:
        # The document schema is applied by migrate() on load and save.
        # There is no separate storage schema on the JSON file.
        return ()

    def row_counts(self) -> tuple[int, int]:
        if not self.exists():
            return (0, 0)
        state = self.load()
        return (len(state["runs"]), len(state["flakes"]))

    def trend_points(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[TrendPoint, ...]:
        return trend_points_from(self._flakes(), start, end)

    def quarantine_hits(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[QuarantineHit, ...]:
        return quarantine_hits_from(self._flakes(), start, end)

    def run_days(self, start: str | None = None, end: str | None = None) -> tuple[RunDay, ...]:
        state = self.load()
        runs = state["runs"]
        return run_days_from(runs, start, end)

    def signature_groups(self) -> tuple[SignatureGroup, ...]:
        return signature_groups_from(self._flakes())

    def flakes_with_signature(self, signature: str | None) -> tuple[Flake, ...]:
        return flakes_with_signature_from(self._flakes(), signature)

    def check(self) -> CheckResult:
        path = self.path
        if not path.is_file():
            return _result(path, None, 0, 0, None, ())
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            return _result(path, None, 0, 0, None, (f"corpus could not be read: {exc}",))
        except UnicodeError as exc:
            return _result(path, None, 0, 0, None, (f"corpus is not utf-8: {exc}",))
        try:
            parsed = json.loads(text)
            state = migrate(parsed)
        except json.JSONDecodeError as exc:
            message = f"corpus is not valid JSON: {exc}"
            return _result(path, None, 0, 0, None, (message,))
        except (AttributeError, TypeError, ValueError) as exc:
            return _result(path, None, 0, 0, None, (f"corpus cannot be migrated: {exc}",))
        problems: list[str] = []
        if corpus_text(state) != corpus_text(migrate(state)):
            problems.append("migrate is not idempotent")
        schema = state.get("schema")
        if schema != SCHEMA:
            problems.append(f"corpus schema is {schema!r}; expected {SCHEMA}")
        seen: set[tuple[str, str]] = set()
        for flake in state["flakes"]:
            key = (str(flake["run_id"]), str(flake["job_id"]))
            if key in seen:
                problems.append(f"duplicate flake {key[0]} job {key[1]}")
            seen.add(key)
            if not isinstance(flake["job_id"], str) or not isinstance(flake["run_id"], str):
                problems.append(f"flake {key[1]} id was not stored as a string")
        try:
            signature_groups_from(state["flakes"])
        except StoreError as exc:
            problems.append(str(exc))
        canonical = corpus_text(state) == text
        return _result(
            path,
            SCHEMA if schema == SCHEMA else _maybe_int(schema),
            len(state["runs"]),
            len(state["flakes"]),
            canonical,
            tuple(problems),
        )

    def vacuum(self) -> VacuumResult:
        path = self.path
        if not path.is_file():
            return VacuumResult(
                backend=self.backend,
                path=str(path),
                bytes_before=0,
                bytes_after=0,
                skipped=True,
            )
        before = path.stat().st_size
        try:
            text = path.read_text(encoding="utf-8")
            canonical = corpus_text(json.loads(text))
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            AttributeError,
            TypeError,
            ValueError,
        ) as exc:
            raise StoreError(f"corpus cannot be vacuumed: {exc}") from exc
        if canonical != text:
            _atomic_write(path, canonical)
        after = path.stat().st_size
        return VacuumResult(
            backend=self.backend,
            path=str(path),
            bytes_before=before,
            bytes_after=after,
            skipped=False,
        )

    def _flakes(self) -> list[Flake]:
        return list(self.load()["flakes"])


def _maybe_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _result(
    path: Path,
    schema: int | None,
    runs: int,
    flakes: int,
    canonical: bool | None,
    problems: tuple[str, ...],
) -> CheckResult:
    return CheckResult(
        backend="json",
        path=str(path),
        corpus_schema=schema,
        storage_schema=None,
        runs=runs,
        flakes=flakes,
        canonical=canonical,
        problems=problems,
        plans=(),
    )
