"""Flag signatures that are new, getting worse, or have gone quiet.

The weekly report lists whatever fired in the last seven days. That list
looks the same when a signature just appeared, doubled, or has been doing
it all quarter. This compares rolling windows so the change is the result:
first time we have seen it, clearly worse than the previous window, still
ticking along, or it was firing and then stopped.

Windows are trailing blocks of days that end on an injected UTC date, not
calendar weeks. The corpus already stores the UTC calendar date of each
flake (the first ten characters of GitHub's timestamp), so nothing here
converts time zones. The clock is only read for the CLI's default date.

Both oracles count. A record is one occurrence. Blank signatures are
skipped, and a date that does not parse is counted under ignored instead
of being dropped on the floor. Buckets are not applied: a designed failure
that suddenly doubles is still a change worth seeing. Gone-quiet means the
counts stopped, not that the flake is fixed.
"""

from __future__ import annotations

import datetime
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

NEW = "new"
RISING = "rising"
STEADY = "steady"
GONE_QUIET = "gone-quiet"
# Actionable classes first. Steady is the remainder, so it goes last.
STATUSES: tuple[str, ...] = (NEW, RISING, GONE_QUIET, STEADY)

DEFAULT_WINDOW_DAYS = 7
DEFAULT_HISTORY = 4

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_STATUS_ORDER = {status: index for index, status in enumerate(STATUSES)}


def utc_today() -> datetime.date:
    """The current UTC calendar date. The CLI's default, and nothing else."""
    return datetime.datetime.now(datetime.UTC).date()


def _positive_int(name: str, value: object, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer >= {minimum}")
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _positive_ratio(value: object) -> float:
    # bool is an int, and float(True) is 1.0, which would sneak through.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("rise_ratio must be a finite number > 0")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("rise_ratio must be a finite number > 0")
    return number


@dataclass(frozen=True, slots=True)
class Window:
    """Inclusive calendar-date range. `end` is the last day that counts."""

    start: datetime.date
    end: datetime.date

    def covers(self, day: datetime.date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Gates for the four classes. See docs/trends.md for the comparisons."""

    new_min: int = 1
    rise_ratio: float = 2.0
    rise_min: int = 3
    quiet_min: int = 2

    def __post_init__(self) -> None:
        new_min = _positive_int("new_min", self.new_min, 1)
        rise_min = _positive_int("rise_min", self.rise_min, 1)
        quiet_min = _positive_int("quiet_min", self.quiet_min, 1)
        rise_ratio = _positive_ratio(self.rise_ratio)
        object.__setattr__(self, "new_min", new_min)
        object.__setattr__(self, "rise_min", rise_min)
        object.__setattr__(self, "quiet_min", quiet_min)
        object.__setattr__(self, "rise_ratio", rise_ratio)


DEFAULT_THRESHOLDS = Thresholds()


@dataclass(frozen=True, slots=True)
class Ignored:
    """Flake records that could not be counted, and why."""

    no_signature: int = 0
    bad_date: int = 0
    bad_record: int = 0

    def total(self) -> int:
        return self.no_signature + self.bad_date + self.bad_record


@dataclass(frozen=True, slots=True)
class SignatureTrend:
    signature: str
    status: str
    recent: int
    prior: int
    weeks: tuple[int, ...]
    total: int
    first_seen: datetime.date
    last_seen: datetime.date


@dataclass(frozen=True, slots=True)
class TrendReport:
    as_of: datetime.date
    window_days: int
    windows: tuple[Window, ...]
    thresholds: Thresholds
    ignored: Ignored
    signatures: tuple[SignatureTrend, ...]

    @property
    def recent_window(self) -> Window:
        return self.windows[-1]

    @property
    def prior_window(self) -> Window:
        return self.windows[-2]

    def counts(self) -> dict[str, int]:
        found = {status: 0 for status in STATUSES}
        for row in self.signatures:
            found[row.status] += 1
        return found


def rolling_windows(today: datetime.date, window_days: int, history: int) -> tuple[Window, ...]:
    """`history` contiguous windows, oldest first. The last one ends on `today`.

    Each window is `window_days` long and inclusive. The next window starts
    the day after the previous one ends, so a flake lands in at most one.
    """
    _require_date(today, "today")
    window_days = _positive_int("window", window_days, 1)
    history = _positive_int("history", history, 2)
    newest_first: list[Window] = []
    end = today
    for _ in range(history):
        start = end - datetime.timedelta(days=window_days - 1)
        newest_first.append(Window(start, end))
        end = start - datetime.timedelta(days=1)
    newest_first.reverse()
    return tuple(newest_first)


def parse_today(value: str | None) -> datetime.date:
    """Parse a YYYY-MM-DD flag. None means the current UTC date."""
    if value is None:
        return utc_today()
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError(f"today must be YYYY-MM-DD, got {value!r}")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"today must be YYYY-MM-DD, got {value!r}") from exc


def trends(
    state: Mapping[str, Any],
    today: datetime.date,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    history: int = DEFAULT_HISTORY,
    thresholds: Thresholds | None = None,
) -> TrendReport:
    """Classify signatures in `state` against windows ending on `today`.

    `state` is the corpus mapping (`flakes` is a list of records). The
    mapping is not modified. Signatures outside the two latest windows,
    first appearances below `new_min`, and disappearances below `quiet_min`
    are left out: they are not one of the four classes this week.
    """
    if not isinstance(state, Mapping):
        raise TypeError("state must be a mapping")
    gates = DEFAULT_THRESHOLDS if thresholds is None else thresholds
    if not isinstance(gates, Thresholds):
        raise TypeError("thresholds must be a Thresholds")
    windows = rolling_windows(today, window_days, history)
    flakes = _flake_list(state)
    grouped, ignored = _group(flakes)
    recent = windows[-1]
    rows: list[SignatureTrend] = []
    for signature, dates in grouped.items():
        weeks = tuple(sum(1 for day in dates if window.covers(day)) for window in windows)
        status = _status_for(
            recent=weeks[-1],
            prior=weeks[-2],
            first_seen=dates[0],
            recent_window=recent,
            thresholds=gates,
        )
        if status is None:
            continue
        rows.append(
            SignatureTrend(
                signature=signature,
                status=status,
                recent=weeks[-1],
                prior=weeks[-2],
                weeks=weeks,
                total=len(dates),
                first_seen=dates[0],
                last_seen=dates[-1],
            )
        )
    rows.sort(key=lambda row: (_STATUS_ORDER[row.status], -row.recent, -row.prior, row.signature))
    return TrendReport(
        as_of=today,
        window_days=window_days,
        windows=windows,
        thresholds=gates,
        ignored=ignored,
        signatures=tuple(rows),
    )


def render_text(report: TrendReport) -> str:
    """Plain-text report. Ends with a single newline."""
    counts = report.counts()
    recent = report.recent_window
    prior = report.prior_window
    ratio = _format_ratio(report.thresholds.rise_ratio)
    header = [
        f"trends as of {report.as_of.isoformat()}",
        f"recent {recent.start.isoformat()}..{recent.end.isoformat()} ({report.window_days}d)",
        f"prior  {prior.start.isoformat()}..{prior.end.isoformat()} ({report.window_days}d)",
        (
            f"thresholds  new>={report.thresholds.new_min}"
            f"  rising recent>={report.thresholds.rise_min} x{ratio}"
            f"  quiet prior>={report.thresholds.quiet_min}"
        ),
    ]
    if report.ignored.total():
        ignored = report.ignored
        header.append(
            "ignored  "
            f"no-signature {ignored.no_signature}, "
            f"bad-date {ignored.bad_date}, "
            f"bad-record {ignored.bad_record}"
        )
    header.append("  ".join(f"{status} {counts[status]}" for status in STATUSES))
    blocks: list[str] = []
    for status in STATUSES:
        group = [row for row in report.signatures if row.status == status]
        if not group:
            continue
        lines = [f"{status} ({len(group)})"]
        for row in group:
            if row.status == NEW:
                lines.append(f"  [{row.recent}] {row.signature}")
            else:
                lines.append(f"  [{row.recent} prior {row.prior}] {row.signature}")
            weeks = " ".join(str(count) for count in row.weeks)
            lines.append(
                f"      {row.first_seen.isoformat()} .. {row.last_seen.isoformat()}  weeks {weeks}"
            )
        blocks.append("\n".join(lines))
    parts = ["\n".join(header)]
    if blocks:
        parts.append("\n\n".join(blocks))
    else:
        parts.append("no signatures in this window")
    return "\n\n".join(parts) + "\n"


def to_dict(report: TrendReport) -> dict[str, Any]:
    """JSON-ready mapping. Key order is part of the contract."""
    return {
        "as_of": report.as_of.isoformat(),
        "window_days": report.window_days,
        "history": len(report.windows),
        "recent": _window_dict(report.recent_window),
        "prior": _window_dict(report.prior_window),
        "windows": [_window_dict(window) for window in report.windows],
        "thresholds": {
            "new_min": report.thresholds.new_min,
            "rise_ratio": report.thresholds.rise_ratio,
            "rise_min": report.thresholds.rise_min,
            "quiet_min": report.thresholds.quiet_min,
        },
        "ignored": {
            "no_signature": report.ignored.no_signature,
            "bad_date": report.ignored.bad_date,
            "bad_record": report.ignored.bad_record,
        },
        "counts": report.counts(),
        "signatures": [
            {
                "signature": row.signature,
                "status": row.status,
                "recent": row.recent,
                "prior": row.prior,
                "weeks": list(row.weeks),
                "total": row.total,
                "first_seen": row.first_seen.isoformat(),
                "last_seen": row.last_seen.isoformat(),
            }
            for row in report.signatures
        ],
    }


def render_json(report: TrendReport) -> str:
    """JSON text of `to_dict`, with a trailing newline."""
    return json.dumps(to_dict(report), indent=2, ensure_ascii=False) + "\n"


def _window_dict(window: Window) -> dict[str, str]:
    return {"start": window.start.isoformat(), "end": window.end.isoformat()}


def _format_ratio(value: float) -> str:
    return f"{value:g}"


def _require_date(value: object, name: str) -> datetime.date:
    # datetime is a date subclass, and mixing the two breaks day arithmetic.
    if isinstance(value, datetime.datetime) or not isinstance(value, datetime.date):
        raise TypeError(f"{name} must be a datetime.date")
    return value


def _flake_list(state: Mapping[str, Any]) -> list[Any]:
    if "flakes" not in state or state["flakes"] is None:
        return []
    flakes = state["flakes"]
    if not isinstance(flakes, list):
        raise TypeError("flakes must be a list")
    return flakes


def _clean_signature(value: str) -> str:
    # Keep internal double spaces, so two signatures that differ only there
    # stay two signatures. Newlines would break the text report's one-line
    # shape, so those become spaces.
    return value.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()


def _parse_flake_date(value: object) -> datetime.date | None:
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 10 and _DATE.fullmatch(text):
        day = text
    elif len(text) > 10 and text[10] == "T" and _DATE.fullmatch(text[:10]):
        day = text[:10]
    else:
        return None
    try:
        return datetime.date.fromisoformat(day)
    except ValueError:
        return None


def _group(flakes: list[Any]) -> tuple[dict[str, list[datetime.date]], Ignored]:
    no_signature = 0
    bad_date = 0
    bad_record = 0
    grouped: dict[str, list[datetime.date]] = {}
    for flake in flakes:
        if not isinstance(flake, Mapping):
            bad_record += 1
            continue
        if "sig" not in flake or flake.get("sig") is None:
            no_signature += 1
            continue
        raw = flake.get("sig")
        if not isinstance(raw, str):
            bad_record += 1
            continue
        signature = _clean_signature(raw)
        if not signature:
            no_signature += 1
            continue
        day = _parse_flake_date(flake.get("date"))
        if day is None:
            bad_date += 1
            continue
        grouped.setdefault(signature, []).append(day)
    for dates in grouped.values():
        dates.sort()
    ignored = Ignored(no_signature=no_signature, bad_date=bad_date, bad_record=bad_record)
    return grouped, ignored


def _status_for(
    *,
    recent: int,
    prior: int,
    first_seen: datetime.date,
    recent_window: Window,
    thresholds: Thresholds,
) -> str | None:
    """One signature. None means it is not part of this week's report.

    Order is fixed, so a brand-new burst is new and not also rising:

    new         first occurrence is inside the latest window and the latest
                count is at least new_min
    gone-quiet  nothing in the latest window, and the previous window has
                at least quiet_min
    rising      latest count is at least rise_min, strictly above the
                previous window, and (unless the previous window is empty)
                at least rise_ratio times that window
    steady      anything else that still occurred in the latest window
    """
    if recent_window.covers(first_seen):
        if recent >= thresholds.new_min:
            return NEW
        return None
    if recent == 0:
        if prior >= thresholds.quiet_min:
            return GONE_QUIET
        return None
    if (
        recent >= thresholds.rise_min
        and recent > prior
        and (prior == 0 or recent >= prior * thresholds.rise_ratio)
    ):
        return RISING
    return STEADY
