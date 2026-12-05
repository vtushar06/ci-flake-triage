"""A single HTML file of the corpus a maintainer can open in a browser.

The markdown reports are the record that lives in git. This page is the
same numbers arranged for scanning: counts, the five buckets, one point
per day, and every signature. It reads the local state and stops. Log
text is untrusted, so anything that came from the corpus is escaped and
the page does not load a script, a stylesheet, or a font from anywhere
else.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import string
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import paths
from .classify import classify
from .providers.links import gitlab_job_url, gitlab_origin

# The classify buckets, in the order the markdown report uses. A flake
# that has not been through extract has no "sig" key at all; that is
# "pending", not no-log. Collapsing the two is how a 403 once looked
# like a missing log.
BUCKETS: tuple[tuple[str, str], ...] = (
    ("test", "test failures"),
    ("designed", "designed failures"),
    ("infra", "infrastructure"),
    ("unknown", "unmatched"),
    ("no-log", "no retrievable log"),
)
_BUCKET_LABELS = dict(BUCKETS)

_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_DIGITS_RE = re.compile(r"[0-9]+\Z")
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_CLASS_RE = re.compile(r"[^a-z0-9-]")

SVG_W = 640.0
SVG_H = 88.0
SVG_PAD_X = 8.0
SVG_PAD_Y = 10.0

_COLUMNS: tuple[tuple[str, str, bool], ...] = (
    ("flakes", "flakes", True),
    ("signature", "signature", False),
    ("bucket", "bucket", False),
    ("first", "first seen", False),
    ("last", "last seen", False),
    ("jobs", "jobs", False),
    ("latest", "latest", False),
)


@dataclass(frozen=True)
class Stat:
    label: str
    value: int


@dataclass(frozen=True)
class BucketStat:
    key: str
    label: str
    flakes: int
    signatures: int
    share: float


@dataclass(frozen=True)
class SignatureRow:
    signature: str
    count: int
    bucket: str
    bucket_label: str
    first: str
    last: str
    jobs: tuple[str, ...]
    example_url: str | None
    example_date: str


@dataclass(frozen=True)
class DashboardModel:
    repo: str
    workflow: str
    generated: str
    window_start: str
    window_end: str
    runs: int
    reruns: int
    flakes: int
    with_signature: int
    signatures: int
    rerun_confirmed: int
    corroborated: int
    other_oracle: int
    pending: int
    undated: int
    summary: tuple[Stat, ...]
    buckets: tuple[BucketStat, ...]
    daily: tuple[tuple[str, int], ...]
    rows: tuple[SignatureRow, ...]
    caption: str
    provider: str = "github"
    endpoint: str = ""


def utc_today() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def build_model(state: Mapping[str, Any], *, today: dt.date | None = None) -> DashboardModel:
    """Pure view of a corpus. Does not fetch, write, or mutate `state`."""
    flakes = _flake_list(state)
    runs = _run_map(state)
    generated = (today or utc_today()).isoformat()

    reruns = 0
    run_dates: list[str] = []
    for run_id, run in runs.items():
        if not isinstance(run, Mapping):
            raise TypeError(f"run {run_id} is not an object")
        if _attempts(run) > 1:
            reruns += 1
        created = _iso(run.get("created"))
        if created:
            run_dates.append(created)

    rerun_confirmed = 0
    corroborated = 0
    other_oracle = 0
    pending = 0
    undated = 0
    with_signature = 0
    by_sig: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    bucket_flakes: dict[str, int] = defaultdict(int)
    bucket_sigs: dict[str, set[str]] = defaultdict(set)
    repo = _as_str(state.get("repo"))
    provider = _as_str(state.get("provider")) or "github"
    endpoint = _as_str(state.get("endpoint"))

    for flake in flakes:
        bucket = _bucket_of(flake)
        bucket_flakes[bucket] += 1
        if bucket == "pending":
            pending += 1
        oracle = _oracle(flake)
        if oracle == "rerun":
            rerun_confirmed += 1
        elif oracle == "corroborated":
            corroborated += 1
        else:
            other_oracle += 1
        if _iso(flake.get("date")) is None:
            undated += 1
        sig = _signature(flake)
        if sig is None:
            continue
        with_signature += 1
        by_sig[sig].append(flake)
        bucket_sigs[bucket].add(sig)

    total = len(flakes)
    buckets = _bucket_stats(bucket_flakes, bucket_sigs, total)
    daily = _daily(run_dates, flakes)
    rows = tuple(
        sorted(
            (
                _row(repo, sig, group, provider=provider, endpoint=endpoint)
                for sig, group in by_sig.items()
            ),
            key=_row_sort,
        )
    )
    caption = _caption(daily, undated)
    window_start = daily[0][0] if daily else ""
    window_end = daily[-1][0] if daily else ""

    summary = [
        Stat("Completed runs", len(runs)),
        Stat("Re-run by hand", reruns),
        Stat("Confirmed flakes", total),
        Stat("With a signature", with_signature),
        Stat("Signatures", len(by_sig)),
        Stat("Rerun-confirmed", rerun_confirmed),
        Stat("Corroborated", corroborated),
    ]
    if other_oracle:
        summary.append(Stat("Other oracle", other_oracle))
    if pending:
        summary.append(Stat("Not extracted yet", pending))

    return DashboardModel(
        repo=repo,
        workflow=_as_str(state.get("workflow")),
        generated=generated,
        window_start=window_start,
        window_end=window_end,
        runs=len(runs),
        reruns=reruns,
        flakes=total,
        with_signature=with_signature,
        signatures=len(by_sig),
        rerun_confirmed=rerun_confirmed,
        corroborated=corroborated,
        other_oracle=other_oracle,
        pending=pending,
        undated=undated,
        summary=tuple(summary),
        buckets=buckets,
        daily=daily,
        rows=rows,
        caption=caption,
        provider=provider,
        endpoint=endpoint,
    )


def render_html(model: DashboardModel, template: str | None = None) -> str:
    """Fill the bundled template. `template` is for tests and overrides."""
    raw = template if template is not None else template_text()
    repo = model.repo or "No repository yet"
    title = "Flake dashboard" if not model.repo else f"Flakes · {model.repo}"
    return string.Template(raw).substitute(
        title=_esc(title),
        heading=_esc(repo),
        meta=_esc(_meta(model)),
        summary=_summary_html(model),
        buckets=_buckets_html(model),
        sparkline=_sparkline_html(model),
        spark_caption=_esc(model.caption) if model.daily else "",
        head=_head_html(),
        rows=_rows_html(model),
        footer=_esc(_footer()),
    )


def template_text() -> str:
    path = paths.resource("dashboard.html.tmpl")
    return path.read_text(encoding="utf-8")


def _flake_list(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    flakes = state.get("flakes", [])
    if not isinstance(flakes, list):
        raise TypeError("corpus flakes must be a list")
    out: list[Mapping[str, Any]] = []
    for index, flake in enumerate(flakes):
        if not isinstance(flake, Mapping):
            raise TypeError(f"flake {index} is not an object")
        out.append(flake)
    return out


def _run_map(state: Mapping[str, Any]) -> Mapping[str, Any]:
    runs = state.get("runs", {})
    if not isinstance(runs, Mapping):
        raise TypeError("corpus runs must be an object")
    return runs


def _attempts(run: Mapping[str, Any]) -> int:
    value = run.get("attempts", 1)
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    return value


def _oracle(flake: Mapping[str, Any]) -> str:
    # A corpus written before the second oracle has no field. Those
    # records are the rerun oracle they came from.
    text = _as_str(flake.get("oracle")).strip()
    return text or "rerun"


def _bucket_of(flake: Mapping[str, Any]) -> str:
    if "sig" not in flake:
        return "pending"
    sig = flake.get("sig")
    if sig is None:
        return "no-log"
    if not isinstance(sig, str):
        sig = str(sig)
    raw = flake.get("raw")
    raw_s = raw if isinstance(raw, str) else ""
    bucket, _why = classify(sig, raw_s)
    if isinstance(bucket, str) and bucket:
        return bucket
    return "unknown"


def _signature(flake: Mapping[str, Any]) -> str | None:
    """The original signature, or None when there is nothing to list.

    Grouping keeps the original text, so two lines that differ only by
    a newline stay two rows. The cell shows the line with whitespace
    collapsed, because a newline would still be one table row visually
    and would break out of an attribute.
    """
    sig = flake.get("sig")
    if not isinstance(sig, str):
        return None
    if not _flat(sig):
        return None
    return sig


def _bucket_stats(
    flakes: Mapping[str, int],
    sigs: Mapping[str, set[str]],
    total: int,
) -> tuple[BucketStat, ...]:
    order = [key for key, _label in BUCKETS]
    extras = sorted(key for key in flakes if key not in _BUCKET_LABELS and key != "pending")
    if flakes.get("pending"):
        extras.append("pending")
    stats: list[BucketStat] = []
    for key in order + extras:
        count = flakes.get(key, 0)
        label = _BUCKET_LABELS.get(key, "not extracted yet" if key == "pending" else key)
        share = (100.0 * count / total) if total else 0.0
        stats.append(
            BucketStat(
                key=key,
                label=label,
                flakes=count,
                signatures=len(sigs.get(key, ())),
                share=share,
            )
        )
    return tuple(stats)


def _daily(
    run_dates: Sequence[str], flakes: Sequence[Mapping[str, Any]]
) -> tuple[tuple[str, int], ...]:
    dates = list(run_dates)
    counts: dict[str, int] = defaultdict(int)
    for flake in flakes:
        when = _iso(flake.get("date"))
        if not when:
            continue
        dates.append(when)
        counts[when] += 1
    if not dates:
        return ()
    start, end = min(dates), max(dates)
    return tuple((day, counts[day]) for day in _daterange(start, end))


def _daterange(start: str, end: str) -> list[str]:
    cursor = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end)
    days: list[str] = []
    while cursor <= last:
        days.append(cursor.isoformat())
        cursor += dt.timedelta(days=1)
    return days


def _row(
    repo: str,
    sig: str,
    group: Sequence[Mapping[str, Any]],
    *,
    provider: str = "github",
    endpoint: str = "",
) -> SignatureRow:
    bucket = _bucket_of(group[0])
    dates = sorted(when for flake in group if (when := _iso(flake.get("date"))))
    jobs = tuple(sorted({name for flake in group if (name := _job_name(flake))}))
    example = max(group, key=_example_rank)
    example_date = _iso(example.get("date")) or ""
    return SignatureRow(
        signature=sig,
        count=len(group),
        bucket=bucket,
        bucket_label=_BUCKET_LABELS.get(
            bucket, "not extracted yet" if bucket == "pending" else bucket
        ),
        first=dates[0] if dates else "",
        last=dates[-1] if dates else "",
        jobs=jobs,
        example_url=_example_url(repo, example, provider=provider, endpoint=endpoint),
        example_date=example_date,
    )


def _row_sort(row: SignatureRow) -> tuple[int, str]:
    return (-row.count, row.signature)


def _example_rank(flake: Mapping[str, Any]) -> tuple[str, int, int]:
    return (
        _iso(flake.get("date")) or "",
        _nat(flake.get("run_id")),
        _nat(flake.get("job_id")),
    )


def _job_name(flake: Mapping[str, Any]) -> str:
    return _flat(flake.get("job"))


def _nat(value: object) -> int:
    text = _digits(value)
    if text is None:
        return -1
    return int(text)


def _digits(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        return None
    if _DIGITS_RE.fullmatch(text) is None:
        return None
    return text


def _example_url(
    repo: str,
    flake: Mapping[str, Any],
    *,
    provider: str,
    endpoint: str,
) -> str | None:
    if provider == "gitlab":
        remembered = flake.get("web_url")
        return gitlab_job_url(
            repo,
            flake.get("job_id"),
            endpoint or None,
            remembered=remembered if isinstance(remembered, str) else None,
        )
    return _github_job_url(repo, flake)


def _github_job_url(repo: str, flake: Mapping[str, Any]) -> str | None:
    """A GitHub job URL, or None when the ids are not safe to put in one.

    The repo, run id and job id all come from the corpus. Only a single
    owner/name and ASCII digits become a link. Anything else stays text,
    so a log line cannot turn into a javascript: URL.
    """
    if _REPO_RE.fullmatch(repo) is None:
        return None
    run_id = _digits(flake.get("run_id"))
    job_id = _digits(flake.get("job_id"))
    if run_id is None or job_id is None:
        return None
    return f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}"


def _caption(daily: Sequence[tuple[str, int]], undated: int) -> str:
    if not daily:
        text = "No dated flakes or runs yet."
        return f"{text} {_undated_sentence(undated)}" if undated else text
    if len(daily) == 1:
        day, count = daily[0]
        if count == 0:
            text = f"The line covers {day}, and that day has no flake."
        else:
            text = f"The line covers {day}, with {plural(count, 'flake')}."
        return f"{text} {_undated_sentence(undated)}" if undated else text

    quiet = sum(1 for _day, count in daily if count == 0)
    peak = max(count for _day, count in daily)
    parts: list[str] = []
    if peak > 0:
        peak_date = next(day for day, count in daily if count == peak)
        parts.append(f"The busiest day was {peak_date}, with {plural(peak, 'flake')}.")
    parts.append(_span_sentence(len(daily), quiet))
    if undated:
        parts.append(_undated_sentence(undated))
    return " ".join(parts)


def _span_sentence(days: int, quiet: int) -> str:
    span = f"The line covers {plural(days, 'day')}"
    if quiet == days:
        return span + ", and none of them has a flake."
    if quiet == 0:
        return span + ", and every day has at least one flake."
    if quiet == 1:
        return span + ", 1 of them quiet."
    return span + f", {quiet} of them quiet."


def _undated_sentence(count: int) -> str:
    if count == 1:
        return "1 flake had no usable date and is not on the line."
    return f"{count} flakes had no usable date and are not on the line."


def plural(count: int, singular: str) -> str:
    if count == 1:
        return f"1 {singular}"
    return f"{count} {singular}s"


def _meta(model: DashboardModel) -> str:
    bits: list[str] = []
    if model.workflow:
        bits.append(model.workflow)
    if model.window_start and model.window_end:
        if model.window_start == model.window_end:
            bits.append(model.window_start)
        else:
            bits.append(f"{model.window_start} to {model.window_end}")
    elif not model.runs and not model.flakes:
        bits.append("no runs yet")
    bits.append(f"generated {model.generated}")
    return " · ".join(bits)


def _footer() -> str:
    import flaketriage

    version = str(getattr(flaketriage, "__version__", "")).strip()
    name = f"flaketriage {version}" if version else "flaketriage"
    return f"{name}. Counts are from the local corpus. This page did not fetch anything."


def _summary_html(model: DashboardModel) -> str:
    cells = []
    for stat in model.summary:
        cells.append(f"<div><dt>{_esc(stat.label)}</dt><dd>{_esc(stat.value)}</dd></div>")
    return '<dl class="stats">' + "".join(cells) + "</dl>"


def _buckets_html(model: DashboardModel) -> str:
    rows = []
    for stat in model.buckets:
        width = f"{stat.share:.1f}"
        css = _css_class(stat.key)
        fill = (
            f'<span class="track"><span class="fill {css}" style="width: {width}%"></span></span>'
            f'<span class="pct">{width}%</span>'
        )
        rows.append(
            "<tr>"
            f"<td>{_esc(stat.label)}</td>"
            f"<td>{fill}</td>"
            f'<td class="num">{stat.flakes}</td>'
            f'<td class="num">{stat.signatures}</td>'
            "</tr>"
        )
    return (
        "<table>"
        "<thead><tr>"
        "<th>bucket</th><th>share of flakes</th>"
        '<th class="num">flakes</th><th class="num">signatures</th>'
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _css_class(key: str) -> str:
    safe = _CLASS_RE.sub("", key.lower())
    return safe or "other"


def _sparkline_html(model: DashboardModel) -> str:
    if not model.daily:
        return f'<p class="meta">{_esc(model.caption)}</p>'
    values = [count for _day, count in model.daily]
    pts = _points(values)
    point_attr = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    base = SVG_H - SVG_PAD_Y
    area = point_attr + f" {pts[-1][0]:.1f},{base:.1f} {pts[0][0]:.1f},{base:.1f}"
    peak = max(values)
    peak_at = next(i for i, count in enumerate(values) if count == peak)
    cx, cy = pts[peak_at]
    title = _esc("Flakes per day")
    desc = _esc(model.caption)
    return (
        "<svg "
        f'viewBox="0 0 {SVG_W:.0f} {SVG_H:.0f}" width="100%" height="{SVG_H:.0f}" '
        'preserveAspectRatio="none" role="img" '
        'aria-labelledby="spark-title" aria-describedby="spark-desc">'
        f'<title id="spark-title">{title}</title>'
        f'<desc id="spark-desc">{desc}</desc>'
        f'<polygon points="{area}" fill="currentColor" opacity="0.12"></polygon>'
        f'<polyline points="{point_attr}" fill="none" stroke="currentColor" '
        'stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round"></polyline>'
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.5" fill="currentColor"></circle>'
        "</svg>"
    )


def _points(values: Sequence[int]) -> list[tuple[float, float]]:
    count = len(values)
    if count == 0:
        return []
    peak = max(values)
    scale = float(peak if peak > 0 else 1)
    inner_w = SVG_W - 2 * SVG_PAD_X
    inner_h = SVG_H - 2 * SVG_PAD_Y
    pts: list[tuple[float, float]] = []
    for index, value in enumerate(values):
        if count == 1:
            x = SVG_W / 2
        else:
            x = SVG_PAD_X + inner_w * index / (count - 1)
        y = SVG_PAD_Y + inner_h * (1 - (value / scale))
        pts.append((round(x, 1), round(y, 1)))
    return pts


def _head_html() -> str:
    cells = []
    for key, label, numeric in _COLUMNS:
        attrs = ' class="num"' if numeric else ""
        if key == "flakes":
            attrs += ' aria-sort="descending"'
        cells.append(f'<th{attrs}><button type="button" class="sort">{_esc(label)}</button></th>')
    return "".join(cells)


def _rows_html(model: DashboardModel) -> str:
    if not model.rows:
        span = len(_COLUMNS)
        return f'<tr><td colspan="{span}">No signatures yet.</td></tr>'
    return "".join(_row_html(model, row) for row in model.rows)


def _row_html(model: DashboardModel, row: SignatureRow) -> str:
    jobs = ", ".join(row.jobs) if row.jobs else "-"
    latest = _latest_html(model, row)
    return (
        "<tr>"
        f"{_cell(str(row.count), str(row.count), numeric=True)}"
        f"{_cell(_flat(row.signature), _flat(row.signature), extra_class='sig')}"
        f"{_cell(row.bucket_label, row.bucket)}"
        f"{_cell(row.first or '-', row.first)}"
        f"{_cell(row.last or '-', row.last)}"
        f"{_cell(jobs, jobs if row.jobs else '')}"
        f"{latest}"
        "</tr>"
    )


def _latest_html(model: DashboardModel, row: SignatureRow) -> str:
    url = _url_for(
        model.repo,
        row.example_url,
        provider=model.provider,
        endpoint=model.endpoint,
    )
    label = row.example_date or ("log" if url else "-")
    sort = row.example_date
    if url:
        inner = f'<a href="{_esc(url)}">{_esc(label)}</a>'
    else:
        inner = _esc(label)
    return f'<td data-sort="{_esc(sort)}">{inner}</td>'


_JOB_URL_RE = re.compile(
    r"https://github.com/"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/actions/runs/([0-9]+)/job/([0-9]+)\Z"
)


def _url_for(
    repo: str,
    url: str | None,
    *,
    provider: str = "github",
    endpoint: str = "",
) -> str | None:
    """Use a stored job URL only when it is exactly the one we would build.

    Render checks again so a hand-built row cannot put a different host,
    a query string, or a quote into the href.
    """
    if not url:
        return None
    match = _JOB_URL_RE.fullmatch(url)
    if match is not None and match.group(1) == repo:
        return url
    if provider == "gitlab" and _gitlab_job_ok(repo, url, endpoint):
        return url
    return None


def _gitlab_job_ok(repo: str, url: str, endpoint: str) -> bool:
    parsed = urlsplit(url)
    origin = gitlab_origin(endpoint)
    if origin is None or f"{parsed.scheme}://{parsed.netloc}" != origin:
        return False
    if parsed.query or parsed.fragment:
        return False
    marker = "/-/jobs/"
    if marker not in parsed.path:
        return False
    project, job = parsed.path.split(marker, 1)
    project = project.strip("/")
    prefix = urlsplit(endpoint).path.strip("/")
    if prefix and project.startswith(prefix + "/"):
        project = project[len(prefix) + 1 :]
    elif prefix and project == prefix:
        return False
    if project != repo or not job.isdigit() or job.startswith("0"):
        return False
    expected = gitlab_job_url(repo, job, endpoint)
    return expected is not None and expected.rstrip("/") == url.rstrip("/")


def _cell(text: str, sort: str, *, numeric: bool = False, extra_class: str = "") -> str:
    classes = []
    if numeric:
        classes.append("num")
    if extra_class:
        classes.append(extra_class)
    class_attr = f' class="{" ".join(classes)}"' if classes else ""
    type_attr = ' data-type="num"' if numeric else ""
    return f'<td{class_attr}{type_attr} data-sort="{_esc(sort)}">{_esc(text)}</td>'


def _iso(value: object) -> str | None:
    if not isinstance(value, str) or _ISO_DATE_RE.fullmatch(value) is None:
        return None
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat()


def _as_str(value: object) -> str:
    if isinstance(value, str):
        return value
    return ""


def _flat(value: object) -> str:
    text = value if isinstance(value, str) else "" if value is None else str(value)
    cleaned: list[str] = []
    for ch in text:
        if ch in "\n\r\t" or not ch.isprintable():
            cleaned.append(" ")
        else:
            cleaned.append(ch)
    return " ".join("".join(cleaned).split())


def _esc(value: object) -> str:
    return html.escape(_flat(value) if not isinstance(value, int) else str(value), quote=True)
