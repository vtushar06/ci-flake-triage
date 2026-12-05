"""Sqlite corpus.

The file is the same schema-2 document as ``data/corpus.json``: one JSON
object per run and per flake, so export is the canonical JSON and not a
second encoding. Columns beside the document are there so a trend window,
a quarantine scan, and a signature rollup do not parse every object.
``store check`` rebuilds those scans from the documents and fails if an
index disagrees.

Writes take one ``BEGIN IMMEDIATE`` transaction. ``journal_mode=WAL`` lets
another process keep reading the previous snapshot while that transaction
commits. ``synchronous=FULL`` waits for the WAL to be on disk before
``save`` returns, which is the same durability the JSON writer gets from
fsync-before-replace. A crash mid-save leaves the previous corpus in place.

Connections are short-lived. A :class:`SqliteStore` holds a path, not a
connection, so two commands in one process do not share a transaction.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar, cast

from ..paths import corpus_path
from ..store import SCHEMA, empty_state, migrate
from ..types import Corpus, Flake
from .errors import StoreError
from .protocol import (
    CheckResult,
    QuarantineHit,
    RunDay,
    SignatureGroup,
    TrendPoint,
    VacuumResult,
)
from .rows import (
    dump_document,
    flake_columns,
    flakes_with_signature_from,
    load_document,
    meta_items,
    order_groups,
    quarantine_hits_from,
    require_window,
    run_columns,
    run_days_from,
    signature_groups_from,
    trend_points_from,
)
from .schema import INDEXES, LATEST, apply_pending, current_version, index_names, user_version

_META_KEYS = ("corpus_schema", "repo", "workflow", "extras")
_COLUMN_LIMIT = 5
_T = TypeVar("_T")


class _Absent(Exception):
    """The database file is not there. Callers turn this into an empty result."""


_INSERT_RUNS = (
    "INSERT INTO runs (position, run_id, attempts, created, created_day, document) "
    "VALUES (:position, :run_id, :attempts, :created, :created_day, :document)"
)
_INSERT_FLAKES = (
    "INSERT INTO flakes ("
    "position, run_id, job_id, job, date, day, oracle, sig, trend_sig, raw_text, "
    "sig_ok, document"
    ") VALUES ("
    ":position, :run_id, :job_id, :job, :date, :day, :oracle, :sig, :trend_sig, "
    ":raw_text, :sig_ok, :document)"
)


def connect(path: Path) -> sqlite3.Connection:
    """Open ``path``, creating it and its parent, and set the durability pragmas.

    The connection is in autocommit mode (``isolation_level=None``) so the
    explicit ``BEGIN IMMEDIATE`` around a save is the only transaction.
    """
    if path.exists() and not path.is_file():
        raise StoreError(f"{path} is a directory")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoreError(f"could not create {path.parent}: {exc.strerror or exc}") from exc
    try:
        conn = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    except sqlite3.Error as exc:
        raise StoreError(f"{path}: {exc}") from exc
    conn.row_factory = sqlite3.Row
    # Each pragma is its own statement. journal_mode and synchronous return a
    # row; fetch it so the statement is finished before the next one starts.
    conn.execute("PRAGMA foreign_keys = ON").fetchall()
    conn.execute("PRAGMA journal_mode = WAL").fetchall()
    conn.execute("PRAGMA synchronous = FULL").fetchall()
    conn.execute("PRAGMA busy_timeout = 5000").fetchall()
    return conn


@contextmanager
def open_db(path: Path) -> Iterator[sqlite3.Connection]:
    """Connect and close. An uncommitted transaction is rolled back on close."""
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def database_bytes(path: Path) -> int:
    """Size of the database plus its WAL and shared-memory files, if present."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        try:
            total += candidate.stat().st_size
        except OSError:
            continue
    return total


def trend_sql(start: str | None, end: str | None) -> tuple[str, tuple[str, ...]]:
    """Occurrences trend counts. A bounded window seeks ``flakes_window``.

    The ``IS NOT NULL`` tests are the partial index's own predicate. Sqlite
    will not use that index without them.
    """
    clauses = ["trend_sig IS NOT NULL", "day IS NOT NULL"]
    params: list[str] = []
    index = "flakes_trend"
    if start is not None or end is not None:
        index = "flakes_window"
    if start is not None:
        clauses.append("day >= ?")
        params.append(start)
    if end is not None:
        clauses.append("day <= ?")
        params.append(end)
    sql = (
        f"SELECT trend_sig, day FROM flakes INDEXED BY {index} "
        f"WHERE {' AND '.join(clauses)} ORDER BY trend_sig, day, position"
    )
    return sql, tuple(params)


def quarantine_sql(start: str | None, end: str | None) -> tuple[str, tuple[str, ...]]:
    """Non-empty signatures on a plain calendar day. ``date = day`` drops timestamps.

    The ``sig`` and ``day`` tests are the partial index's predicate, which
    sqlite requires before it will use ``flakes_quarantine``.
    """
    clauses = ["sig IS NOT NULL", "sig != ''", "day IS NOT NULL", "date = day"]
    params: list[str] = []
    if start is not None:
        clauses.append("day >= ?")
        params.append(start)
    if end is not None:
        clauses.append("day <= ?")
        params.append(end)
    sql = (
        "SELECT sig, day, job, raw_text FROM flakes INDEXED BY flakes_quarantine "
        f"WHERE {' AND '.join(clauses)} ORDER BY day, sig, position"
    )
    return sql, tuple(params)


def runs_sql(start: str | None, end: str | None) -> tuple[str, tuple[str, ...]]:
    """Runs whose stored ``created`` is exactly a calendar day inside the window."""
    clauses = ["created_day IS NOT NULL", "created = created_day"]
    params: list[str] = []
    if start is not None:
        clauses.append("created_day >= ?")
        params.append(start)
    if end is not None:
        clauses.append("created_day <= ?")
        params.append(end)
    sql = (
        "SELECT run_id, created, created_day FROM runs INDEXED BY runs_day "
        f"WHERE {' AND '.join(clauses)} ORDER BY created_day, position"
    )
    return sql, tuple(params)


def report_sql() -> tuple[str, tuple[object, ...]]:
    """Per-signature count, oracle split, and first and last stored date."""
    sql = (
        "SELECT sig, COUNT(*) AS count, "
        "SUM(CASE WHEN oracle = 'rerun' THEN 1 ELSE 0 END) AS rerun, "
        "SUM(CASE WHEN oracle = 'corroborated' THEN 1 ELSE 0 END) AS corroborated, "
        "MIN(date) AS first_date, MAX(date) AS last_date "
        "FROM flakes INDEXED BY flakes_report GROUP BY sig"
    )
    return sql, ()


def jobs_sql() -> tuple[str, tuple[object, ...]]:
    """Distinct non-empty job names for each signature."""
    sql = "SELECT sig, job FROM flakes INDEXED BY flakes_sig_job WHERE job != '' GROUP BY sig, job"
    return sql, ()


def signature_sql(signature: str | None) -> tuple[str, tuple[object, ...]]:
    """Documents for one signature, in corpus order. None matches SQL NULL."""
    if signature is None:
        sql = (
            "SELECT document FROM flakes INDEXED BY flakes_sig_position "
            "WHERE sig IS NULL ORDER BY position"
        )
        return sql, ()
    sql = (
        "SELECT document FROM flakes INDEXED BY flakes_sig_position WHERE sig = ? ORDER BY position"
    )
    return sql, (signature,)


def bad_signature_sql() -> tuple[str, tuple[object, ...]]:
    """Rows whose signature is not text. Usually empty; the read refuses if not."""
    sql = "SELECT sig_ok FROM flakes INDEXED BY flakes_bad_sig WHERE sig_ok = 0"
    return sql, ()


def runs_load_sql() -> tuple[str, tuple[object, ...]]:
    """Every run, in the order the JSON object stored them."""
    sql = (
        "SELECT run_id, attempts, created, created_day, document "
        "FROM runs INDEXED BY runs_position ORDER BY position"
    )
    return sql, ()


def _query_plans() -> tuple[tuple[str, str, str, tuple[object, ...]], ...]:
    """Each indexed read, and the index its plan has to name."""
    specs = (
        ("trend", "flakes_trend", trend_sql(None, None)),
        ("trend-window", "flakes_window", trend_sql("2026-01-01", "2026-01-07")),
        ("quarantine", "flakes_quarantine", quarantine_sql(None, None)),
        ("quarantine-window", "flakes_quarantine", quarantine_sql("2026-01-01", "2026-01-07")),
        ("runs", "runs_day", runs_sql(None, None)),
        ("runs-window", "runs_day", runs_sql("2026-01-01", "2026-01-07")),
        ("report", "flakes_report", report_sql()),
        ("report-jobs", "flakes_sig_job", jobs_sql()),
        ("signature", "flakes_sig_position", signature_sql("example")),
        ("signature-missing", "flakes_sig_position", signature_sql(None)),
        ("runs-load", "runs_position", runs_load_sql()),
        ("bad-signature", "flakes_bad_sig", bad_signature_sql()),
    )
    return tuple((label, index, sql, params) for label, index, (sql, params) in specs)


class SqliteStore:
    """A corpus database at ``path``. The file is created on save or migrate, not on load."""

    backend: str = "sqlite"

    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def exists(self) -> bool:
        return self._path.is_file()

    def _empty_file(self) -> bool:
        # sqlite3.connect would turn a zero-byte file into a new database.
        # A read must not do that.
        return self._path.is_file() and self._path.stat().st_size == 0

    def load(self) -> Corpus:
        if self._empty_file():
            raise StoreError(f"{self._path} is empty")
        if not self.exists():
            return empty_state()
        with open_db(self._path) as conn:
            try:
                _require_current(conn)
                return _load_conn(conn)
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc

    def save(self, state: Corpus) -> None:
        canonical = migrate(state)
        with open_db(self._path) as conn:
            try:
                apply_pending(conn)
                _replace(conn, canonical)
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc

    def migrate_schema(self) -> tuple[int, ...]:
        with open_db(self._path) as conn:
            try:
                return apply_pending(conn)
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc

    def row_counts(self) -> tuple[int, int]:
        if not self.exists() or self._empty_file():
            return (0, 0)
        with open_db(self._path) as conn:
            try:
                version = current_version(conn)
                if version == 0:
                    return (0, 0)
                if version > LATEST:
                    raise StoreError(
                        f"database schema is {version}; this flaketriage understands {LATEST}"
                    )
                runs = conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()
                flakes = conn.execute("SELECT COUNT(*) AS n FROM flakes").fetchone()
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc
        if runs is None or flakes is None:
            raise StoreError(f"{self._path}: row count returned no row")
        return (_integer(runs["n"], "runs"), _integer(flakes["n"], "flakes"))

    def trend_points(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[TrendPoint, ...]:
        start, end = require_window(start, end)
        try:
            return self._rows(lambda conn: _trend_points(conn, start, end))
        except _Absent:
            return ()

    def quarantine_hits(
        self, start: str | None = None, end: str | None = None
    ) -> tuple[QuarantineHit, ...]:
        start, end = require_window(start, end)
        try:
            return self._rows(lambda conn: _quarantine_hits(conn, start, end))
        except _Absent:
            return ()

    def run_days(self, start: str | None = None, end: str | None = None) -> tuple[RunDay, ...]:
        start, end = require_window(start, end)
        try:
            return self._rows(lambda conn: _run_days(conn, start, end))
        except _Absent:
            return ()

    def signature_groups(self) -> tuple[SignatureGroup, ...]:
        try:
            return self._rows(_signature_groups)
        except _Absent:
            return ()

    def flakes_with_signature(self, signature: str | None) -> tuple[Flake, ...]:
        if signature is not None and not isinstance(signature, str):
            raise StoreError("signature must be a string or None")
        try:
            return self._rows(lambda conn: _flakes_with_signature(conn, signature))
        except _Absent:
            return ()

    def check(self) -> CheckResult:
        if self._empty_file():
            return _failed(self._path, ("database is empty",))
        try:
            return self._check()
        except StoreError as exc:
            return _failed(self._path, (str(exc),))
        except sqlite3.DatabaseError as exc:
            return _failed(self._path, (f"database is unreadable: {exc}",))

    def vacuum(self) -> VacuumResult:
        if self._empty_file():
            raise StoreError(f"{self._path} is empty")
        if not self.exists():
            return VacuumResult(self.backend, str(self._path), 0, 0, True)
        before = database_bytes(self._path)
        with open_db(self._path) as conn:
            try:
                apply_pending(conn)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                conn.execute("VACUUM")
                conn.execute("PRAGMA optimize").fetchall()
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc
        return VacuumResult(
            self.backend, str(self._path), before, database_bytes(self._path), False
        )

    def _rows(self, query: Callable[[sqlite3.Connection], _T]) -> _T:
        if self._empty_file():
            raise StoreError(f"{self._path} is empty")
        if not self.exists():
            raise _Absent
        with open_db(self._path) as conn:
            try:
                _require_current(conn)
                return query(conn)
            except sqlite3.Error as exc:
                raise StoreError(f"{self._path}: {exc}") from exc

    def _check(self) -> CheckResult:
        if not self.exists():
            problems = _missing_database_problems()
            return CheckResult(
                self.backend,
                str(self._path),
                None,
                None,
                0,
                0,
                None,
                tuple(problems),
                (),
            )
        with open_db(self._path) as conn:
            problems = []
            integrity = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                problems.append("integrity_check: " + "; ".join(integrity[:5]))
            version = current_version(conn)
            header = user_version(conn)
            if version != header:
                problems.append(f"user_version is {header}; schema_migrations says {version}")
            if version != LATEST:
                problems.append(
                    f"database schema is {version}; this flaketriage expects {LATEST}; "
                    "run flaketriage store migrate"
                )
                runs, flakes = _counts_if_possible(conn, version)
                return CheckResult(
                    self.backend,
                    str(self._path),
                    None,
                    version,
                    runs,
                    flakes,
                    None,
                    tuple(problems),
                    (),
                )
            present = index_names(conn)
            missing = [name for name in INDEXES if name not in present]
            for name in missing:
                problems.append(f"missing index {name}")
            plans, plan_problems = _explain(conn, present)
            problems.extend(plan_problems)
            if missing or plan_problems:
                runs, flakes = _counts_if_possible(conn, version)
                return _checked(self._path, version, runs, flakes, problems, plans)
            problems.extend(_column_problems(conn))
            state = _load_conn(conn)
            problems.extend(_scan_problems(conn, state))
            problems.extend(_empty_sqlite_with_json(len(state["runs"]), len(state["flakes"])))
            schema = state.get("schema")
            corpus_schema = (
                schema if isinstance(schema, int) and not isinstance(schema, bool) else None
            )
            if corpus_schema != SCHEMA:
                problems.append(f"corpus schema is {schema!r}; expected {SCHEMA}")
            return CheckResult(
                self.backend,
                str(self._path),
                corpus_schema,
                version,
                len(state["runs"]),
                len(state["flakes"]),
                True,
                tuple(problems),
                tuple(plans),
            )


def _require_current(conn: sqlite3.Connection) -> None:
    version = current_version(conn)
    if version != LATEST:
        raise StoreError(
            f"database schema is {version}; this flaketriage expects {LATEST}; "
            "run flaketriage store migrate"
        )


def _replace(conn: sqlite3.Connection, state: Corpus) -> None:
    """Replace every row. The previous rows stay visible until this commits."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM flakes")
        conn.execute("DELETE FROM runs")
        conn.execute("DELETE FROM meta")
        conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", meta_items(state))
        _write_runs(conn, _run_rows(state))
        _write_flakes(conn, _flake_rows(state))
        conn.execute("COMMIT")
    except Exception:
        _rollback(conn)
        raise


def _rollback(conn: sqlite3.Connection) -> None:
    with contextlib.suppress(sqlite3.Error):
        conn.execute("ROLLBACK")


def _run_rows(state: Corpus) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for position, (run_id, record) in enumerate(state["runs"].items()):
        columns = run_columns(record)
        rows.append(
            {
                "position": position,
                "run_id": str(run_id),
                "attempts": columns["attempts"],
                "created": columns["created"],
                "created_day": columns["created_day"],
                "document": dump_document(record),
            }
        )
    return rows


def _flake_rows(state: Corpus) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for position, flake in enumerate(state["flakes"]):
        columns = flake_columns(flake)
        rows.append({"position": position, **columns, "document": dump_document(flake)})
    return rows


def _write_runs(conn: sqlite3.Connection, rows: Sequence[Mapping[str, object]]) -> None:
    conn.executemany(_INSERT_RUNS, rows)


def _write_flakes(conn: sqlite3.Connection, rows: Sequence[Mapping[str, object]]) -> None:
    conn.executemany(_INSERT_FLAKES, rows)


def _load_conn(conn: sqlite3.Connection) -> Corpus:
    # migrate creates the tables before any save. That database is an empty
    # corpus, not a corrupt one: there is nothing to put in meta yet.
    meta_count = conn.execute("SELECT COUNT(*) AS n FROM meta").fetchone()
    if meta_count is None or meta_count["n"] == 0:
        run_count = conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()
        flake_count = conn.execute("SELECT COUNT(*) AS n FROM flakes").fetchone()
        run_n = 0 if run_count is None else _integer(run_count["n"], "runs")
        flake_n = 0 if flake_count is None else _integer(flake_count["n"], "flakes")
        if run_n == 0 and flake_n == 0:
            return empty_state()
        raise StoreError("database is missing meta")
    meta = _load_meta(conn)
    runs: dict[str, Any] = {}
    sql, params = runs_load_sql()
    for row in conn.execute(sql, params):
        run_id = _text(row, "run_id")
        runs[run_id] = load_document(_text(row, "document"), what=f"run {run_id}")
    flakes: list[Any] = []
    for row in conn.execute(
        "SELECT position, document FROM flakes ORDER BY position",
    ):
        position = row["position"]
        flakes.append(load_document(_text(row, "document"), what=f"flake {position}"))
    try:
        schema = json.loads(meta["corpus_schema"])
        repo = json.loads(meta["repo"])
        workflow = json.loads(meta["workflow"])
        extras = json.loads(meta["extras"])
    except json.JSONDecodeError as exc:
        raise StoreError("meta value is not valid JSON") from exc
    if not isinstance(extras, dict):
        raise StoreError("meta extras is not an object")
    state: dict[str, Any] = {
        "schema": schema,
        "repo": repo,
        "workflow": workflow,
        "runs": runs,
        "flakes": flakes,
    }
    state.update(extras)
    return migrate(state)


def _load_meta(conn: sqlite3.Connection) -> dict[str, str]:
    found: dict[str, str] = {}
    for row in conn.execute("SELECT key, value FROM meta"):
        found[str(row["key"])] = _text(row, "value")
    missing = [key for key in _META_KEYS if key not in found]
    if missing:
        names = ", ".join(repr(key) for key in missing)
        raise StoreError(f"database is missing meta key {names}")
    return found


def _trend_points(
    conn: sqlite3.Connection, start: str | None, end: str | None
) -> tuple[TrendPoint, ...]:
    sql, params = trend_sql(start, end)
    points: list[TrendPoint] = []
    for row in conn.execute(sql, params):
        points.append(TrendPoint(_text(row, "trend_sig"), _text(row, "day")))
    return tuple(points)


def _quarantine_hits(
    conn: sqlite3.Connection, start: str | None, end: str | None
) -> tuple[QuarantineHit, ...]:
    _refuse_bad_signatures(conn)
    sql, params = quarantine_sql(start, end)
    hits: list[QuarantineHit] = []
    for row in conn.execute(sql, params):
        hits.append(
            QuarantineHit(
                signature=_text(row, "sig"),
                day=_text(row, "day"),
                job=_text(row, "job"),
                raw=_text(row, "raw_text"),
            )
        )
    return tuple(hits)


def _run_days(conn: sqlite3.Connection, start: str | None, end: str | None) -> tuple[RunDay, ...]:
    sql, params = runs_sql(start, end)
    days: list[RunDay] = []
    for row in conn.execute(sql, params):
        days.append(RunDay(_text(row, "run_id"), _text(row, "created"), _text(row, "created_day")))
    return tuple(days)


def _signature_groups(conn: sqlite3.Connection) -> tuple[SignatureGroup, ...]:
    _refuse_bad_signatures(conn)
    sql, params = report_sql()
    partial: dict[str | None, tuple[int, int, int, int, str, str]] = {}
    for row in conn.execute(sql, params):
        signature = _optional_text(row, "sig")
        count = _integer(row["count"], "signature count")
        rerun = _integer(row["rerun"], "rerun count")
        corroborated = _integer(row["corroborated"], "corroborated count")
        partial[signature] = (
            count,
            rerun,
            corroborated,
            count - rerun - corroborated,
            _text(row, "first_date"),
            _text(row, "last_date"),
        )
    jobs: dict[str | None, set[str]] = {}
    job_sql, job_params = jobs_sql()
    for row in conn.execute(job_sql, job_params):
        signature = _optional_text(row, "sig")
        jobs.setdefault(signature, set()).add(_text(row, "job"))
    built: list[SignatureGroup] = []
    for signature, fields in partial.items():
        count, rerun, corroborated, other, first, last = fields
        built.append(
            SignatureGroup(
                signature=signature,
                count=count,
                rerun=rerun,
                corroborated=corroborated,
                other=other,
                first_date=first,
                last_date=last,
                jobs=tuple(sorted(jobs.pop(signature, set()))),
            )
        )
    if jobs:
        raise StoreError("a job was indexed without a signature group")
    return order_groups(built)


def _flakes_with_signature(conn: sqlite3.Connection, signature: str | None) -> tuple[Flake, ...]:
    _refuse_bad_signatures(conn)
    sql, params = signature_sql(signature)
    found: list[Flake] = []
    for row in conn.execute(sql, params):
        document = load_document(_text(row, "document"), what="flake")
        found.append(cast(Flake, document))
    return tuple(found)


def _refuse_bad_signatures(conn: sqlite3.Connection) -> None:
    sql, params = bad_signature_sql()
    found = conn.execute(sql, params).fetchone()
    if found is not None:
        raise StoreError("a flake signature is not a string")


def _explain(conn: sqlite3.Connection, present: frozenset[str]) -> tuple[list[str], list[str]]:
    plans: list[str] = []
    problems: list[str] = []
    for label, index, sql, params in _query_plans():
        if index not in present:
            continue
        try:
            rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
        except sqlite3.DatabaseError as exc:
            problems.append(f"{label} query failed: {exc}")
            continue
        details = [f"{label}: {row['detail']}" for row in rows]
        plans.extend(details)
        if not any(index in detail for detail in details):
            problems.append(f"{label} query did not use index {index}")
    return plans, problems


def _column_problems(conn: sqlite3.Connection) -> list[str]:
    problems: list[str] = []
    for row in conn.execute(
        "SELECT position, run_id, job_id, job, date, day, oracle, sig, trend_sig, "
        "raw_text, sig_ok, document FROM flakes ORDER BY position"
    ):
        what = f"flake {row['position']}"
        try:
            document = load_document(_text(row, "document"), what=what)
        except StoreError as exc:
            problems.append(str(exc))
            if len(problems) >= _COLUMN_LIMIT:
                return problems
            continue
        expected = flake_columns(document)
        _compare_columns(problems, what, row, expected)
        if len(problems) >= _COLUMN_LIMIT:
            return problems
    sql, params = runs_load_sql()
    for row in conn.execute(sql, params):
        run_id = _text(row, "run_id")
        try:
            document = load_document(_text(row, "document"), what=f"run {run_id}")
        except StoreError as exc:
            problems.append(str(exc))
            if len(problems) >= _COLUMN_LIMIT:
                return problems
            continue
        _compare_columns(problems, f"run {run_id}", row, run_columns(document))
        if len(problems) >= _COLUMN_LIMIT:
            return problems
    return problems


def _compare_columns(
    problems: list[str],
    what: str,
    row: sqlite3.Row,
    expected: Mapping[str, object],
) -> None:
    for key, want in expected.items():
        stored = row[key]
        if stored != want:
            problems.append(f"{what} column {key} is {stored!r}; document has {want!r}")
            if len(problems) >= _COLUMN_LIMIT:
                return


def _scan_problems(conn: sqlite3.Connection, state: Corpus) -> list[str]:
    flakes = state["flakes"]
    problems: list[str] = []
    try:
        py_trend = trend_points_from(flakes, None, None)
        py_quarantine = quarantine_hits_from(flakes, None, None)
        py_runs = run_days_from(state["runs"], None, None)
        py_groups = signature_groups_from(flakes)
    except StoreError as exc:
        problems.append(str(exc))
        return problems
    _differ(problems, "trend", _trend_points(conn, None, None), py_trend)
    _differ(problems, "quarantine", _quarantine_hits(conn, None, None), py_quarantine)
    _differ(problems, "runs", _run_days(conn, None, None), py_runs)
    _differ(problems, "signature groups", _signature_groups(conn), py_groups)
    if py_trend:
        day = py_trend[0].day
        _differ(
            problems,
            "trend window",
            _trend_points(conn, day, day),
            trend_points_from(flakes, day, day),
        )
        bounded_hits = quarantine_hits_from(flakes, day, day)
        _differ(problems, "quarantine window", _quarantine_hits(conn, day, day), bounded_hits)
        _differ(
            problems,
            "runs window",
            _run_days(conn, day, day),
            run_days_from(state["runs"], day, day),
        )
    if py_groups:
        sample = py_groups[0].signature
        _differ(
            problems,
            "one signature",
            _flakes_with_signature(conn, sample),
            flakes_with_signature_from(flakes, sample),
        )
    return problems


def _differ(
    problems: list[str], name: str, stored: Sequence[object], derived: Sequence[object]
) -> None:
    if len(stored) != len(derived):
        problems.append(f"{name} index has {len(stored)} rows; documents have {len(derived)}")
        return
    for index, (left, right) in enumerate(zip(stored, derived, strict=True)):
        if left != right:
            problems.append(f"{name} index disagrees with the documents at row {index}")
            return


def _counts_if_possible(conn: sqlite3.Connection, version: int) -> tuple[int, int]:
    if version < 1:
        return (0, 0)
    try:
        runs = conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()
        flakes = conn.execute("SELECT COUNT(*) AS n FROM flakes").fetchone()
    except sqlite3.Error:
        return (0, 0)
    if runs is None or flakes is None:
        return (0, 0)
    return (_integer(runs["n"], "runs"), _integer(flakes["n"], "flakes"))


def _missing_database_problems() -> list[str]:
    return _empty_sqlite_with_json(0, 0)


def _empty_sqlite_with_json(runs: int, flakes: int) -> list[str]:
    if runs or flakes:
        return []
    path = corpus_path()
    if not path.is_file():
        return []
    try:
        state = migrate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError, TypeError, ValueError):
        return [f"{path} is not a corpus this check can compare"]
    json_runs = len(state["runs"])
    json_flakes = len(state["flakes"])
    if json_runs == 0 and json_flakes == 0:
        return []
    return [
        (
            f"{path} has {json_runs} runs and {json_flakes} flakes; "
            "the sqlite corpus is empty; run flaketriage store migrate"
        )
    ]


def _checked(
    path: Path,
    version: int,
    runs: int,
    flakes: int,
    problems: list[str],
    plans: list[str],
) -> CheckResult:
    return CheckResult(
        "sqlite",
        str(path),
        None,
        version,
        runs,
        flakes,
        None,
        tuple(problems),
        tuple(plans),
    )


def _failed(path: Path, problems: tuple[str, ...]) -> CheckResult:
    return CheckResult("sqlite", str(path), None, None, 0, 0, None, problems, ())


def _text(row: sqlite3.Row, key: str) -> str:
    value = row[key]
    if not isinstance(value, str):
        raise StoreError(f"column {key} is not text")
    return value


def _optional_text(row: sqlite3.Row, key: str) -> str | None:
    value = row[key]
    if value is None:
        return None
    if not isinstance(value, str):
        raise StoreError(f"column {key} is not text")
    return value


def _integer(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError(f"{what} is not an integer")
    return value
