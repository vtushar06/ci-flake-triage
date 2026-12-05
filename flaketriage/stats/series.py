"""Turn a corpus into per-signature and per-job binomial series.

The corpus records workflow runs and the confirmed flakes found in them.
It does not record how often a test ran. The denominator used here is the
same one ``quarantine`` uses: a dated workflow run is one trial. The
numerator is stricter than the quarantine rate. Quarantine divides flake
records by runs, and two records on one run make a rate above one, which
no binomial interval can accept. Here a run contributes at most one event
per signature and per job. A second flake of the same signature on that
run is a second occurrence — it still costs CI minutes — but it is not a
second trial.

The event is dated on the run's ``created`` day, not on the flake's own
``date`` string. Those usually match. When they do not, charging the flake
to the run keeps the event inside a day that has trials, so the day's
count cannot exceed the day's runs. A flake whose run id is not in
``runs`` cannot be placed; it is counted under ``unlinked`` and left out
of the rate and the waste. Guessing a day for it would invent a trial.

Days with runs and no event are kept. A quiet day is evidence the rate is
low, and dropping it is how a score drifts up to "everything that has
ever failed".
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

from .errors import StatsError


@dataclass(frozen=True, slots=True)
class DayCount:
    """One calendar day that had at least one workflow run."""

    day: date
    trials: int
    events: int

    def __post_init__(self) -> None:
        if isinstance(self.trials, bool) or not isinstance(self.trials, int) or self.trials < 1:
            raise StatsError("a day needs at least one trial")
        if isinstance(self.events, bool) or not isinstance(self.events, int):
            raise StatsError("events must be an integer")
        if self.events < 0 or self.events > self.trials:
            raise StatsError("events must be between 0 and trials")


@dataclass(frozen=True, slots=True)
class Occurrence:
    """One flake record that was placed on a run inside the window."""

    day: date
    job: str
    run_id: str
    signature: str


@dataclass(frozen=True, slots=True)
class Ignored:
    """Records that could not be used, and why.

    ``blank_signature`` and ``blank_job`` are not dropped entirely: a flake
    with a job and no signature still counts for the job, and the reverse.
    ``unusable`` is the records that contributed to neither.
    """

    bad_record: int = 0
    bad_run: int = 0
    blank_signature: int = 0
    blank_job: int = 0
    unlinked: int = 0

    def unusable(self) -> int:
        return self.bad_record + self.bad_run + self.unlinked


@dataclass(frozen=True, slots=True)
class GroupSeries:
    """Daily binomial series for one signature or one job."""

    kind: str
    name: str
    days: tuple[DayCount, ...]
    occurrences: tuple[Occurrence, ...]
    jobs: tuple[str, ...]
    raw: str

    @property
    def trials(self) -> int:
        return sum(day.trials for day in self.days)

    @property
    def events(self) -> int:
        return sum(day.events for day in self.days)

    @property
    def first_seen(self) -> date | None:
        if not self.occurrences:
            return None
        return min(item.day for item in self.occurrences)

    @property
    def last_seen(self) -> date | None:
        if not self.occurrences:
            return None
        return max(item.day for item in self.occurrences)


@dataclass(frozen=True, slots=True)
class Calendar:
    """Every group, sharing one run calendar."""

    since: date | None
    until: date
    trials: int
    first_run: date | None
    last_run: date | None
    ignored: Ignored
    # (day, runs) for every day in the window. Shared denominator.
    run_counts: tuple[tuple[date, int], ...]
    signatures: tuple[GroupSeries, ...]
    jobs: tuple[GroupSeries, ...]


def parse_day(value: object) -> date | None:
    """``YYYY-MM-DD`` or a string that starts with that and a ``T`` or space.

    Anything else is ``None``. Callers count that as a bad date rather than
    guessing. Datetimes are reduced to the calendar date; no timezone
    conversion is attempted because the corpus already stores UTC dates.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) < 10 or text[4] != "-" or text[7] != "-":
        return None
    if len(text) > 10 and text[10] not in "Tt ":
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def clean_label(value: str) -> str:
    """One line, ends stripped. Internal double spaces stay, as in ``trend``."""
    return value.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()


def daily_rate_summary(
    days: tuple[DayCount, ...] | list[DayCount],
) -> tuple[float | None, float | None]:
    """Median and population standard deviation of the per-day rates.

    Each day weighs the same, whatever its run count. That is a different
    number from ``events / trials``, which weighs days by how many runs
    they held. The gap between them is a burst: one bad day moves the
    median less than it moves the pooled rate. ``None`` when there are no
    days, and the spread is ``None`` with fewer than two days.
    """
    if not days:
        return None, None
    rates = [day.events / day.trials for day in days]
    median = float(statistics.median(rates))
    spread = float(statistics.pstdev(rates)) if len(rates) > 1 else None
    return median, spread


def prepare(
    state: Mapping[str, object],
    *,
    today: date,
    since: date | None = None,
    until: date | None = None,
) -> Calendar:
    """Build the series. ``until`` defaults to ``today`` and cannot be later.

    ``today`` is the caller's anchor, not the wall clock. A run dated after
    ``until`` is outside the window. A run dated after ``today`` is outside
    it too, because ``until`` cannot pass ``today``.
    """
    if not isinstance(state, Mapping):
        raise StatsError("corpus is not an object")
    if isinstance(today, datetime) or not isinstance(today, date):
        raise StatsError("today must be a datetime.date")
    if since is not None and (isinstance(since, datetime) or not isinstance(since, date)):
        raise StatsError("since must be a datetime.date")
    if until is None:
        end = today
    elif isinstance(until, datetime) or not isinstance(until, date):
        raise StatsError("until must be a datetime.date")
    else:
        end = until
    if end > today:
        raise StatsError("until is after today; pass that later date as today")
    if since is not None and since > end:
        raise StatsError(f"since {since.isoformat()} is after until {end.isoformat()}")

    run_days, bad_runs = _runs(state)
    in_window = {run_id: day for run_id, day in run_days.items() if _inside(day, since, end)}
    trials_by_day: dict[date, int] = defaultdict(int)
    for day in in_window.values():
        trials_by_day[day] += 1

    ignored, signatures, jobs = _groups(state, in_window, trials_by_day, bad_runs)
    ordered_days = tuple(sorted(trials_by_day))
    return Calendar(
        since=since,
        until=end,
        trials=sum(trials_by_day.values()),
        first_run=ordered_days[0] if ordered_days else None,
        last_run=ordered_days[-1] if ordered_days else None,
        ignored=ignored,
        run_counts=tuple((day, trials_by_day[day]) for day in ordered_days),
        signatures=tuple(signatures),
        jobs=tuple(jobs),
    )


def _inside(day: date, since: date | None, until: date) -> bool:
    if since is not None and day < since:
        return False
    return day <= until


def _runs(state: Mapping[str, object]) -> tuple[dict[str, date], int]:
    raw = state.get("runs", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StatsError("corpus runs is not an object")
    parsed: dict[str, date] = {}
    bad = 0
    for key, run in raw.items():
        if not isinstance(run, dict):
            bad += 1
            continue
        day = parse_day(run.get("created"))
        if day is None:
            bad += 1
            continue
        parsed[str(key)] = day
    return parsed, bad


def _groups(
    state: Mapping[str, object],
    run_days: dict[str, date],
    trials_by_day: dict[date, int],
    bad_runs: int,
) -> tuple[Ignored, list[GroupSeries], list[GroupSeries]]:
    raw_flakes = state.get("flakes", [])
    if raw_flakes is None:
        raw_flakes = []
    if not isinstance(raw_flakes, list):
        raise StatsError("corpus flakes is not a list")

    bad_record = 0
    blank_signature = 0
    blank_job = 0
    unlinked = 0
    sig_runs: dict[str, dict[date, set[str]]] = defaultdict(lambda: defaultdict(set))
    job_runs: dict[str, dict[date, set[str]]] = defaultdict(lambda: defaultdict(set))
    sig_occ: dict[str, list[Occurrence]] = defaultdict(list)
    job_occ: dict[str, list[Occurrence]] = defaultdict(list)
    sig_jobs: dict[str, set[str]] = defaultdict(set)
    sig_raw: dict[str, str] = {}
    job_raw: dict[str, str] = {}

    for flake in raw_flakes:
        if not isinstance(flake, dict):
            bad_record += 1
            continue
        run_id = flake.get("run_id")
        if run_id is None:
            unlinked += 1
            continue
        run_key = str(run_id)
        day = run_days.get(run_key)
        if day is None:
            # Either the run is outside the window or it was never dated.
            # Outside the window is not an error. A run id the corpus does
            # not know is.
            if _run_known(state, run_key):
                continue
            unlinked += 1
            continue
        signature, job, raw, blanks = _labels(flake)
        blank_signature += blanks[0]
        blank_job += blanks[1]
        if signature is None and job is None:
            continue
        if signature is not None:
            sig_runs[signature][day].add(run_key)
            sig_occ[signature].append(
                Occurrence(day=day, job=job or "", run_id=run_key, signature=signature)
            )
            if job:
                sig_jobs[signature].add(job)
            sig_raw.setdefault(signature, raw)
        if job is not None:
            job_runs[job][day].add(run_key)
            job_occ[job].append(
                Occurrence(day=day, job=job, run_id=run_key, signature=signature or "")
            )
            job_raw.setdefault(job, raw)

    ignored = Ignored(
        bad_record=bad_record,
        bad_run=bad_runs,
        blank_signature=blank_signature,
        blank_job=blank_job,
        unlinked=unlinked,
    )
    signatures = [
        _series(
            "signature",
            name,
            sig_runs[name],
            sig_occ[name],
            trials_by_day,
            sig_jobs[name],
            sig_raw.get(name, ""),
        )
        for name in sorted(sig_runs)
    ]
    jobs = [
        _series(
            "job", name, job_runs[name], job_occ[name], trials_by_day, {name}, job_raw.get(name, "")
        )
        for name in sorted(job_runs)
    ]
    return ignored, signatures, jobs


def _run_known(state: Mapping[str, object], run_id: str) -> bool:
    raw = state.get("runs", {})
    if not isinstance(raw, dict):
        return False
    if run_id in raw:
        return True
    return any(str(key) == run_id for key in raw)


def _labels(flake: Mapping[str, object]) -> tuple[str | None, str | None, str, tuple[int, int]]:
    raw_value = flake.get("raw")
    raw = raw_value if isinstance(raw_value, str) else ""
    signature = _optional_label(flake.get("sig"))
    job = _optional_label(flake.get("job"))
    blank_signature = 1 if signature is None else 0
    blank_job = 1 if job is None else 0
    # A signature key that is present but not text is a bad record's cousin.
    # Treat it as blank so one corrupt field does not abort the corpus.
    if "sig" in flake and flake.get("sig") is not None and not isinstance(flake.get("sig"), str):
        signature = None
        blank_signature = 1
    if "job" in flake and flake.get("job") is not None and not isinstance(flake.get("job"), str):
        job = None
        blank_job = 1
    return signature, job, raw, (blank_signature, blank_job)


def _optional_label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = clean_label(value)
    if not cleaned:
        return None
    return cleaned


def _series(
    kind: str,
    name: str,
    events_by_day: dict[date, set[str]],
    occurrences: list[Occurrence],
    trials_by_day: dict[date, int],
    jobs: set[str],
    raw: str,
) -> GroupSeries:
    days = tuple(
        DayCount(day=day, trials=trials, events=len(events_by_day.get(day, set())))
        for day, trials in sorted(trials_by_day.items())
    )
    job_names = tuple(sorted(job for job in jobs if job))
    return GroupSeries(
        kind=kind,
        name=name,
        days=days,
        occurrences=tuple(occurrences),
        jobs=job_names,
        raw=raw,
    )
