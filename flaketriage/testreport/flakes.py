"""Test-level flakes: failed, then passed, on one commit.

A GitHub Actions rerun does not change the commit. The same test on two
attempts of one run is therefore the same code. The test is a confirmed
flake when an earlier attempt's conclusive status is a failure or an
error and a later attempt's conclusive status is a pass (or an xpass).

What does not count:

- a skip, on either side (the test did not pass)
- a test that is absent from one attempt (absence is not a pass)
- a pass followed by a failure with no later pass (that is a regression
  of the rerun, reported separately)
- two attempts whose recorded commits differ

Conclusive means the last execution in that attempt. A Surefire
``flakyFailure``, or a go/pytest rerun that failed and then passed
inside one attempt, is an intra-attempt flake. It is listed on its own
when no cross-attempt pair exists, and noted on the attempt when one
does.

Observations are grouped by ``(run id, scope, test key)``. The scope is
the job when ingest could see a single job, otherwise the artifact
name, so unit tests and integration tests that share a title are not
the same series.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from .model import FAIL_STATUSES, PASS_STATUSES, Observation, parse_day

CONFIRMED = "confirmed"
INTRA = "intra"
REGRESSED = "regressed"


@dataclass(frozen=True, slots=True)
class AttemptView:
    """The attempt's conclusive status and the failure text worth showing."""

    attempt: int
    status: str
    intra: bool
    message: str
    message_type: str
    fingerprint: str
    job: str
    job_id: str
    artifact_name: str
    duration_s: float | None


@dataclass(frozen=True, slots=True)
class Pattern:
    """One run, one scope, one test: the attempts that were ingested."""

    run_id: str
    repo: str
    head_sha: str
    scope: str
    job: str
    date: str
    attempts: tuple[AttemptView, ...]


@dataclass(frozen=True, slots=True)
class MessageStat:
    """How often one fingerprinted failure was the conclusive failure."""

    fingerprint: str
    count: int
    example: str
    message_type: str
    last_seen: str
    last_run_id: str
    last_attempt: int


@dataclass(frozen=True, slots=True)
class FlakyTest:
    """Every series of one test key that fell into the same kind."""

    test_key: str
    framework: str
    variant: str
    suite: str
    name: str
    parameters: str
    file: str
    labels: tuple[str, ...]
    jobs: tuple[str, ...]
    flake_runs: int
    series: int
    first_seen: str
    last_seen: str
    patterns: tuple[Pattern, ...]
    messages: tuple[MessageStat, ...]
    kind: str


@dataclass(frozen=True, slots=True)
class TestReport:
    """The model both renderers use. ``schema`` is 1."""

    schema: int
    since: str | None
    until: str | None
    runs: int
    observations: int
    tests: int
    unpaired: int
    sha_mismatch: int
    undated: int
    ignored_lines: int
    confirmed: tuple[FlakyTest, ...]
    intra_only: tuple[FlakyTest, ...]
    regressed: tuple[FlakyTest, ...]


def build_report(
    observations: list[Observation],
    *,
    since: date | None = None,
    until: date | None = None,
    ignored_lines: int = 0,
) -> TestReport:
    """Classify ``observations``. Dates outside the window are dropped.

    An observation whose date is not ``YYYY-MM-DD`` is counted in
    ``undated``. It is still classified when no window was requested,
    and dropped when one was, so a window does not silently treat a
    broken date as "in range".
    """
    if since is not None and until is not None and since > until:
        raise ValueError("since is after until")
    kept: list[Observation] = []
    undated = 0
    unpaired = 0
    for observation in observations:
        parsed = parse_day(observation.date)
        if parsed is None:
            undated += 1
        if not _in_window(parsed, since, until):
            continue
        if observation.attempt < 1:
            unpaired += 1
            continue
        kept.append(observation)
    grouped, sha_mismatch = _group(kept)
    by_kind: dict[str, dict[str, list[Pattern]]] = {
        CONFIRMED: defaultdict(list),
        INTRA: defaultdict(list),
        REGRESSED: defaultdict(list),
    }
    samples: dict[str, Observation] = {}
    for key, rows in grouped.items():
        _run_id, _scope, test_key = key
        pattern, kind = _series(rows)
        if kind == "none" or pattern is None:
            continue
        by_kind[kind][test_key].append(pattern)
        samples.setdefault(test_key, rows[-1])
    return TestReport(
        schema=1,
        since=since.isoformat() if since else None,
        until=until.isoformat() if until else None,
        runs=len({item.run_id for item in kept}),
        observations=len(kept) + unpaired,
        tests=len({item.test_key for item in kept}),
        unpaired=unpaired,
        sha_mismatch=sha_mismatch,
        undated=undated,
        ignored_lines=ignored_lines,
        confirmed=_roll(by_kind[CONFIRMED], samples, CONFIRMED),
        intra_only=_roll(by_kind[INTRA], samples, INTRA),
        regressed=_roll(by_kind[REGRESSED], samples, REGRESSED),
    )


def select_history(
    observations: list[Observation],
    *,
    test_key: str | None = None,
    contains: str | None = None,
    suite: str | None = None,
    since: date | None = None,
    until: date | None = None,
) -> tuple[Observation, ...]:
    """Observations matching every filter that was passed, oldest first."""
    if since is not None and until is not None and since > until:
        raise ValueError("since is after until")
    found: list[Observation] = []
    for item in observations:
        if not _in_window(parse_day(item.date), since, until):
            continue
        if test_key is not None and item.test_key != test_key:
            continue
        if suite is not None and not _suite_matches(item, suite):
            continue
        if contains is not None and not _contains(item, contains):
            continue
        found.append(item)
    found.sort(
        key=lambda item: (
            item.date,
            item.run_id,
            item.attempt,
            item.scope,
            item.member,
            item.position,
            item.ordinal,
        )
    )
    return tuple(found)


def _group(
    observations: list[Observation],
) -> tuple[dict[tuple[str, str, str], list[Observation]], int]:
    buckets: dict[tuple[str, str, str], list[Observation]] = defaultdict(list)
    for observation in observations:
        buckets[(observation.run_id, observation.scope, observation.test_key)].append(observation)
    cleaned: dict[tuple[str, str, str], list[Observation]] = {}
    mismatch = 0
    for key, rows in buckets.items():
        kept, dropped = _same_commit(rows)
        mismatch += dropped
        if kept:
            kept.sort(key=_order)
            cleaned[key] = kept
    return cleaned, mismatch


def _same_commit(rows: list[Observation]) -> tuple[list[Observation], int]:
    """Drop rows whose commit disagrees with the first non-empty sha.

    An empty sha (a local file ingested without ``--sha``) stays. Two
    non-empty shas on one run are not the same commit, so they are not
    a pair.
    """
    sha = next((row.head_sha for row in rows if row.head_sha), "")
    if not sha:
        return rows, 0
    kept: list[Observation] = []
    dropped = 0
    for row in rows:
        if row.head_sha and row.head_sha != sha:
            dropped += 1
            continue
        kept.append(row)
    return kept, dropped


def _order(observation: Observation) -> tuple[int, str, str, int, int]:
    return (
        observation.attempt,
        observation.artifact_id,
        observation.member,
        observation.position,
        observation.ordinal,
    )


def _series(rows: list[Observation]) -> tuple[Pattern | None, str]:
    by_attempt: dict[int, list[Observation]] = defaultdict(list)
    for row in rows:
        by_attempt[row.attempt].append(row)
    views: list[AttemptView] = []
    for attempt in sorted(by_attempt):
        ordered = by_attempt[attempt]
        views.append(_view(attempt, ordered))
    kind = _kind(views)
    if kind == "none":
        return None, "none"
    sample = rows[-1]
    job = next((view.job for view in reversed(views) if view.job), sample.job)
    pattern = Pattern(
        run_id=sample.run_id,
        repo=sample.repo,
        head_sha=next((row.head_sha for row in rows if row.head_sha), ""),
        scope=sample.scope,
        job=job,
        date=sample.date,
        attempts=tuple(views),
    )
    return pattern, kind


def _view(attempt: int, ordered: list[Observation]) -> AttemptView:
    status = ordered[-1].status
    intra = _intra(ordered)
    source = _message_source(ordered, status, intra)
    return AttemptView(
        attempt=attempt,
        status=status,
        intra=intra,
        message=source.message,
        message_type=source.message_type,
        fingerprint=source.fingerprint,
        job=source.job,
        job_id=source.job_id,
        artifact_name=source.artifact_name,
        duration_s=source.duration_s,
    )


def _intra(ordered: list[Observation]) -> bool:
    if any(item.intra_flake for item in ordered):
        return True
    saw_fail = False
    for item in ordered:
        if item.status in FAIL_STATUSES:
            saw_fail = True
        elif saw_fail and item.status in PASS_STATUSES:
            return True
    return False


def _message_source(ordered: list[Observation], status: str, intra: bool) -> Observation:
    if status in FAIL_STATUSES:
        for item in reversed(ordered):
            if item.status in FAIL_STATUSES:
                return item
    if intra:
        for item in reversed(ordered):
            if item.status in FAIL_STATUSES and item.message:
                return item
        for item in reversed(ordered):
            if item.message:
                return item
    for item in reversed(ordered):
        if item.message:
            return item
    return ordered[-1]


def _kind(views: list[AttemptView]) -> str:
    saw_fail = False
    saw_pass = False
    confirmed = False
    regressed = False
    for view in views:
        if view.status in FAIL_STATUSES:
            if saw_pass:
                regressed = True
            saw_fail = True
        elif view.status in PASS_STATUSES:
            if saw_fail:
                confirmed = True
            saw_pass = True
    if confirmed:
        return CONFIRMED
    if regressed:
        return REGRESSED
    if any(view.intra for view in views):
        return INTRA
    return "none"


def _roll(
    grouped: dict[str, list[Pattern]],
    samples: dict[str, Observation],
    kind: str,
) -> tuple[FlakyTest, ...]:
    tests: list[FlakyTest] = []
    for test_key, patterns in grouped.items():
        sample = samples[test_key]
        ordered = tuple(sorted(patterns, key=lambda item: (item.date, item.run_id, item.scope)))
        jobs = tuple(sorted({item.job for item in ordered if item.job}))
        dates = [item.date for item in ordered if parse_day(item.date) is not None]
        labels: list[str] = []
        for label in sample.labels:
            if label not in labels:
                labels.append(label)
        tests.append(
            FlakyTest(
                test_key=test_key,
                framework=sample.framework,
                variant=sample.variant,
                suite=sample.suite,
                name=sample.name,
                parameters=sample.parameters,
                file=sample.file,
                labels=tuple(labels),
                jobs=jobs,
                flake_runs=len({item.run_id for item in ordered}),
                series=len(ordered),
                first_seen=min(dates) if dates else "",
                last_seen=max(dates) if dates else "",
                patterns=ordered,
                messages=_messages(ordered),
                kind=kind,
            )
        )
    tests.sort(key=lambda item: (-item.flake_runs, -item.series, item.test_key))
    return tuple(tests)


def _messages(patterns: tuple[Pattern, ...]) -> tuple[MessageStat, ...]:
    stats: dict[str, _Msg] = {}
    for pattern in patterns:
        for view in pattern.attempts:
            if not view.fingerprint:
                continue
            if view.status not in FAIL_STATUSES and not view.intra:
                continue
            slot = stats.get(view.fingerprint)
            if slot is None:
                slot = _Msg(
                    fingerprint=view.fingerprint,
                    count=0,
                    example=view.message,
                    message_type=view.message_type,
                    last_seen=pattern.date,
                    last_run_id=pattern.run_id,
                    last_attempt=view.attempt,
                )
                stats[view.fingerprint] = slot
            slot.count += 1
            if (pattern.date, pattern.run_id, view.attempt) >= (
                slot.last_seen,
                slot.last_run_id,
                slot.last_attempt,
            ):
                slot.last_seen = pattern.date
                slot.last_run_id = pattern.run_id
                slot.last_attempt = view.attempt
                if view.message:
                    slot.example = view.message
                if view.message_type:
                    slot.message_type = view.message_type
    ordered = sorted(stats.values(), key=lambda item: (-item.count, item.fingerprint))
    return tuple(
        MessageStat(
            fingerprint=item.fingerprint,
            count=item.count,
            example=item.example,
            message_type=item.message_type,
            last_seen=item.last_seen,
            last_run_id=item.last_run_id,
            last_attempt=item.last_attempt,
        )
        for item in ordered
    )


@dataclass
class _Msg:
    fingerprint: str
    count: int
    example: str
    message_type: str
    last_seen: str
    last_run_id: str
    last_attempt: int


def _suite_matches(observation: Observation, query: str) -> bool:
    if observation.suite == query or observation.file == query:
        return True
    for separator in (".", "/", "::"):
        prefix = query + separator
        if observation.suite.startswith(prefix) or observation.file.startswith(prefix):
            return True
    return False


def _in_window(parsed: date | None, since: date | None, until: date | None) -> bool:
    """True when an observation's day is inside the requested window.

    A missing day is inside only when the caller did not ask for a window.
    """
    if parsed is None:
        return since is None and until is None
    after_start = since is None or parsed >= since
    before_end = until is None or parsed <= until
    return after_start and before_end


def _contains(observation: Observation, query: str) -> bool:
    haystack = (
        f"{observation.test_key}\n{observation.name}\n{observation.file}\n"
        f"{observation.suite}\n{observation.message}"
    )
    return query in haystack
