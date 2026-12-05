"""Sqlite schema versions.

Version 1 is the tables. Version 2 is the indexes the reads use. A
database remembers which versions it has applied in ``schema_migrations``
and in ``PRAGMA user_version``. ``store migrate`` applies the ones that
are missing. It does not rewrite rows: the documents from version 1 are
still the documents version 2 indexes.

Corpus schema 2 (the JSON document) is a different number, stored in the
``corpus_schema`` meta row. A storage migration does not change it.
"""

from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from .errors import StoreError

LATEST = 2

# Every name ``store check`` expects to see in a query plan.
INDEXES: tuple[str, ...] = (
    "flakes_trend",
    "flakes_window",
    "flakes_quarantine",
    "flakes_report",
    "flakes_sig_position",
    "flakes_sig_job",
    "runs_day",
    "runs_position",
    "flakes_bad_sig",
)


@dataclass(frozen=True, slots=True)
class Migration:
    """One forward step. Statements run in a single transaction."""

    version: int
    name: str
    statements: tuple[str, ...]


# Statements are one each so they can run inside the migration transaction.
# executescript would commit on its own and break that.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="core",
        statements=(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE runs (
                position INTEGER NOT NULL,
                run_id TEXT PRIMARY KEY,
                attempts INTEGER,
                created TEXT NOT NULL,
                created_day TEXT,
                document TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE flakes (
                position INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL,
                job_id TEXT NOT NULL,
                job TEXT NOT NULL,
                date TEXT NOT NULL,
                day TEXT,
                oracle TEXT NOT NULL,
                sig TEXT,
                trend_sig TEXT,
                raw_text TEXT NOT NULL,
                sig_ok INTEGER NOT NULL,
                document TEXT NOT NULL,
                UNIQUE (run_id, job_id)
            )
            """,
        ),
    ),
    Migration(
        version=2,
        name="query_indexes",
        statements=(
            # Trend's full history, in signature order. The partial index
            # holds only rows trend would count, so the scan does not read
            # a no-log flake or its document.
            """
            CREATE INDEX flakes_trend ON flakes (trend_sig, day, position)
            WHERE trend_sig IS NOT NULL AND day IS NOT NULL
            """,
            # A trend window bounded by day. The leading column is the day
            # so the range is a seek rather than a filter on flakes_trend.
            """
            CREATE INDEX flakes_window ON flakes (day, trend_sig, position)
            WHERE trend_sig IS NOT NULL AND day IS NOT NULL
            """,
            # Quarantine's numerator: signature, job, and raw inside a day
            # range, without parsing the document. ``date`` is in the index
            # so a timestamp (trend counts it, quarantine does not) can be
            # dropped with ``date = day``.
            """
            CREATE INDEX flakes_quarantine
            ON flakes (day, sig, job, raw_text, date, position)
            WHERE sig IS NOT NULL AND sig != '' AND day IS NOT NULL
            """,
            # Report's rollup: count, oracle split, first and last day,
            # grouped by the stored signature.
            """
            CREATE INDEX flakes_report ON flakes (sig, oracle, date)
            """,
            # One signature's documents, in corpus order.
            """
            CREATE INDEX flakes_sig_position ON flakes (sig, position)
            """,
            # The set of job names on each signature.
            """
            CREATE INDEX flakes_sig_job ON flakes (sig, job)
            """,
            # Quarantine's denominator: runs whose created day is in range.
            """
            CREATE INDEX runs_day ON runs (created_day, position, run_id, created)
            """,
            # load() walks runs in corpus order.
            """
            CREATE INDEX runs_position ON runs (position)
            """,
            # Signatures that are not text. The group and quarantine reads
            # refuse the corpus when this index is non-empty, instead of
            # counting those rows as "no signature".
            """
            CREATE INDEX flakes_bad_sig ON flakes (sig_ok) WHERE sig_ok = 0
            """,
        ),
    ),
)


def _versions_are_contiguous() -> None:
    found = tuple(migration.version for migration in MIGRATIONS)
    if found != tuple(range(1, len(MIGRATIONS) + 1)):
        raise RuntimeError("storage migrations must be numbered 1..N with no gaps")
    if MIGRATIONS[-1].version != LATEST:
        raise RuntimeError("LATEST must be the last storage migration")


_versions_are_contiguous()


def current_version(conn: sqlite3.Connection) -> int:
    """The highest applied migration, or 0 when the table does not exist."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    found = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    if found is None or found[0] is None:
        return 0
    return int(found[0])


def user_version(conn: sqlite3.Connection) -> int:
    """``PRAGMA user_version``. It tracks ``schema_migrations`` after a migrate."""
    row = conn.execute("PRAGMA user_version").fetchone()
    if row is None:
        return 0
    return int(row[0])


def apply_pending(conn: sqlite3.Connection, *, through: int | None = None) -> tuple[int, ...]:
    """Apply migrations with ``version > current`` and ``version <= through``.

    ``through`` defaults to :data:`LATEST`. A database newer than this
    build raises :class:`StoreError` instead of guessing. Applying an
    older ``through`` onto a newer database does nothing: this never
    downgrades.
    """
    current = current_version(conn)
    if current > LATEST:
        raise StoreError(f"database schema is {current}; this flaketriage understands {LATEST}")
    target = LATEST if through is None else through
    if isinstance(target, bool) or not isinstance(target, int) or target < 0 or target > LATEST:
        raise StoreError(f"unknown schema version {target}")
    applied: list[int] = []
    for migration in MIGRATIONS:
        if migration.version <= current:
            continue
        if migration.version > target:
            break
        _apply_one(conn, migration)
        applied.append(migration.version)
    return tuple(applied)


def _apply_one(conn: sqlite3.Connection, migration: Migration) -> None:
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in migration.statements:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (migration.version, migration.name, stamp),
        )
        conn.execute(f"PRAGMA user_version = {migration.version}")
        conn.execute("COMMIT")
    except Exception:
        _rollback(conn)
        raise


def _rollback(conn: sqlite3.Connection) -> None:
    with contextlib.suppress(sqlite3.Error):
        conn.execute("ROLLBACK")


def index_names(conn: sqlite3.Connection) -> frozenset[str]:
    """Index names currently in the database."""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    return frozenset(str(row[0]) for row in rows)
