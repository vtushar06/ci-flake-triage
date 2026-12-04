"""Load and save the corpus.

Schema 2 stores every job id as a string and writes the oracle on every
flake. A v1 file used an int for rerun records and a string for
corroborated ones, so the same job became two records once a run was
corroborated and later re-run. Loading folds those pairs into the rerun
record and keeps the signature the earlier fetch already had.

Writes go to a temporary file in the same directory, fsync, then replace,
then fsync the directory. A crash mid-write leaves the previous corpus
in place. The bytes are ``json.dumps(..., indent=1)``, which is what the
corpus on disk already is, and saving twice produces the same bytes.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any, cast

from .paths import corpus_path
from .types import Corpus, Flake, RunRecord

SCHEMA = 2
RERUN = "rerun"
CORROBORATED = "corroborated"

# Key order is part of the file. Every dump goes through it, so a second
# save does not depend on the order the last mutation happened to append.
_FLAKE_KEYS = (
    "run_id",
    "job_id",
    "job",
    "date",
    "oracle",
    "raw",
    "sig",
    "context",
    "no_log",
    "confirmed_in_runs",
    "bucket",
    "why",
    "model",
)
_RUN_KEYS = ("attempts", "created", "corr")
_STATE_KEYS = ("schema", "repo", "workflow", "runs", "flakes")


def empty_state() -> Corpus:
    return {"schema": SCHEMA, "repo": None, "workflow": None, "runs": {}, "flakes": []}


def _usable(flake: dict[str, Any]) -> bool:
    return bool(flake.get("sig"))


def upgrade_to_rerun(flake: Flake) -> Flake:
    """A corroborated flake that a later re-run proved. Keep its signature.

    The rerun oracle is the stronger of the two: the same job failed and
    then passed on one commit. The signature extracted before the re-run
    is still that failure. ``confirmed_in_runs`` only describes a
    corroborated record, so it goes. A no-log marker from a fetch that
    could not see the old attempt goes too, when a signature is in hand.
    """
    flake["oracle"] = RERUN
    flake["job_id"] = str(flake["job_id"])
    flake["run_id"] = str(flake["run_id"])
    flake.pop("confirmed_in_runs", None)
    if flake.get("sig"):
        flake.pop("no_log", None)
    return flake


def _normalize_flake(flake: dict[str, Any]) -> dict[str, Any]:
    out = dict(flake)
    out["run_id"] = str(out["run_id"])
    out["job_id"] = str(out["job_id"])
    if not out.get("oracle"):
        out["oracle"] = RERUN
    if out.get("sig"):
        out.pop("no_log", None)
    return out


def _merge_pair(kept: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    oracles = (kept.get("oracle"), incoming.get("oracle"))
    oracle = RERUN if RERUN in oracles else (kept.get("oracle") or CORROBORATED)
    if _usable(incoming) and not _usable(kept):
        base, extra = dict(incoming), kept
    else:
        base, extra = dict(kept), incoming
    for key, value in extra.items():
        current = base.get(key)
        missing = key not in base or current is None or current == ""
        if missing and value not in (None, ""):
            base[key] = value
    base["oracle"] = oracle
    if oracle == RERUN:
        base.pop("confirmed_in_runs", None)
    if base.get("sig"):
        base.pop("no_log", None)
    elif kept.get("no_log") or incoming.get("no_log"):
        base["no_log"] = True
        base["sig"] = None
    return base


def _ordered(
    data: dict[str, Any], preferred: tuple[str, ...], drop: set[str] | None = None
) -> dict[str, Any]:
    skip = drop or set()
    out: dict[str, Any] = {}
    for key in preferred:
        if key in data and key not in skip:
            out[key] = data[key]
    for key in sorted(data):
        if key not in out and key not in skip:
            out[key] = data[key]
    return out


def _order_flake(flake: dict[str, Any]) -> Flake:
    drop: set[str] = set()
    if not flake.get("no_log"):
        drop.add("no_log")
    if flake.get("oracle") == RERUN:
        drop.add("confirmed_in_runs")
    return cast(Flake, _ordered(flake, _FLAKE_KEYS, drop))


def _order_run(record: dict[str, Any]) -> RunRecord:
    return cast(RunRecord, _ordered(dict(record), _RUN_KEYS))


def migrate(state: Any) -> Corpus:
    """Schema 2. Idempotent: ``migrate(migrate(s)) == migrate(s)``."""
    raw = state or {}
    order: list[tuple[str, str]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for flake in raw.get("flakes") or []:
        norm = _normalize_flake(flake)
        key = (norm["run_id"], norm["job_id"])
        if key not in by_key:
            by_key[key] = norm
            order.append(key)
        else:
            by_key[key] = _merge_pair(by_key[key], norm)
    runs = {str(run_id): _order_run(record) for run_id, record in (raw.get("runs") or {}).items()}
    merged: dict[str, Any] = {
        "schema": SCHEMA,
        "repo": raw.get("repo"),
        "workflow": raw.get("workflow"),
        "runs": runs,
        "flakes": [_order_flake(by_key[key]) for key in order],
    }
    for extra_key, extra_value in raw.items():
        if extra_key not in merged:
            merged[extra_key] = extra_value
    return cast(Corpus, _ordered(merged, _STATE_KEYS))


def load_state() -> Corpus:
    path = corpus_path()
    if not path.is_file():
        return empty_state()
    with path.open(encoding="utf-8") as handle:
        return migrate(json.load(handle))


def _atomic_write(path: Path, text: str) -> None:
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


def save_state(state: Corpus) -> None:
    path = corpus_path()
    _atomic_write(path, json.dumps(migrate(state), indent=1, ensure_ascii=False))
