"""On-disk shapes of the corpus.

These are the records in ``data/corpus.json``. Keys may be added later.
Schema 2 stores ``job_id`` as a string. A v1 file used an int for rerun
records and a string for corroborated ones; ``store.load_state`` rewrites
those. Callers still compare it with ``str()``, so either form is safe
to read before it has been loaded.
"""

from typing import NotRequired, TypedDict


class RunRecord(TypedDict):
    attempts: int
    created: str
    corr: NotRequired[bool]
    # GitLab pipeline updated_at. A later scan skips the job list when it
    # still matches. GitHub runs do not carry it.
    updated: NotRequired[str]


class ModelVerdict(TypedDict, total=False):
    cause: str
    confidence: str
    deciding_line: str
    note: str
    model: str


class Flake(TypedDict):
    run_id: str
    # str after load. int remains in the union because a record that has
    # not been through load_state can still hold the v1 number.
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
    # The job URL GitLab returned. Reports use it only when it matches the
    # URL this tool would build for the same project and job.
    web_url: NotRequired[str]


class Corpus(TypedDict):
    repo: str | None
    workflow: str | None
    runs: dict[str, RunRecord]
    flakes: list[Flake]
    schema: NotRequired[int]
    # Missing on a corpus written before providers existed. Readers treat
    # that as github. endpoint/source/ref are set by a GitLab scan.
    provider: NotRequired[str]
    endpoint: NotRequired[str]
    source: NotRequired[str]
    ref: NotRequired[str]
