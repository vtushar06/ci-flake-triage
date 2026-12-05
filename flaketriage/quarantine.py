"""Suggest an expiring quarantine list for signatures that keep flaking.

A quarantine hides a test so it stops blocking merges, and the list rots:
the test is fixed, or it simply stops failing, and the skip stays. This
module writes a TOML file a person can copy from. It does not edit a
workflow, a skip file, or CI config.

``audit`` fails a row whose expiry date has passed, or whose signature
has gone quiet, so a stale skip fails until someone removes it.

The rate is confirmed flakes per workflow run in the window. It is not
the test's own failure rate: the corpus records how often a confirmed
flake carried this signature, not how often the test ran. With no
window flags the window stops at the observation horizon, the date of
the newest extracted signature, so later runs whose logs were never
read do not dilute the rate. Designed failures (the tests-included
make gate) and infrastructure failures are left out of the default
list. Skipping a gate that fails on purpose would hide a real decision.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .classify import classify
from .match import match as match_signatures

# test and unknown only. designed fails on purpose (the tests-included
# gate) and infra is the machine, not a test a quarantine should skip.
DEFAULT_BUCKETS: frozenset[str] = frozenset({"test", "unknown"})
KNOWN_BUCKETS: frozenset[str] = frozenset({"test", "designed", "infra", "no-log", "unknown"})
DEFAULT_MIN_COUNT = 5
DEFAULT_MIN_RATE = 0.005
DEFAULT_TTL_DAYS = 14
DEFAULT_QUIET_DAYS = 21
DEFAULT_LIMIT = 20
VERSION = 1

_HEADER = (
    "# Quarantine list suggested by flaketriage.\n"
    "# This file does not change any workflow. Copy a row into the project's\n"
    "# skip list by hand, and remove it when `flaketriage quarantine check`\n"
    "# reports the row expired or gone quiet.\n"
)


class QuarantineError(Exception):
    """A quarantine file or corpus that cannot be used safely."""


@dataclass(frozen=True)
class Entry:
    signature: str
    expires: date
    reason: str
    bucket: str
    count: int
    rate: float
    first_seen: date
    last_seen: date
    jobs: tuple[str, ...]
    issue: int | None = None
    issue_url: str | None = None
    issue_title: str | None = None
    issue_basis: str | None = None
    issue_needs_check: bool | None = None
    # Filled by `quarantine --stats`. Absent means the file was written
    # without that flag; check does not require them.
    rate_low: float | None = None
    rate_high: float | None = None
    score: float | None = None
    wasted_minutes: float | None = None


@dataclass(frozen=True)
class Document:
    version: int
    generated: date
    window_start: date
    window_end: date
    runs: int
    min_count: int
    min_rate: float
    ttl_days: int
    quiet_days: int
    limit: int
    buckets: tuple[str, ...]
    entries: tuple[Entry, ...]
    repo: str | None = None
    workflow: str | None = None


@dataclass(frozen=True)
class Finding:
    signature: str
    expired: bool
    quiet: bool
    line: str
    # Set when a policy file says the row should leave the list. Expired
    # and quiet still use their own flags; this one is only the policy.
    policy: bool = False

    @property
    def stale(self) -> bool:
        return self.expired or self.quiet or self.policy


@dataclass(frozen=True)
class Audit:
    findings: tuple[Finding, ...]
    horizon: date | None
    quiet_days: int
    today: date

    @property
    def stale(self) -> int:
        return sum(1 for finding in self.findings if finding.stale)

    @property
    def ok(self) -> bool:
        return self.stale == 0


def utc_today() -> date:
    return datetime.now(UTC).date()


def gone_quiet(last_seen: date | None, horizon: date | None, quiet_days: int) -> bool:
    """True when a quarantine no longer has fresh evidence behind it.

    ``horizon`` is the newest extracted signature in the corpus, not the
    wall clock. Logs that aged out of retention must not mark every row
    quiet: a signature is quiet only when other signatures were still
    being extracted more than ``quiet_days`` after this one was last
    seen, or when the corpus has no extracted signatures at all. A
    signature the corpus does not contain is quiet, because nothing
    there still justifies skipping it.
    """
    if last_seen is None or horizon is None:
        return True
    return last_seen < horizon - timedelta(days=quiet_days)


def build(
    state: Mapping[str, Any],
    *,
    today: date,
    issues: Sequence[Mapping[str, Any]] | None = None,
    since: date | None = None,
    until: date | None = None,
    window_days: int | None = None,
    min_count: int = DEFAULT_MIN_COUNT,
    min_rate: float = DEFAULT_MIN_RATE,
    ttl_days: int = DEFAULT_TTL_DAYS,
    quiet_days: int = DEFAULT_QUIET_DAYS,
    limit: int = DEFAULT_LIMIT,
    buckets: frozenset[str] | None = None,
) -> Document:
    """Select signatures over the rate threshold and not already quiet.

    ``issues`` is the open issue list ``match.fetch_issues`` returns. An
    empty list skips matching. This function does not talk to GitHub.
    """
    state = _as_mapping(state)
    chosen = DEFAULT_BUCKETS if buckets is None else buckets
    _validate_params(
        min_count=min_count,
        min_rate=min_rate,
        ttl_days=ttl_days,
        quiet_days=quiet_days,
        limit=limit,
        buckets=chosen,
        window_days=window_days,
    )
    today = _coerce_date(today, "today")
    observations = _observations(state)
    last_seen, horizon = _last_seen(observations)
    start, end = _resolve_window(today=today, since=since, until=until, window_days=window_days)
    # No flags: stop at the horizon. Runs after the last extracted
    # signature are not evidence that a test went quiet or got rarer.
    if since is None and until is None and window_days is None and horizon is not None:
        end = horizon
    run_days = [day for day in _run_days(state) if _in_window(day, start, end)]
    if not run_days:
        raise QuarantineError(f"no runs in the window {_span(start, end)}; cannot compute a rate")

    grouped: dict[str, list[_Obs]] = {}
    for obs in observations:
        if _in_window(obs.day, start, end):
            grouped.setdefault(obs.signature, []).append(obs)

    runs = len(run_days)
    picks: list[_Pick] = []
    for signature, rows in grouped.items():
        count = len(rows)
        if count < min_count or not _rate_meets(count, runs, min_rate):
            continue
        bucket, _why = classify(signature, rows[0].raw)
        if bucket not in chosen:
            continue
        if gone_quiet(last_seen.get(signature), horizon, quiet_days):
            continue
        days = [row.day for row in rows]
        jobs = tuple(sorted({row.job for row in rows if row.job}))
        picks.append(
            _Pick(
                signature=signature,
                count=count,
                first_seen=min(days),
                last_seen=max(days),
                jobs=jobs,
                bucket=bucket,
            )
        )
    picks.sort(key=lambda pick: (-pick.count / runs, -pick.count, pick.signature))
    if limit > 0:
        picks = picks[:limit]

    links = _links(picks, issues)
    repo = _optional_str(state.get("repo"))
    provider = _optional_str(state.get("provider")) or "github"
    endpoint = _optional_str(state.get("endpoint"))
    window_start, window_end = min(run_days), max(run_days)
    entries = tuple(
        _entry(
            pick,
            links.get(pick.signature),
            repo=repo,
            runs=runs,
            window_start=window_start,
            window_end=window_end,
            today=today,
            min_count=min_count,
            min_rate=min_rate,
            ttl_days=ttl_days,
            provider=provider,
            endpoint=endpoint,
        )
        for pick in picks
    )
    return Document(
        version=VERSION,
        generated=today,
        repo=repo,
        workflow=_optional_str(state.get("workflow")),
        window_start=window_start,
        window_end=window_end,
        runs=runs,
        min_count=min_count,
        min_rate=min_rate,
        ttl_days=ttl_days,
        quiet_days=quiet_days,
        limit=limit,
        buckets=tuple(sorted(chosen)),
        entries=entries,
    )


def render_toml(doc: Document) -> str:
    """Render a document ``build`` returned. The bytes are deterministic."""
    lines = _HEADER.splitlines()
    lines.append(f"version = {doc.version}")
    lines.append(f"generated = {doc.generated.isoformat()}")
    if doc.repo is not None:
        lines.append(f"repo = {_toml_string(doc.repo)}")
    if doc.workflow is not None:
        lines.append(f"workflow = {_toml_string(doc.workflow)}")
    lines.extend(
        [
            f"window_start = {doc.window_start.isoformat()}",
            f"window_end = {doc.window_end.isoformat()}",
            f"runs = {doc.runs}",
            f"min_count = {doc.min_count}",
            f"min_rate = {_toml_float(doc.min_rate)}",
            f"ttl_days = {doc.ttl_days}",
            f"quiet_days = {doc.quiet_days}",
            f"limit = {doc.limit}",
            f"buckets = {_toml_string_array(doc.buckets)}",
        ]
    )
    for entry in doc.entries:
        lines.append("")
        lines.extend(_entry_lines(entry))
    return "\n".join(lines) + "\n"


def parse_toml(text: str) -> Document:
    """Read a quarantine file.

    A file ``render_toml`` wrote round-trips. A hand-written file may
    omit everything check does not need: each entry still needs a
    signature (or id) and an expiry date, and the file needs ``version = 1``.
    """
    try:
        root = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise QuarantineError(f"quarantine file is not valid TOML: {exc}") from exc
    version = _required_int(root.get("version"), "version")
    if version != VERSION:
        raise QuarantineError(f"unsupported quarantine version {version}")
    generated = _optional_date(root.get("generated"), "generated")
    window_start = _optional_date(root.get("window_start"), "window_start")
    window_end = _optional_date(root.get("window_end"), "window_end")
    runs = _optional_int(root.get("runs"), "runs")
    min_count = _optional_int(root.get("min_count"), "min_count")
    min_rate = _optional_float(root.get("min_rate"), "min_rate")
    ttl_days = _optional_int(root.get("ttl_days"), "ttl_days")
    quiet_raw = root.get("quiet_days", DEFAULT_QUIET_DAYS)
    quiet_days = _required_int(quiet_raw, "quiet_days")
    if quiet_days < 1:
        raise QuarantineError("quiet_days must be >= 1")
    limit = _optional_int(root.get("limit"), "limit")
    buckets = _optional_string_array(root.get("buckets"), "buckets")
    repo = _optional_text(root.get("repo"), "repo")
    workflow = _optional_text(root.get("workflow"), "workflow")
    entries = _parse_entries(root.get("entry", []))
    if generated is None or window_start is None or window_end is None:
        # check-only files have no rate window. Keep a complete Document by
        # using the expiry span so callers that only audit never see None.
        anchor = entries[0].expires if entries else (generated or date.min)
        generated = generated or anchor
        window_start = window_start or anchor
        window_end = window_end or anchor
    return Document(
        version=version,
        generated=generated,
        repo=repo,
        workflow=workflow,
        window_start=window_start,
        window_end=window_end,
        runs=runs if runs is not None else 0,
        min_count=min_count if min_count is not None else 0,
        min_rate=min_rate if min_rate is not None else 0.0,
        ttl_days=ttl_days if ttl_days is not None else 0,
        quiet_days=quiet_days,
        limit=limit if limit is not None else 0,
        buckets=tuple(sorted(buckets)),
        entries=entries,
    )


def audit(
    doc: Document,
    state: Mapping[str, Any],
    *,
    today: date,
    quiet_days: int | None = None,
) -> Audit:
    """Re-read the corpus. The file's own last_seen is not evidence.

    Expired means ``today`` is after the entry's expiry date; the expiry
    date itself is still valid. Quiet uses ``gone_quiet``. A row that is
    both is stale once, and the report names both reasons. Dropping below
    the original rate is not a failure: the row stands until it expires
    or goes quiet.
    """
    state = _as_mapping(state)
    today = _coerce_date(today, "today")
    days = doc.quiet_days if quiet_days is None else quiet_days
    if days < 1:
        raise QuarantineError("quiet_days must be >= 1")
    last_seen, horizon = _last_seen(_observations(state))
    findings: list[Finding] = []
    for entry in doc.entries:
        seen = last_seen.get(entry.signature)
        expired = today > entry.expires
        quiet = gone_quiet(seen, horizon, days)
        findings.append(
            Finding(
                signature=entry.signature,
                expired=expired,
                quiet=quiet,
                line=_finding_line(
                    entry.signature,
                    entry.expires,
                    seen,
                    expired,
                    quiet,
                    horizon,
                    days,
                    today,
                ),
            )
        )
    return Audit(findings=tuple(findings), horizon=horizon, quiet_days=days, today=today)


def format_report(path: str, result: Audit) -> str:
    count = len(result.findings)
    lines = [f"{path}: {count} {_noun(count, 'entry')}, {result.stale} stale"]
    lines.extend(finding.line for finding in result.findings)
    if result.horizon is None:
        lines.append(
            "observation horizon: none (corpus has no extracted signatures, so every row is quiet)"
        )
    else:
        lines.append(
            f"observation horizon: {result.horizon.isoformat()} "
            f"(a signature is quiet when its last occurrence is more than "
            f"{result.quiet_days} days before this date)"
        )
    lines.append(f"today: {result.today.isoformat()}")
    return "\n".join(lines) + "\n"


# --- selection -------------------------------------------------------------


@dataclass(frozen=True)
class _Obs:
    signature: str
    day: date
    job: str
    raw: str


@dataclass(frozen=True)
class _Pick:
    signature: str
    count: int
    first_seen: date
    last_seen: date
    jobs: tuple[str, ...]
    bucket: str


def _as_mapping(state: object) -> Mapping[str, Any]:
    if not isinstance(state, Mapping):
        raise QuarantineError("corpus is not an object")
    return state


def _validate_params(
    *,
    min_count: int,
    min_rate: float,
    ttl_days: int,
    quiet_days: int,
    limit: int,
    buckets: frozenset[str],
    window_days: int | None,
) -> None:
    if min_count < 1:
        raise QuarantineError("min_count must be >= 1")
    if isinstance(min_rate, bool) or not isinstance(min_rate, (int, float)):
        raise QuarantineError("min_rate must be between 0 and 1")
    if not 0 <= float(min_rate) <= 1:
        raise QuarantineError("min_rate must be between 0 and 1")
    if ttl_days < 1:
        raise QuarantineError("ttl_days must be >= 1")
    if quiet_days < 1:
        raise QuarantineError("quiet_days must be >= 1")
    if limit < 0:
        raise QuarantineError("limit must be >= 0")
    if window_days is not None and window_days < 1:
        raise QuarantineError("window_days must be >= 1")
    if not buckets:
        raise QuarantineError("buckets must not be empty")
    for name in buckets:
        if not isinstance(name, str) or not name:
            raise QuarantineError("buckets must be non-empty names")


def _resolve_window(
    *,
    today: date,
    since: date | None,
    until: date | None,
    window_days: int | None,
) -> tuple[date | None, date | None]:
    if window_days is not None and since is not None:
        raise QuarantineError("pass either --window or --since, not both")
    if window_days is not None:
        window_end = _coerce_date(until, "--until") if until is not None else today
        return window_end - timedelta(days=window_days), window_end
    start = _coerce_date(since, "--since") if since is not None else None
    end = _coerce_date(until, "--until") if until is not None else None
    if start is not None and end is not None and start > end:
        raise QuarantineError(f"--since {start.isoformat()} is after --until {end.isoformat()}")
    return start, end


def _span(start: date | None, end: date | None) -> str:
    if start is None and end is None:
        return "(the whole corpus)"
    if start is None and end is not None:
        return f"through {end.isoformat()}"
    if start is not None and end is None:
        return f"from {start.isoformat()}"
    assert start is not None and end is not None
    return f"{start.isoformat()} to {end.isoformat()}"


def _in_window(day: date, start: date | None, end: date | None) -> bool:
    if start is not None and day < start:
        return False
    return end is None or day <= end


def _rate_meets(count: int, runs: int, min_rate: float) -> bool:
    # Compare on the count side so a ratio that is exactly min_rate
    # (5 flakes / 1000 runs == 0.005) is included.
    return count >= float(min_rate) * runs - 1e-9


def _observations(state: Mapping[str, Any]) -> list[_Obs]:
    flakes = state.get("flakes", [])
    if not isinstance(flakes, list):
        raise QuarantineError("corpus flakes is not a list")
    out: list[_Obs] = []
    for index, flake in enumerate(flakes, start=1):
        if not isinstance(flake, dict):
            raise QuarantineError(f"corpus flake {index} is not an object")
        signature = flake.get("sig")
        if signature is None or signature == "":
            continue
        if not isinstance(signature, str):
            raise QuarantineError(f"corpus flake {index} signature is not a string")
        raw_day = flake.get("date")
        if not isinstance(raw_day, str):
            raise QuarantineError(f"corpus flake {index} ({signature}) has no date")
        try:
            day = date.fromisoformat(raw_day)
        except ValueError:
            raise QuarantineError(
                f"corpus flake {index} ({signature}) has a bad date {raw_day!r}"
            ) from None
        job = flake.get("job")
        raw = flake.get("raw")
        out.append(
            _Obs(
                signature=signature,
                day=day,
                job=job if isinstance(job, str) else "",
                raw=raw if isinstance(raw, str) else "",
            )
        )
    return out


def _run_days(state: Mapping[str, Any]) -> list[date]:
    runs = state.get("runs", {})
    if not isinstance(runs, dict):
        raise QuarantineError("corpus runs is not an object")
    days: list[date] = []
    for key, run in runs.items():
        if not isinstance(run, dict):
            raise QuarantineError(f"corpus run {key} is not an object")
        created = run.get("created")
        if created is None:
            continue
        if not isinstance(created, str):
            raise QuarantineError(f"corpus run {key} has a bad date")
        try:
            days.append(date.fromisoformat(created))
        except ValueError:
            raise QuarantineError(f"corpus run {key} has a bad date {created!r}") from None
    return days


def _last_seen(observations: Sequence[_Obs]) -> tuple[dict[str, date], date | None]:
    last: dict[str, date] = {}
    for obs in observations:
        prev = last.get(obs.signature)
        if prev is None or obs.day > prev:
            last[obs.signature] = obs.day
    horizon = max(last.values()) if last else None
    return last, horizon


def _links(
    picks: Sequence[_Pick],
    issues: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Mapping[str, Any]]:
    if not picks or not issues:
        return {}
    counts = {pick.signature: pick.count for pick in picks}
    rows = match_signatures(counts, [dict(issue) for issue in issues])
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise QuarantineError("issue match returned an unexpected row")
        signature = row.get("sig")
        number = row.get("issue")
        if not isinstance(signature, str) or signature not in counts:
            continue
        if isinstance(number, bool) or not isinstance(number, int):
            continue
        if signature not in found:
            found[signature] = row
    return found


def _entry(
    pick: _Pick,
    link: Mapping[str, Any] | None,
    *,
    repo: str | None,
    runs: int,
    window_start: date,
    window_end: date,
    today: date,
    min_count: int,
    min_rate: float,
    ttl_days: int,
    provider: str = "github",
    endpoint: str | None = None,
) -> Entry:
    issue: int | None = None
    issue_url: str | None = None
    issue_title: str | None = None
    issue_basis: str | None = None
    needs: bool | None = None
    if link is not None:
        number = link.get("issue")
        if isinstance(number, int) and not isinstance(number, bool):
            issue = number
            issue_url = _issue_url(repo, number, provider=provider, endpoint=endpoint)
            title = link.get("title")
            basis = link.get("basis")
            issue_title = title if isinstance(title, str) and title else None
            issue_basis = basis if isinstance(basis, str) and basis else None
            flagged = link.get("needs_human", True)
            needs = flagged if isinstance(flagged, bool) else True
    return Entry(
        signature=pick.signature,
        reason=_reason(pick.count, runs, window_start, window_end, min_count, min_rate),
        bucket=pick.bucket,
        count=pick.count,
        rate=round(pick.count / runs, 6),
        first_seen=pick.first_seen,
        last_seen=pick.last_seen,
        expires=today + timedelta(days=ttl_days),
        jobs=pick.jobs,
        issue=issue,
        issue_url=issue_url,
        issue_title=issue_title,
        issue_basis=issue_basis,
        issue_needs_check=needs,
    )


def _reason(count: int, runs: int, start: date, end: date, min_count: int, min_rate: float) -> str:
    per_hundred = count / runs * 100
    threshold = float(min_rate) * 100
    return (
        f"{count} {_noun(count, 'flake')} in {runs} {_noun(runs, 'run')} "
        f"from {start.isoformat()} to {end.isoformat()} "
        f"({per_hundred:.2f} per 100 runs); "
        f"threshold is {min_count} {_noun(min_count, 'flake')} and {threshold:.2f} per 100 runs"
    )


def _noun(count: int, word: str) -> str:
    if count == 1:
        return word
    if word == "entry":
        return "entries"
    return word + "s"


def _issue_url(
    repo: str | None,
    number: int,
    *,
    provider: str = "github",
    endpoint: str | None = None,
) -> str | None:
    if provider == "gitlab":
        from .providers.links import issue_url

        return issue_url(repo, number, provider="gitlab", endpoint=endpoint)
    if not repo or repo.count("/") != 1:
        return None
    owner, name = repo.split("/", 1)
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")
    if not owner or not name or any(char not in allowed for char in owner + name):
        return None
    return f"https://github.com/{owner}/{name}/issues/{number}"


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _coerce_date(value: date, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise QuarantineError(f"{what} must be a date")


# --- toml ------------------------------------------------------------------


def _toml_string(value: str) -> str:
    parts = ['"']
    for char in value:
        if char == "\\":
            parts.append("\\\\")
        elif char == '"':
            parts.append('\\"')
        elif char == "\b":
            parts.append("\\b")
        elif char == "\t":
            parts.append("\\t")
        elif char == "\n":
            parts.append("\\n")
        elif char == "\f":
            parts.append("\\f")
        elif char == "\r":
            parts.append("\\r")
        elif ord(char) < 32 or ord(char) == 127:
            parts.append(f"\\u{ord(char):04X}")
        else:
            parts.append(char)
    parts.append('"')
    return "".join(parts)


def _toml_float(value: float) -> str:
    text = f"{value:.10f}".rstrip("0").rstrip(".")
    if "." not in text:
        text += ".0"
    return text


def _toml_string_array(values: Sequence[str]) -> str:
    return "[" + ", ".join(_toml_string(value) for value in values) + "]"


def _entry_lines(entry: Entry) -> list[str]:
    lines = [
        "[[entry]]",
        f"id = {_toml_string(entry.signature)}",
        f"signature = {_toml_string(entry.signature)}",
        f"reason = {_toml_string(entry.reason)}",
        f"bucket = {_toml_string(entry.bucket)}",
        f"count = {entry.count}",
        f"rate = {_toml_float(entry.rate)}",
        *_stat_lines(entry),
        f"first_seen = {entry.first_seen.isoformat()}",
        f"last_seen = {entry.last_seen.isoformat()}",
        f"expires = {entry.expires.isoformat()}",
        f"jobs = {_toml_string_array(entry.jobs)}",
    ]
    if entry.issue is not None:
        lines.append(f"issue = {entry.issue}")
        if entry.issue_url is not None:
            lines.append(f"issue_url = {_toml_string(entry.issue_url)}")
        if entry.issue_title is not None:
            lines.append(f"issue_title = {_toml_string(entry.issue_title)}")
        if entry.issue_basis is not None:
            lines.append(f"issue_basis = {_toml_string(entry.issue_basis)}")
        flagged = True if entry.issue_needs_check is None else entry.issue_needs_check
        lines.append(f"issue_needs_check = {'true' if flagged else 'false'}")
    return lines


def _stat_lines(entry: Entry) -> list[str]:
    """Wilson bounds, score, and waste. Omitted when the file was not asked for them."""
    lines: list[str] = []
    if entry.rate_low is not None:
        lines.append(f"rate_low = {_toml_float(entry.rate_low)}")
    if entry.rate_high is not None:
        lines.append(f"rate_high = {_toml_float(entry.rate_high)}")
    if entry.score is not None:
        lines.append(f"score = {_toml_float(entry.score)}")
    if entry.wasted_minutes is not None:
        lines.append(f"wasted_minutes = {_toml_float(entry.wasted_minutes)}")
    return lines


def _parse_entries(value: object) -> tuple[Entry, ...]:
    if not isinstance(value, list):
        raise QuarantineError("entry must be an array of tables")
    entries: list[Entry] = []
    for index, item in enumerate(value, start=1):
        entries.append(_parse_entry(item, index))
    return tuple(entries)


def _parse_entry(value: object, index: int) -> Entry:
    what = f"entry {index}"
    if not isinstance(value, dict):
        raise QuarantineError(f"{what} is not a table")
    signature = _entry_signature(value, what)
    if "expires" not in value:
        raise QuarantineError(f"{what} is missing expires")
    expires = _required_date(value.get("expires"), f"{what} expires")
    reason = _optional_text(value.get("reason"), f"{what} reason") or ""
    bucket = _optional_text(value.get("bucket"), f"{what} bucket") or ""
    count = _optional_int(value.get("count"), f"{what} count")
    rate = _optional_float(value.get("rate"), f"{what} rate")
    first_seen = _optional_date(value.get("first_seen"), f"{what} first_seen")
    last_seen = _optional_date(value.get("last_seen"), f"{what} last_seen")
    jobs = _optional_string_array(value.get("jobs"), f"{what} jobs")
    issue = _optional_int(value.get("issue"), f"{what} issue")
    issue_url = _optional_text(value.get("issue_url"), f"{what} issue_url")
    issue_title = _optional_text(value.get("issue_title"), f"{what} issue_title")
    issue_basis = _optional_text(value.get("issue_basis"), f"{what} issue_basis")
    needs = _optional_bool(value.get("issue_needs_check"), f"{what} issue_needs_check")
    rate_low = _optional_float(value.get("rate_low"), f"{what} rate_low")
    rate_high = _optional_float(value.get("rate_high"), f"{what} rate_high")
    score = _optional_float(value.get("score"), f"{what} score")
    wasted = _optional_float(value.get("wasted_minutes"), f"{what} wasted_minutes")
    if count is not None and count < 0:
        raise QuarantineError(f"{what} count is negative")
    if rate is not None and rate < 0:
        raise QuarantineError(f"{what} rate is negative")
    for label, number in (
        ("rate_low", rate_low),
        ("rate_high", rate_high),
        ("score", score),
        ("wasted_minutes", wasted),
    ):
        if number is not None and number < 0:
            raise QuarantineError(f"{what} {label} is negative")
    # A check-only row has no window dates. Audit ignores them; keep the
    # expiry date so the Entry stays fully populated.
    return Entry(
        signature=signature,
        expires=expires,
        reason=reason,
        bucket=bucket,
        count=count if count is not None else 0,
        rate=rate if rate is not None else 0.0,
        first_seen=first_seen or expires,
        last_seen=last_seen or expires,
        jobs=tuple(jobs),
        issue=issue,
        issue_url=issue_url,
        issue_title=issue_title,
        issue_basis=issue_basis,
        issue_needs_check=needs,
        rate_low=rate_low,
        rate_high=rate_high,
        score=score,
        wasted_minutes=wasted,
    )


def _entry_signature(value: Mapping[str, Any], what: str) -> str:
    has_signature = "signature" in value
    has_id = "id" in value
    if not has_signature and not has_id:
        raise QuarantineError(f"{what} is missing signature")
    signature = (
        _optional_text(value.get("signature"), f"{what} signature") if has_signature else None
    )
    identifier = _optional_text(value.get("id"), f"{what} id") if has_id else None
    if has_signature and signature is None:
        raise QuarantineError(f"{what} signature is empty")
    if has_id and identifier is None:
        raise QuarantineError(f"{what} id is empty")
    if signature is not None and identifier is not None and signature != identifier:
        raise QuarantineError(f"{what} id and signature disagree")
    if signature is not None:
        return signature
    assert identifier is not None
    return identifier


def _finding_line(
    signature: str,
    expires: date,
    seen: date | None,
    expired: bool,
    quiet: bool,
    horizon: date | None,
    quiet_days: int,
    today: date,
) -> str:
    shown = _one_line(signature)
    if not expired and not quiet:
        seen_text = seen.isoformat() if seen is not None else "never"
        return f"{'OK':<7} {shown}  expires {expires.isoformat()}, last seen {seen_text}"
    parts: list[str] = []
    if expired:
        parts.append(f"expired {expires.isoformat()} (today {today.isoformat()})")
    if quiet:
        if seen is None:
            parts.append("not in the corpus")
        else:
            horizon_text = horizon.isoformat() if horizon is not None else "none"
            parts.append(
                f"last seen {seen.isoformat()} "
                f"(more than {quiet_days} days before horizon {horizon_text})"
            )
    if expired and quiet:
        label = "STALE"
    elif expired:
        label = "EXPIRED"
    else:
        label = "QUIET"
    return f"{label:<7} {shown}  " + "; ".join(parts)


def _one_line(signature: str) -> str:
    return signature.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")


def _required_int(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise QuarantineError(f"{what} is not an integer")
    return value


def _optional_int(value: object, what: str) -> int | None:
    if value is None:
        return None
    return _required_int(value, what)


def _optional_float(value: object, what: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QuarantineError(f"{what} is not a number")
    return float(value)


def _required_date(value: object, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            raise QuarantineError(f"{what} is not a YYYY-MM-DD date") from None
    raise QuarantineError(f"{what} is not a date")


def _optional_date(value: object, what: str) -> date | None:
    if value is None:
        return None
    return _required_date(value, what)


def _optional_text(value: object, what: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise QuarantineError(f"{what} is not a string")
    return value or None


def _optional_bool(value: object, what: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise QuarantineError(f"{what} is not a boolean")
    return value


def _optional_string_array(value: object, what: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise QuarantineError(f"{what} is not an array")
    items: list[str] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, str):
            raise QuarantineError(f"{what} item {index} is not a string")
        items.append(item)
    return tuple(items)
