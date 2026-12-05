"""The sqlite corpus matches the JSON one, including the scans the commands run."""

import json
import sqlite3
import threading
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from flaketriage.report import _job_name, build_report
from flaketriage.storage import sqlite_store
from flaketriage.storage.errors import StoreError
from flaketriage.storage.json_store import JsonStore
from flaketriage.storage.rows import (
    quarantine_hits_from,
    run_days_from,
    signature_groups_from,
    trend_points_from,
)
from flaketriage.storage.schema import LATEST, apply_pending, current_version, index_names
from flaketriage.storage.sqlite_store import SqliteStore, connect, database_bytes
from flaketriage.store import corpus_text, empty_state, load_state, save_state
from flaketriage.trend import _group

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus.json"


def _flake(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "run_id": "1",
        "job_id": "5",
        "job": "sys / local",
        "date": "2026-08-01",
        "oracle": "rerun",
        "sig": "not ok |N| podman healthcheck",
        "raw": "not ok 1 podman healthcheck",
    }
    row.update(overrides)
    return row


def _state(flakes: list[dict[str, object]] | None = None, **extra: object) -> dict[str, object]:
    state: dict[str, object] = {
        "repo": "o/r",
        "workflow": "ci.yml",
        "runs": {
            "1": {"attempts": 2, "created": "2026-08-01"},
            "2": {"attempts": 1, "created": "2026-08-02", "corr": True},
        },
        "flakes": flakes
        if flakes is not None
        else [_flake(), _flake(job_id="6", date="2026-08-02", sig="other failure")],
    }
    state.update(extra)
    return state


def test_json_without_a_file_is_empty() -> None:
    store = JsonStore()
    assert store.migrate_schema() == ()
    assert store.row_counts() == (0, 0)
    assert store.vacuum().skipped
    assert store.check().ok


def test_a_missing_database_reads_as_an_empty_corpus(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "data" / "corpus.sqlite")
    assert store.load() == empty_state()
    assert store.row_counts() == (0, 0)
    assert store.trend_points() == ()
    assert store.signature_groups() == ()
    assert store.flakes_with_signature("anything") == ()
    assert not store.exists()


def test_round_trip_preserves_extras_models_and_canonical_bytes(tmp_path: Path) -> None:
    state = _state(
        flakes=[
            _flake(
                model={"cause": "race", "confidence": "high", "deciding_line": "not ok 1"},
                context="a line\nwith unicode — snowman",
                note="kept",
            ),
            _flake(job_id="9", sig=None, no_log=True, raw=None),
        ],
        note="top",
    )
    state["runs"] = {
        "1": {"attempts": 2, "created": "2026-08-01", "extra": "run"},
        "2": {"attempts": 1, "created": "2026-08-03T01:02:03", "corr": True},
    }
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(state)  # type: ignore[arg-type]
    loaded = store.load()
    assert corpus_text(loaded) == corpus_text(state)  # type: ignore[arg-type]
    assert loaded["note"] == "top"
    kept = next(flake for flake in loaded["flakes"] if flake["job_id"] == "5")
    assert kept["note"] == "kept"
    assert kept["model"]["cause"] == "race"
    assert "—" in kept["context"]
    assert "no_log" not in kept
    missing = next(flake for flake in loaded["flakes"] if flake["job_id"] == "9")
    assert missing["no_log"] is True
    assert missing["sig"] is None
    assert loaded["runs"]["1"]["extra"] == "run"
    # A timestamp is not a quarantine run day. The plain day is.
    assert [row.run_id for row in store.run_days()] == ["1"]
    second = store.save  # saving the loaded corpus again does not move a byte of JSON
    second(loaded)
    assert corpus_text(store.load()) == corpus_text(loaded)


def test_gitlab_fields_round_trip_through_sqlite(tmp_path: Path) -> None:
    state = _state()
    state["provider"] = "gitlab"
    state["endpoint"] = "https://gitlab.example.com"
    state["source"] = "push"
    state["ref"] = "main"
    runs = state["runs"]
    assert isinstance(runs, dict)
    runs["1"]["updated"] = "2026-08-01T04:00:00.000Z"
    flakes = state["flakes"]
    assert isinstance(flakes, list)
    flakes[0]["web_url"] = "https://gitlab.example.com/o/r/-/jobs/5"
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(state)  # type: ignore[arg-type]
    loaded = store.load()
    assert corpus_text(loaded) == corpus_text(state)  # type: ignore[arg-type]
    assert loaded["provider"] == "gitlab"
    assert loaded["endpoint"] == "https://gitlab.example.com"
    assert loaded["runs"]["1"]["updated"] == "2026-08-01T04:00:00.000Z"
    assert loaded["flakes"][0]["web_url"].endswith("/-/jobs/5")


def test_duplicate_jobs_collapse_before_they_are_stored(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(
        _state(
            flakes=[
                _flake(
                    job_id="4",
                    oracle="corroborated",
                    sig="not ok |N| podman healthcheck",
                    confirmed_in_runs=3,
                ),
                _flake(job_id=4, sig=None, no_log=True),
            ]
        )  # type: ignore[arg-type]
    )
    flakes = store.load()["flakes"]
    assert len(flakes) == 1
    assert flakes[0]["oracle"] == "rerun"
    assert flakes[0]["sig"] == "not ok |N| podman healthcheck"
    assert "confirmed_in_runs" not in flakes[0]
    assert "no_log" not in flakes[0]


def test_scans_follow_the_trend_and_quarantine_date_rules(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(
        _state(
            flakes=[
                _flake(date="2026-08-01T03:04:05", sig="boom\nbang"),
                _flake(job_id="6", date="2026-08-02", sig="  "),
                _flake(job_id="7", date="2026-08-02", sig=None, no_log=True),
                _flake(job_id="8", date="2026-08-03", sig="plain"),
            ]
        )  # type: ignore[arg-type]
    )
    # Trend strips the newline and keeps the day of a timestamp. A blank
    # signature and a missing one are ignored. Quarantine keeps the blank
    # signature, because it is not empty, and drops the timestamp.
    assert [(point.signature, point.day) for point in store.trend_points()] == [
        ("boom bang", "2026-08-01"),
        ("plain", "2026-08-03"),
    ]
    assert [(hit.signature, hit.day) for hit in store.quarantine_hits()] == [
        ("  ", "2026-08-02"),
        ("plain", "2026-08-03"),
    ]
    assert store.trend_points("2026-08-01", "2026-08-01")[0].signature == "boom bang"
    assert store.trend_points("2026-08-03", "2026-08-03")[0].signature == "plain"
    assert store.quarantine_hits("2026-08-02", "2026-08-02")[0].signature == "  "
    groups = {group.signature: group for group in store.signature_groups()}
    assert groups["boom\nbang"].count == 1
    assert groups["  "].count == 1
    assert groups[None].count == 1
    assert store.flakes_with_signature(None)[0]["job_id"] == "7"
    with pytest.raises(StoreError, match="after"):
        store.trend_points("2026-08-04", "2026-08-01")
    with pytest.raises(StoreError, match="YYYY-MM-DD"):
        store.quarantine_hits("08-01", None)


def test_a_non_string_signature_is_refused_by_the_group_queries(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(_state(flakes=[_flake(sig=5)]))  # type: ignore[arg-type]
    loaded = store.load()
    assert loaded["flakes"][0]["sig"] == 5
    with pytest.raises(StoreError, match="not a string"):
        store.signature_groups()
    with pytest.raises(StoreError, match="not a string"):
        store.quarantine_hits()
    with pytest.raises(StoreError, match="not a string"):
        store.flakes_with_signature("not ok |N| podman healthcheck")
    # Trend never grouped a non-string, so the window scan still answers.
    assert store.trend_points() == ()
    result = store.check()
    assert not result.ok
    assert any("not a string" in problem for problem in result.problems)


def test_json_and_sqlite_scans_agree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLAKETRIAGE_STORE", raising=False)
    state = _state(
        flakes=[
            _flake(),
            _flake(job_id="6", date="2026-08-08", sig="not ok |N| podman healthcheck"),
            _flake(job_id="7", sig=None, no_log=True),
        ]
    )
    save_state(state)  # type: ignore[arg-type]
    json_store = JsonStore()
    sqlite_store = SqliteStore(tmp_path / "corpus.sqlite")
    sqlite_store.save(state)  # type: ignore[arg-type]
    assert sqlite_store.trend_points("2026-08-01", "2026-08-08") == json_store.trend_points(
        "2026-08-01", "2026-08-08"
    )
    assert sqlite_store.quarantine_hits() == json_store.quarantine_hits()
    assert sqlite_store.run_days() == json_store.run_days()
    assert sqlite_store.signature_groups() == json_store.signature_groups()
    assert sqlite_store.flakes_with_signature(None) == json_store.flakes_with_signature(None)


def test_the_real_corpus_round_trips_and_matches_the_commands(tmp_path: Path) -> None:
    raw = json.loads(CORPUS.read_text(encoding="utf-8"))
    store = SqliteStore(tmp_path / "corpus.sqlite")
    store.save(raw)
    loaded = store.load()
    assert corpus_text(loaded) == corpus_text(raw)
    assert len(loaded["runs"]) == 3522
    assert len(loaded["flakes"]) == 1257
    assert sum(flake["oracle"] == "rerun" for flake in loaded["flakes"]) == 1196
    assert sum(flake["oracle"] == "corroborated" for flake in loaded["flakes"]) == 61
    grouped, _ignored = _group(loaded["flakes"])
    counted: Counter[tuple[str, str]] = Counter()
    for signature, days in grouped.items():
        for day in days:
            counted[(signature, day.isoformat())] += 1
    assert counted == Counter((point.signature, point.day) for point in store.trend_points())
    report = build_report(loaded, [], date(2026, 8, 20))
    rows = [row for bucket in report.buckets for row in bucket.rows]
    groups = {group.signature: group for group in store.signature_groups()}
    assert {row.signature for row in rows} == set(groups)
    for row in rows:
        group = groups[row.signature]
        assert group.count == row.count
        assert group.rerun == row.rerun
        assert group.corroborated == row.corroborated
        assert group.first_date == row.start
        assert group.last_date == row.end
        assert row.jobs == tuple(sorted({_job_name(job) for job in group.jobs} - {""}))
    canonical = loaded
    assert store.quarantine_hits() == quarantine_hits_from(canonical["flakes"], None, None)
    assert store.run_days() == run_days_from(canonical["runs"], None, None)
    assert store.signature_groups() == signature_groups_from(canonical["flakes"])
    assert store.trend_points() == trend_points_from(canonical["flakes"], None, None)
    result = store.check()
    assert result.ok, result.problems
    assert result.storage_schema == LATEST
    assert result.runs == 3522
    assert any("flakes_window" in plan for plan in result.plans)
    assert any("flakes_trend" in plan for plan in result.plans)
    assert any("flakes_quarantine" in plan for plan in result.plans)
    assert any("flakes_report" in plan for plan in result.plans)


def test_migrations_are_forward_only_and_recorded(tmp_path: Path) -> None:
    path = tmp_path / "corpus.sqlite"
    conn = connect(path)
    applied = apply_pending(conn, through=1)
    assert applied == (1,)
    assert current_version(conn) == 1
    assert "flakes_trend" not in index_names(conn)
    assert apply_pending(conn) == (2,)
    assert current_version(conn) == LATEST
    assert apply_pending(conn) == ()
    assert apply_pending(conn, through=1) == ()
    assert "flakes_trend" in index_names(conn)
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (9, 'future', 'x')"
    )
    conn.execute("PRAGMA user_version = 9")
    with pytest.raises(StoreError, match="understands 2"):
        apply_pending(conn)
    conn.close()
    store = SqliteStore(path)
    with pytest.raises(StoreError, match="expects 2"):
        store.load()
    result = store.check()
    assert not result.ok
    assert any("schema is 9" in problem for problem in result.problems)


def test_a_schema_created_by_migrate_loads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "corpus.sqlite"
    store = SqliteStore(path)
    assert store.migrate_schema() == (1, 2)
    assert store.load() == empty_state()
    assert store.check().ok


def test_check_reports_a_tampered_column_and_a_dropped_index(tmp_path: Path) -> None:
    path = tmp_path / "corpus.sqlite"
    store = SqliteStore(path)
    store.save(_state())  # type: ignore[arg-type]
    conn = connect(path)
    conn.execute("UPDATE flakes SET day = '1999-01-01' WHERE position = 0")
    conn.close()
    tampered = store.check()
    assert not tampered.ok
    assert any("column day" in problem for problem in tampered.problems)

    store.save(_state())  # type: ignore[arg-type]
    conn = connect(path)
    conn.execute("DROP INDEX flakes_trend")
    conn.close()
    dropped = store.check()
    assert any("missing index flakes_trend" in problem for problem in dropped.problems)

    conn = connect(path)
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    # The index is still missing, and the header no longer matches the table.
    drifted = store.check()
    assert any("user_version is 1" in problem for problem in drifted.problems)


def test_a_failed_save_keeps_the_previous_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteStore(tmp_path / "corpus.sqlite")
    first = _state()
    store.save(first)  # type: ignore[arg-type]
    expected = corpus_text(store.load())

    def boom(_conn: sqlite3.Connection, _rows: object) -> None:
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr(sqlite_store, "_write_flakes", boom)
    with pytest.raises(StoreError, match="disk"):
        store.save(_state(flakes=[_flake(job_id="99")]))  # type: ignore[arg-type]
    assert corpus_text(store.load()) == expected


def test_wal_readers_see_a_snapshot_and_a_second_writer_waits(tmp_path: Path) -> None:
    path = tmp_path / "corpus.sqlite"
    store = SqliteStore(path)
    store.save(_state(flakes=[_flake()]))  # type: ignore[arg-type]
    reader = connect(path)
    mode = reader.execute("PRAGMA journal_mode").fetchone()
    sync = reader.execute("PRAGMA synchronous").fetchone()
    assert mode is not None and mode[0] == "wal"
    assert sync is not None and sync[0] == 2
    reader.execute("BEGIN")
    assert reader.execute("SELECT COUNT(*) FROM flakes").fetchone()[0] == 1
    store.save(_state(flakes=[_flake(), _flake(job_id="6")]))  # type: ignore[arg-type]
    assert reader.execute("SELECT COUNT(*) FROM flakes").fetchone()[0] == 1
    reader.execute("ROLLBACK")
    reader.close()
    assert store.row_counts()[1] == 2

    release = threading.Event()
    started = threading.Event()

    def hold() -> None:
        held = connect(path)
        held.execute("BEGIN IMMEDIATE")
        started.set()
        assert release.wait(5)
        held.execute("ROLLBACK")
        held.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert started.wait(5)
    timer = threading.Timer(0.2, release.set)
    timer.start()
    store.save(_state(flakes=[_flake(job_id="7")]))  # type: ignore[arg-type]
    thread.join(5)
    timer.cancel()
    assert not thread.is_alive()
    assert store.row_counts()[1] == 1


def test_vacuum_keeps_the_rows_and_a_directory_is_not_a_database(tmp_path: Path) -> None:
    path = tmp_path / "corpus.sqlite"
    store = SqliteStore(path)
    store.save(_state())  # type: ignore[arg-type]
    before = corpus_text(store.load())
    # Touch the WAL so the size includes it, then compact.
    connect(path).close()
    result = store.vacuum()
    assert not result.skipped
    assert result.bytes_before >= 0
    assert database_bytes(path) == result.bytes_after
    assert corpus_text(store.load()) == before
    missing = SqliteStore(tmp_path / "absent.sqlite")
    assert missing.vacuum().skipped
    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(StoreError, match="directory"):
        SqliteStore(directory).save(empty_state())
    empty = tmp_path / "empty.sqlite"
    empty.write_bytes(b"")
    with pytest.raises(StoreError, match="empty"):
        SqliteStore(empty).load()
    assert "empty" in SqliteStore(empty).check().problems[0]


def test_load_state_uses_sqlite_when_asked_and_leaves_json_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLAKETRIAGE_STORE", "sqlite")
    save_state(_state())  # type: ignore[arg-type]
    from flaketriage.paths import corpus_path
    from flaketriage.storage.config import load_config

    assert not corpus_path().exists()
    assert load_config().path.is_file()
    assert load_state()["flakes"][0]["job_id"] == "5"
    assert load_state()["schema"] == 2


def test_json_check_accepts_a_v1_file_and_vacuum_rewrites_it(workspace: Path) -> None:
    destination = workspace / "data" / "corpus.json"
    destination.parent.mkdir(parents=True)
    destination.write_text(CORPUS.read_text(encoding="utf-8"), encoding="utf-8")
    store = JsonStore()
    checked = store.check()
    assert checked.ok
    assert checked.canonical is False
    assert checked.flakes == 1257
    vacuumed = store.vacuum()
    assert not vacuumed.skipped
    assert vacuumed.bytes_after != vacuumed.bytes_before
    again = store.check()
    assert again.canonical is True
    assert corpus_text(store.load()) == destination.read_text(encoding="utf-8")


def test_json_check_names_a_corrupt_file(workspace: Path) -> None:
    path = workspace / "data" / "corpus.json"
    path.parent.mkdir(parents=True)
    path.write_text("[", encoding="utf-8")
    broken = JsonStore().check()
    assert not broken.ok
    assert "not valid JSON" in broken.problems[0]
    # A JSON number is not a corpus object. An empty list is falsy and
    # migrates as an empty corpus, so it is not the case this asserts.
    path.write_text("1", encoding="utf-8")
    assert any("cannot be migrated" in problem for problem in JsonStore().check().problems)
    path.write_bytes(b"\xff")
    assert any("utf-8" in problem for problem in JsonStore().check().problems)
    with pytest.raises(StoreError, match="cannot be vacuumed"):
        JsonStore().vacuum()
