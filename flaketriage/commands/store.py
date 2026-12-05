"""``store`` commands: migrate, export, vacuum, and check.

The corpus is JSON unless ``store.toml`` or ``FLAKETRIAGE_STORE`` says
sqlite. These commands are how a checkout moves between the two, and how
a person sees that the file they have is the file the tool can read.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..storage.config import load_config
from ..storage.errors import StoreError
from ..storage.ops import (
    MigrateResult,
    check_corpus,
    export_text,
    export_to,
    migrate_corpus,
    vacuum_corpus,
)
from ..storage.protocol import CheckResult


def register(subparsers: Any) -> None:
    """Add the ``store`` command and its four actions."""
    parser = subparsers.add_parser(
        "store",
        help="migrate, export, check, or vacuum the corpus",
        description=(
            "Maintain the corpus store. JSON (data/corpus.json) is the default. "
            "store.toml or FLAKETRIAGE_STORE=sqlite selects sqlite. See docs/store.md."
        ),
    )
    actions = parser.add_subparsers(dest="store_action", required=True)
    migrate = actions.add_parser(
        "migrate",
        help="bring the corpus schema up to date, or copy it into the other backend",
        description=(
            "With no flags, migrate the active backend. A sqlite database that "
            "has no rows yet imports data/corpus.json. --from and --to copy one "
            "backend into the other; --replace is required when the destination "
            "already has a corpus."
        ),
    )
    migrate.add_argument("--from", dest="source", choices=("json", "sqlite"))
    migrate.add_argument("--to", dest="target", choices=("json", "sqlite"))
    migrate.add_argument(
        "--replace",
        action="store_true",
        help="overwrite a destination that already has a corpus",
    )
    migrate.set_defaults(func=_migrate)

    export = actions.add_parser(
        "export",
        help="write the corpus as canonical schema-2 JSON",
        description=(
            "Write the active corpus as the same JSON save_state writes. "
            "-o FILE replaces that file atomically. Without -o, write stdout."
        ),
    )
    export.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="write to FILE instead of stdout (- is stdout)",
    )
    export.set_defaults(func=_export)

    vacuum = actions.add_parser(
        "vacuum",
        help="compact the corpus file",
        description=(
            "Compact the active corpus. SQLite runs VACUUM and a WAL checkpoint. "
            "JSON is rewritten in its canonical form when the bytes would change."
        ),
    )
    vacuum.set_defaults(func=_vacuum)

    check = actions.add_parser(
        "check",
        help="report whether the corpus and its indexes agree",
        description=(
            "Report integrity, schema version, and whether the indexes match "
            "the documents. Exit 1 when something is wrong."
        ),
    )
    check.add_argument(
        "--plans",
        action="store_true",
        help="print the query plan for each indexed read",
    )
    check.set_defaults(func=_check)


def _migrate(args: argparse.Namespace) -> int:
    source = _optional_str(getattr(args, "source", None))
    target = _optional_str(getattr(args, "target", None))
    if (source is None) != (target is None):
        print("store migrate: pass both --from and --to, or neither", file=sys.stderr)
        return 2
    try:
        result = migrate_corpus(source, target, replace=bool(getattr(args, "replace", False)))
    except StoreError as exc:
        print(f"store migrate: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"store migrate: {exc}", file=sys.stderr)
        return 1
    _print_selection()
    for line in _migrate_lines(result):
        print(line)
    return 0


def _export(args: argparse.Namespace) -> int:
    output = getattr(args, "output", None)
    if output is None or output == "-":
        try:
            sys.stdout.write(export_text())
        except StoreError as exc:
            print(f"store export: {exc}", file=sys.stderr)
            return 1
        except json.JSONDecodeError as exc:
            print(f"store export: corpus is not valid JSON: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"store export: {exc}", file=sys.stderr)
            return 1
        return 0
    destination = Path(str(output))
    try:
        export_to(destination)
    except StoreError as exc:
        print(f"store export: {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"store export: corpus is not valid JSON: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"store export: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {destination}")
    return 0


def _vacuum(args: argparse.Namespace) -> int:
    del args
    try:
        result = vacuum_corpus()
    except StoreError as exc:
        print(f"store vacuum: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"store vacuum: {exc}", file=sys.stderr)
        return 1
    _print_selection()
    print(f"backend: {result.backend}")
    print(f"path: {result.path}")
    if result.skipped:
        print("skipped: no corpus file")
        return 0
    print(f"bytes: {result.bytes_before} -> {result.bytes_after}")
    return 0


def _check(args: argparse.Namespace) -> int:
    try:
        result = check_corpus()
    except StoreError as exc:
        print(f"store check: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"store check: {exc}", file=sys.stderr)
        return 1
    _print_selection()
    for line in _check_lines(result):
        print(line)
    if getattr(args, "plans", False):
        for plan in result.plans:
            print(plan)
    if result.problems:
        for problem in result.problems:
            print(f"store check: {problem}", file=sys.stderr)
        print("failed")
        return 1
    print("ok")
    return 0


def _print_selection() -> None:
    print(f"selected: {load_config().source}")


def _migrate_lines(result: MigrateResult) -> tuple[str, ...]:
    lines = [
        f"backend: {result.backend}",
        f"path: {result.path}",
        f"corpus_schema: {result.corpus_schema}",
    ]
    if result.storage_schema is not None:
        lines.append(f"storage_schema: {result.storage_schema}")
    lines.append(f"runs: {result.runs}")
    lines.append(f"flakes: {result.flakes}")
    if result.applied:
        lines.append("applied: " + " ".join(str(version) for version in result.applied))
    if result.imported_from is not None:
        lines.append(f"imported: {result.imported_from}")
    lines.append(f"rewritten: {'yes' if result.rewritten else 'no'}")
    return tuple(lines)


def _check_lines(result: CheckResult) -> tuple[str, ...]:
    lines = [f"backend: {result.backend}", f"path: {result.path}"]
    if result.corpus_schema is not None:
        lines.append(f"corpus_schema: {result.corpus_schema}")
    if result.storage_schema is not None:
        lines.append(f"storage_schema: {result.storage_schema}")
    lines.append(f"runs: {result.runs}")
    lines.append(f"flakes: {result.flakes}")
    if result.canonical is not None:
        lines.append(f"canonical: {'yes' if result.canonical else 'no'}")
    return tuple(lines)


def _optional_str(value: object) -> str | None:
    if isinstance(value, str):
        return value
    return None
