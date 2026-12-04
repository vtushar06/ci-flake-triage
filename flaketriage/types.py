"""On-disk shapes of the corpus.

These are the records in ``data/corpus.json``. Keys may be added later;
``job_id`` is an opaque value and is an int in rerun records and a string
in corroborated ones. Callers compare it with ``str()``.
"""

from typing import NotRequired, TypedDict


class RunRecord(TypedDict):
    attempts: int
    created: str
    corr: NotRequired[bool]


class ModelVerdict(TypedDict, total=False):
    cause: str
    confidence: str
    deciding_line: str
    note: str
    model: str


class Flake(TypedDict):
    run_id: str
    job_id: int | str
    job: str
    date: str
    sig: NotRequired[str | None]
    raw: NotRequired[str]
    no_log: NotRequired[bool]
    context: NotRequired[str]
    oracle: NotRequired[str]
    confirmed_in_runs: NotRequired[int]
    bucket: NotRequired[str]
    why: NotRequired[str]
    model: NotRequired[ModelVerdict]


class Corpus(TypedDict):
    repo: str | None
    workflow: str | None
    runs: dict[str, RunRecord]
    flakes: list[Flake]
