"""Time the JSON corpus against the sqlite backend on data/corpus.json.

The script copies nothing into the checkout. It reads the committed corpus
and writes only inside a temporary directory. A sqlite scan that disagrees
with the same scan of the JSON document exits 1.

``FLAKETRIAGE_BENCH_REPEATS`` is the number of timed samples (default 5).
One warmup call is not included. The ``json/sqlite`` column is how many
times faster sqlite was; a number below 1 means the JSON path was faster.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flaketriage import paths
from flaketriage.storage.rows import (
    quarantine_hits_from,
    signature_groups_from,
    trend_points_from,
)
from flaketriage.storage.sqlite_store import SqliteStore
from flaketriage.store import corpus_text, load_state, save_state


def main() -> int:
    repeats = _repeats()
    corpus_file = ROOT / "data" / "corpus.json"
    raw_bytes = corpus_file.read_bytes()
    raw = json.loads(raw_bytes)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FLAKETRIAGE_HOME"] = tmp
        os.environ.pop("FLAKETRIAGE_STORE", None)
        paths.set_data_dir(tmp)
        save_state(raw)
        state = load_state()
        if corpus_text(state) != corpus_text(raw):
            print("json save did not round-trip", file=sys.stderr)
            return 1
        end = max(flake["date"] for flake in state["flakes"])
        start = (date.fromisoformat(end) - timedelta(days=6)).isoformat()
        sqlite_path = Path(tmp) / "data" / "corpus.sqlite"
        sqlite_store = SqliteStore(sqlite_path)
        os.environ["FLAKETRIAGE_STORE"] = "sqlite"
        save_state(state)
        if corpus_text(load_state()) != corpus_text(state):
            print("sqlite save did not round-trip", file=sys.stderr)
            return 1
        os.environ.pop("FLAKETRIAGE_STORE", None)
        mismatches = _mismatches(sqlite_store, state, start, end)
        if mismatches:
            for line in mismatches:
                print(line, file=sys.stderr)
            return 1
        rows = _timings(repeats, sqlite_store, state, start, end)
    _print(raw_bytes, state, repeats, rows)
    return 0


def _repeats() -> int:
    raw = os.environ.get("FLAKETRIAGE_BENCH_REPEATS", "5")
    try:
        value = int(raw)
    except ValueError:
        print(f"FLAKETRIAGE_BENCH_REPEATS must be an integer, got {raw!r}", file=sys.stderr)
        raise SystemExit(2) from None
    if value < 1:
        print("FLAKETRIAGE_BENCH_REPEATS must be >= 1", file=sys.stderr)
        raise SystemExit(2)
    return value


def _use(backend: str | None) -> None:
    if backend is None:
        os.environ.pop("FLAKETRIAGE_STORE", None)
        return
    os.environ["FLAKETRIAGE_STORE"] = backend


def _mismatches(store: SqliteStore, state: dict[str, object], start: str, end: str) -> list[str]:
    flakes = state["flakes"]
    checks: tuple[tuple[str, object, object], ...] = (
        ("trend", store.trend_points(), trend_points_from(flakes, None, None)),  # type: ignore[arg-type]
        ("trend window", store.trend_points(start, end), trend_points_from(flakes, start, end)),  # type: ignore[arg-type]
        (
            "quarantine window",
            store.quarantine_hits(start, end),
            quarantine_hits_from(flakes, start, end),  # type: ignore[arg-type]
        ),
        ("signature groups", store.signature_groups(), signature_groups_from(flakes)),  # type: ignore[arg-type]
    )
    problems: list[str] = []
    for name, stored, derived in checks:
        if stored != derived:
            stored_rows = len(stored) if isinstance(stored, tuple) else -1
            derived_rows = len(derived) if isinstance(derived, tuple) else -1
            problems.append(f"{name}: sqlite returned {stored_rows} rows, documents {derived_rows}")
    return problems


def _timings(
    repeats: int,
    store: SqliteStore,
    state: dict[str, object],
    start: str,
    end: str,
) -> list[tuple[str, float, float]]:
    flakes = state["flakes"]

    def json_load() -> None:
        _use(None)
        load_state()

    def json_save() -> None:
        _use(None)
        save_state(state)  # type: ignore[arg-type]

    def sqlite_load() -> None:
        _use("sqlite")
        load_state()

    def sqlite_save() -> None:
        _use("sqlite")
        save_state(state)  # type: ignore[arg-type]

    def json_trend() -> None:
        trend_points_from(flakes, None, None)  # type: ignore[arg-type]

    def json_window() -> None:
        trend_points_from(flakes, start, end)  # type: ignore[arg-type]

    def json_quarantine() -> None:
        quarantine_hits_from(flakes, start, end)  # type: ignore[arg-type]

    def json_groups() -> None:
        signature_groups_from(flakes)  # type: ignore[arg-type]

    def json_window_with_load() -> None:
        _use(None)
        loaded = load_state()
        trend_points_from(loaded["flakes"], start, end)

    rows = [
        ("load corpus", _bench(json_load, repeats), _bench(sqlite_load, repeats)),
        ("save corpus", _bench(json_save, repeats), _bench(sqlite_save, repeats)),
        ("trend scan", _bench(json_trend, repeats), _bench(store.trend_points, repeats)),
        (
            "trend window",
            _bench(json_window, repeats),
            _bench(lambda: store.trend_points(start, end), repeats),
        ),
        (
            "quarantine window",
            _bench(json_quarantine, repeats),
            _bench(lambda: store.quarantine_hits(start, end), repeats),
        ),
        (
            "signature groups",
            _bench(json_groups, repeats),
            _bench(store.signature_groups, repeats),
        ),
        (
            "trend window, including load",
            _bench(json_window_with_load, repeats),
            _bench(lambda: store.trend_points(start, end), repeats),
        ),
    ]
    return rows


def _bench(fn: Callable[[], object], repeats: int) -> float:
    fn()
    samples: list[float] = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples)


def _print(
    raw: bytes,
    state: dict[str, object],
    repeats: int,
    rows: list[tuple[str, float, float]],
) -> None:
    runs = state["runs"]
    flakes = state["flakes"]
    print(
        f"corpus  {len(runs)} runs, {len(flakes)} flakes, {len(raw)} bytes"  # type: ignore[arg-type]
    )
    print(f"repeats {repeats} (median; one warmup is not counted)")
    print()
    print(f"{'operation':<32} {'json_ms':>10} {'sqlite_ms':>10} {'json/sqlite':>12}")
    for name, json_ms, sqlite_ms in rows:
        print(f"{name:<32} {json_ms:10.2f} {sqlite_ms:10.2f} {_ratio(json_ms, sqlite_ms):>12}")


def _ratio(json_ms: float, sqlite_ms: float) -> str:
    if sqlite_ms <= 0:
        return "n/a"
    return f"{json_ms / sqlite_ms:.1f}x"


if __name__ == "__main__":
    raise SystemExit(main())
