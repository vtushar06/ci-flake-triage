"""Write the reports maintainers actually read.

known-flakes.md  - every signature, bucketed, with occurrence links and
                   issue-match candidates
known-flakes.json - the same report as data, for anything that should not
                   scrape the markdown
weekly.md        - the last 7 UTC days, small enough to read in a minute

build_report decides the content. It does not fetch, does not write, and
does not modify the corpus it is given. full_report and weekly are the
thin wrappers that load state and write files. Both markdown and JSON are
rendered from that one model, and weekly is a second renderer over the
same occurrences, so the numbers cannot drift apart.
"""

from __future__ import annotations

import datetime
import difflib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import match as matcher
from .classify import classify
from .corroborate import oracle_of
from .paths import reports_dir
from .providers.links import job_url
from .store import CORROBORATED, RERUN, load_state
from .types import Corpus, Flake

BUCKETS = (
    ("test", "test failures"),
    ("designed", "designed failures - not real flakes"),
    ("infra", "infrastructure"),
    ("unknown", "unmatched - open these by hand"),
    ("no-log", "no retrievable log"),
)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _today() -> datetime.date:
    return datetime.datetime.now(datetime.UTC).date()


def _quality_warning(no_log: int, total: int) -> str | None:
    """A majority of no-log flakes means the window cannot be read as quiet.

    A fetch that fails is stored exactly like a log that is gone. In August
    that was a 403 on every new log, and the weekly report kept saying the
    flakes were confirmed while the signature list froze. The warning is how
    that looks in the header.
    """
    if total <= 0 or no_log * 2 <= total:
        return None
    return (
        f"Warning: {no_log} of {total} flakes in this window have no retrievable log. "
        "A failed log fetch is recorded the same way as a log that is gone, "
        "so this is a data problem until those logs can be read."
    )


def _shown(sig: str | None, width: int) -> str:
    # truncate FIRST, then neutralise markdown - log content is untrusted
    text = (sig or "(none)")[:width]
    text = text.replace("\r", " ").replace("\n", " ")
    return text.replace("`", "'").replace("|", "\\|")


def _families(sigs: list[str], ratio: float = 0.90) -> list[list[str]]:
    """Group similar signatures WITHOUT merging them.

    The k8s triage idea, kept behind a human gate. Measured on this corpus,
    a blind merge at 0.90 joins genuinely different tests (mount + stop,
    --since + --until), so families are suggestions, never collapsed counts.
    """
    out: list[list[str]] = []
    used: set[str] = set()
    for i, left in enumerate(sigs):
        if left in used:
            continue
        family = [left]
        for right in sigs[i + 1 :]:
            if right in used:
                continue
            if abs(len(left) - len(right)) > max(len(left), len(right)) * 0.10:
                continue
            if difflib.SequenceMatcher(None, left, right).ratio() >= ratio:
                family.append(right)
                used.add(right)
        if len(family) > 1:
            used.update(family)
            out.append(family)
    return out


def _link(state: Corpus, flake: Flake) -> str:
    provider = state.get("provider")
    endpoint = state.get("endpoint")
    remembered = flake.get("web_url")
    return job_url(
        state.get("repo") or "",
        flake["run_id"],
        flake["job_id"],
        provider=provider if isinstance(provider, str) else "github",
        endpoint=endpoint if isinstance(endpoint, str) else None,
        web_url=remembered if isinstance(remembered, str) else None,
    )


def _job_name(job: str) -> str:
    return job.split(" / ")[0]


@dataclass(frozen=True)
class IssueRef:
    number: int
    title: str
    basis: str
    needs_human: bool


@dataclass(frozen=True)
class ModelNote:
    cause: str
    confidence: str


@dataclass(frozen=True)
class Occurrence:
    run_id: str
    job_id: str
    job: str
    date: str
    oracle: str
    url: str


@dataclass(frozen=True)
class Row:
    signature: str | None
    count: int
    rerun: int
    corroborated: int
    start: str
    end: str
    jobs: tuple[str, ...]
    issue: IssueRef | None
    model: ModelNote | None
    occurrences: tuple[Occurrence, ...]


@dataclass(frozen=True)
class Family:
    total: int
    signatures: tuple[str, ...]


@dataclass(frozen=True)
class Bucket:
    key: str
    title: str
    rows: tuple[Row, ...]
    families: tuple[Family, ...]

    @property
    def flakes(self) -> int:
        return sum(row.count for row in self.rows)

    @property
    def signatures(self) -> int:
        return sum(1 for row in self.rows if row.signature)


@dataclass(frozen=True)
class Report:
    repo: str
    today: datetime.date
    run_count: int
    run_from: str
    run_to: str
    runs_rerun: int
    flake_count: int
    with_signature: int
    signature_count: int
    no_marker: int
    no_log: int
    rerun: int
    corroborated: int
    warning: str | None
    buckets: tuple[Bucket, ...]
    provider: str = "github"
    endpoint: str = ""


def _occurrence(state: Corpus, flake: Flake) -> Occurrence:
    # job_id is opaque: an int in corpora written before the v2 migration
    # and a string after it. Never inspect it, only carry it through.
    return Occurrence(
        run_id=str(flake["run_id"]),
        job_id=str(flake["job_id"]),
        job=flake["job"],
        date=flake["date"],
        oracle=oracle_of(flake),
        url=_link(state, flake),
    )


def _model_note(flakes: Sequence[Flake]) -> ModelNote | None:
    for flake in flakes:
        raw = flake.get("model")
        if isinstance(raw, dict) and raw.get("cause"):
            return ModelNote(str(raw["cause"]), str(raw.get("confidence", "")))
    return None


def _issue_ref(hit: Mapping[str, Any] | None) -> IssueRef | None:
    if not hit:
        return None
    return IssueRef(
        number=int(hit["issue"]),
        title=str(hit["title"]),
        basis=str(hit["basis"]),
        needs_human=bool(hit["needs_human"]),
    )


def build_report(
    state: Corpus,
    issues: list[dict[str, Any]],
    today: datetime.date,
) -> Report:
    """Pure report. `issues` is already fetched; pass [] to skip matches."""
    flakes = state["flakes"]
    runs = state["runs"]
    repo = state["repo"] or ""

    grouped: dict[str | None, list[Flake]] = {}
    for flake in flakes:
        grouped.setdefault(flake.get("sig"), []).append(flake)

    matched: dict[str, dict[str, Any]] = {}
    if issues:
        counts = {sig: len(members) for sig, members in grouped.items() if sig}
        if counts:
            for hit in matcher.match(counts, issues):
                matched[str(hit["sig"])] = hit

    no_log = no_marker = with_signature = rerun = corroborated = 0
    for flake in flakes:
        bucket, _why = classify(flake.get("sig"), flake.get("raw", ""))
        if bucket == "no-log":
            no_log += 1
        elif not flake.get("sig"):
            no_marker += 1
        else:
            with_signature += 1
        oracle = oracle_of(flake)
        if oracle == RERUN:
            rerun += 1
        elif oracle == CORROBORATED:
            corroborated += 1

    built: dict[str, list[Row]] = {key: [] for key, _title in BUCKETS}
    for sig, members in grouped.items():
        raw = members[0].get("raw") or ""
        bucket_name, _why = classify(sig, raw)
        if bucket_name not in built:
            bucket_name = "unknown"
        dates = sorted(str(member["date"]) for member in members)
        jobs = tuple(sorted({_job_name(member["job"]) for member in members} - {""}))
        occurrences = tuple(
            sorted(
                (_occurrence(state, member) for member in members),
                key=lambda item: (item.date, item.run_id, item.job_id),
                reverse=True,
            )
        )
        # None is no-log. "" is a log with no framework marker. Keep them apart.
        signature: str | None = None if sig is None else str(sig)
        built[bucket_name].append(
            Row(
                signature=signature,
                count=len(members),
                rerun=sum(1 for member in members if oracle_of(member) == RERUN),
                corroborated=sum(1 for member in members if oracle_of(member) == CORROBORATED),
                start=dates[0],
                end=dates[-1],
                jobs=jobs,
                issue=_issue_ref(matched.get(sig) if sig else None),
                model=_model_note(members),
                occurrences=occurrences,
            )
        )

    buckets: list[Bucket] = []
    for key, title in BUCKETS:
        rows = tuple(sorted(built[key], key=lambda item: (-item.count, item.signature or "")))
        if not rows:
            continue
        present = [row.signature for row in rows if row.signature]
        counts = {row.signature: row.count for row in rows if row.signature}
        families = tuple(
            Family(sum(counts[sig] for sig in family), tuple(family))
            for family in _families(present)
        )
        buckets.append(Bucket(key, title, rows, families))

    created = sorted(run["created"] for run in runs.values())
    return Report(
        repo=repo,
        today=today,
        run_count=len(runs),
        run_from=created[0] if created else "",
        run_to=created[-1] if created else "",
        runs_rerun=sum(1 for run in runs.values() if run["attempts"] > 1),
        flake_count=len(flakes),
        with_signature=with_signature,
        signature_count=sum(1 for sig in grouped if sig),
        no_marker=no_marker,
        no_log=no_log,
        rerun=rerun,
        corroborated=corroborated,
        warning=_quality_warning(no_log, len(flakes)),
        buckets=tuple(buckets),
        provider=_provider_name(state),
        endpoint=_endpoint_text(state),
    )


def _window(row: Row) -> str:
    if row.start == row.end:
        return row.start
    return f"{row.start} to {row.end}"


def _issue_cell(issue: IssueRef | None) -> str:
    if issue is None:
        return ""
    flag = " needs-check" if issue.needs_human else ""
    return f"#{issue.number}{flag}"


def _provider_name(state: Corpus) -> str:
    value = state.get("provider")
    if value in ("github", "gitlab"):
        return str(value)
    return "github"


def _endpoint_text(state: Corpus) -> str:
    value = state.get("endpoint")
    if isinstance(value, str):
        return value
    return ""


def render_markdown(report: Report, appendix: str | None = None) -> str:
    lines = [f"# known flakes - {report.repo}", ""]
    if report.provider == "gitlab" and report.endpoint:
        lines.append(f"Read from GitLab at {report.endpoint}.")
        lines.append("")
    lines.append(
        f"Generated {report.today.isoformat()}. "
        f"{report.run_count} completed runs ({report.run_from} to {report.run_to}), "
        f"{report.runs_rerun} re-run by hand, "
        f"{report.flake_count} flakes - {report.with_signature} of them in "
        f"{plural(report.signature_count, 'signature')}, "
        f"{report.no_marker} with no marker, {report.no_log} with no retrievable log."
    )
    if report.warning:
        lines.append("")
        lines.append(report.warning)
    lines.append("")
    lines.append(
        "The two oracles are counted separately on purpose, because the "
        "evidence behind them is not equally strong:"
    )
    lines.append("")
    lines.append(
        f"- **{report.rerun} rerun-confirmed** - failed on one attempt and "
        "passed on a later attempt of the same run, so the commit never "
        "changed and there is a passing twin of that exact job to diff against."
    )
    lines.append(
        f"- **{report.corroborated} corroborated** - a run nobody re-ran, "
        "whose failure signature was already proven flaky by a maintainer's "
        "own re-run elsewhere. There is no passing twin here, so this is the "
        "weaker of the two. Signatures that fail by design, such as the "
        "tests-included gate, are excluded from seeding it."
    )
    lines.append("")
    lines.append(
        "Issue matches below are candidates, "
        "not verdicts - in the study this tool grew out of, 6 of 16 name-based matches "
        "moved once the logs were opened (docs/verification.md). Anything marked "
        "needs-check requires a human before it is used."
    )
    for bucket in report.buckets:
        lines.append("")
        head = f"## {bucket.title} ({plural(bucket.flakes, 'flake')}"
        if bucket.signatures:
            head += f", {plural(bucket.signatures, 'signature')})"
        else:
            head += ")"
        lines.append(head)
        lines.append("")
        lines.append("| n | signature | window | issue candidate |")
        lines.append("|---|---|---|---|")
        for row in bucket.rows:
            shown = _shown(row.signature, 90)
            window = _window(row)
            issue = _issue_cell(row.issue)
            lines.append(f"| {row.count} | `{shown}` | {window} | {issue} |")
        model_rows = [row for row in bucket.rows if row.signature and row.model][:10]
        if model_rows:
            lines.append("")
            lines.append(
                "model-suggested causes (unverified - a person confirms before "
                "these are used anywhere):"
            )
            for row in model_rows:
                note = row.model
                assert note is not None
                cause = f"{note.cause} ({note.confidence})"
                lines.append(f"- `{_shown(row.signature, 70)}` -> {cause}")
        if bucket.families:
            lines.append("")
            lines.append(
                "possible families - similar signatures that MAY share one cause. "
                "Kept separate above on purpose: similar names can be different "
                "failures, so merging is a human call."
            )
            for family in bucket.families:
                shown = "; ".join(f"`{_shown(sig, 60)}`" for sig in family.signatures[:4])
                more = " ..." if len(family.signatures) > 4 else ""
                count = len(family.signatures)
                lines.append(f"- {family.total} flakes across {count}: {shown}{more}")
        top = next((row for row in bucket.rows if row.signature), None)
        if top is not None:
            lines.append("")
            lines.append("top signature occurrences:")
            for occurrence in top.occurrences[:4]:
                lines.append(f"- {occurrence.url}")
    text = "\n".join(lines) + "\n"
    if appendix and appendix.strip():
        text = text.rstrip("\n") + "\n\n" + appendix.strip("\n") + "\n"
    return text


def _row_json(row: Row) -> dict[str, Any]:
    issue = None
    if row.issue is not None:
        issue = {
            "number": row.issue.number,
            "title": row.issue.title,
            "basis": row.issue.basis,
            "needs_check": row.issue.needs_human,
        }
    model = None
    if row.model is not None:
        model = {"cause": row.model.cause, "confidence": row.model.confidence}
    return {
        "signature": row.signature,
        "count": row.count,
        "rerun": row.rerun,
        "corroborated": row.corroborated,
        "window": {"start": row.start, "end": row.end},
        "jobs": list(row.jobs),
        "issue": issue,
        "model": model,
        "occurrences": [
            {
                "run_id": item.run_id,
                "job_id": item.job_id,
                "job": item.job,
                "date": item.date,
                "oracle": item.oracle,
                "url": item.url,
            }
            for item in row.occurrences
        ],
    }


def render_json(report: Report, statistics: Mapping[str, Any] | None = None) -> str:
    body = {
        "version": 1,
        "repo": report.repo,
        "generated": report.today.isoformat(),
        "runs": {
            "completed": report.run_count,
            "from": report.run_from,
            "to": report.run_to,
            "rerun_by_hand": report.runs_rerun,
        },
        "flakes": {
            "total": report.flake_count,
            "with_signature": report.with_signature,
            "signatures": report.signature_count,
            "no_marker": report.no_marker,
            "no_log": report.no_log,
            "rerun": report.rerun,
            "corroborated": report.corroborated,
        },
        "warning": report.warning,
        "buckets": [
            {
                "bucket": bucket.key,
                "title": bucket.title,
                "flakes": bucket.flakes,
                "signatures": bucket.signatures,
                "rows": [_row_json(row) for row in bucket.rows],
                "families": [
                    {"flakes": family.total, "signatures": list(family.signatures)}
                    for family in bucket.families
                ],
            }
            for bucket in report.buckets
        ],
    }
    if statistics is not None:
        body["statistics"] = statistics
    return json.dumps(body, indent=2) + "\n"


def _weekly_label(sig: str | None) -> str:
    if sig is None:
        return "(no retrievable log)"
    if not sig:
        return "(no marker)"
    return _shown(sig, 100)


def render_weekly(report: Report) -> str:
    """Last 7 UTC days, inclusive of `today` and of the day seven days earlier.

    Rerun and corroborated follow the oracle field, so a no-log flake stays
    inside the rerun count it came from. The no-log count is reported as well,
    not instead: folding it into "confirmed flakes" is what hid the August
    fetch failure. The warning fires when no-log is a majority of this window,
    which is a different question from the majority of the whole corpus.
    """
    cutoff = (report.today - datetime.timedelta(days=7)).isoformat()
    groups: dict[str | None, list[Occurrence]] = {}
    kind: dict[str | None, str] = {}
    for bucket in report.buckets:
        for row in bucket.rows:
            chosen = [item for item in row.occurrences if item.date >= cutoff]
            if not chosen:
                continue
            groups.setdefault(row.signature, []).extend(chosen)
            kind.setdefault(row.signature, bucket.key)

    total = sum(len(items) for items in groups.values())
    rerun = sum(1 for items in groups.values() for item in items if item.oracle == RERUN)
    corroborated = sum(
        1 for items in groups.values() for item in items if item.oracle == CORROBORATED
    )
    no_log = sum(len(items) for sig, items in groups.items() if kind.get(sig) == "no-log")
    signatures = sum(1 for sig in groups if sig)
    lines = [f"# flake report, week ending {report.today.isoformat()}", ""]
    warning = _quality_warning(no_log, total)
    if warning:
        lines.append(warning)
        lines.append("")
    if total == 0:
        lines.append("No flakes in the window.")
        return "\n".join(lines) + "\n"
    # The no-log count is a property of those flakes, not a third oracle:
    # a no-log row is already inside the rerun (or corroborated) number.
    # "No retrievable log: N" stays its own sentence so the two oracles
    # still add up to the week's flakes.
    lines.append(
        f"{plural(total, 'flake')} this week: "
        f"{rerun} rerun-confirmed and {corroborated} corroborated, "
        f"across {plural(signatures, 'signature')}. "
        f"No retrievable log: {no_log}."
    )
    lines.append("")
    ordered = sorted(
        groups.items(), key=lambda item: (-len(item[1]), item[0] is None, item[0] or "")
    )
    for sig, items in ordered:
        lines.append(f"## {len(items)}x  `{_weekly_label(sig)}`")
        group_rerun = sum(1 for item in items if item.oracle == RERUN)
        group_corr = sum(1 for item in items if item.oracle == CORROBORATED)
        lines.append(f"{group_rerun} rerun-confirmed, {group_corr} corroborated")
        jobs = sorted({_job_name(item.job) for item in items if item.job})
        lines.append("jobs: " + ", ".join(jobs))
        for item in items[:3]:
            lines.append(f"- {item.url}")
        lines.append("")
    return "\n".join(lines) + "\n"


def write_output(name: str, text: str) -> Path:
    directory = Path(reports_dir())
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def full_report(
    with_issues: bool = True,
    log: Callable[..., None] = print,
    today: datetime.date | None = None,
    with_stats: bool = False,
) -> str | None:
    today = today or _today()
    state = load_state()
    if not state["runs"]:
        log("no state yet - run scan first")
        return None
    issues: list[dict[str, Any]] = []
    if with_issues:
        issues = list(matcher.fetch_issues(state["repo"]))
    model = build_report(state, issues, today)
    appendix = None
    statistics = None
    if with_stats:
        # Imported here so a report without --stats does not load the
        # statistics package, and so this module does not import it at
        # load time.
        from .stats.hooks import report_bundle

        appendix, statistics = report_bundle(state, today)
    markdown = write_output("known-flakes.md", render_markdown(model, appendix))
    data = write_output("known-flakes.json", render_json(model, statistics))
    log(f"wrote {markdown}")
    log(f"wrote {data}")
    return str(markdown)


def weekly(
    log: Callable[..., None] = print,
    today: datetime.date | None = None,
) -> str:
    today = today or _today()
    model = build_report(load_state(), [], today)
    path = write_output("weekly.md", render_weekly(model))
    log(f"wrote {path}")
    return str(path)
