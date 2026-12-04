"""Write the two reports maintainers actually asked for.

The shape comes from a maintainer's own words about what a flake report
should be: the example log failures, the instances, how common it is.
No prose beyond that.

known-flakes.md - every signature, bucketed, with occurrence links and
                  issue-match candidates
weekly.md      - the last 7 days only, small enough to read in a minute
"""

import collections
import datetime
import difflib
from collections.abc import Callable

from . import corroborate
from . import match as matcher
from .classify import classify_all
from .paths import reports_dir
from .store import load_state
from .types import Corpus, Flake


def _groups(state: Corpus) -> dict[str | None, list[Flake]]:
    grouped: dict[str | None, list[Flake]] = collections.defaultdict(list)
    for flake in state["flakes"]:
        grouped[flake.get("sig")].append(flake)
    return grouped


def _link(repo: str | None, flake: Flake) -> str:
    return f"https://github.com/{repo}/actions/runs/{flake['run_id']}/job/{flake['job_id']}"


def _today() -> datetime.date:
    return datetime.datetime.now(datetime.UTC).date()


def _families(sigs: list[str], ratio: float = 0.90) -> list[list[str]]:
    """Group similar signatures WITHOUT merging them - the k8s triage merge
    idea, kept behind a human gate. Measured on this corpus, a blind merge
    at 0.90 joins genuinely different tests (mount + stop, --since +
    --until), so families are suggestions, never collapsed counts."""
    out: list[list[str]] = []
    used: set[str] = set()
    for index, left in enumerate(sigs):
        if left in used:
            continue
        family = [left]
        for right in sigs[index + 1 :]:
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


def _shown(sig: str | None, width: int) -> str:
    # truncate FIRST, then neutralise markdown - log content is untrusted
    shown = (sig or "(none)")[:width]
    return shown.replace("`", "'").replace("|", "\\|")


def full_report(
    with_issues: bool = True,
    log: Callable[..., None] = print,
) -> str | None:
    state = classify_all(load_state())
    repo = state["repo"]
    groups = _groups(state)
    runs = state["runs"]
    if not runs:
        log("no state yet - run scan first")
        return None
    rerun = sum(1 for run in runs.values() if run["attempts"] > 1)
    days = sorted(run["created"] for run in runs.values())

    issues = matcher.fetch_issues(repo) if with_issues else []
    sig_counts = {sig: len(flakes) for sig, flakes in groups.items() if sig}
    candidates = {row["sig"]: row for row in matcher.match(sig_counts, issues)} if issues else {}

    lines: list[str] = []
    lines.append(f"# known flakes - {repo}")
    lines.append("")
    sigged = sum(len(flakes) for sig, flakes in groups.items() if sig)
    by_oracle = corroborate.summary(state)
    n_rerun = by_oracle.get(corroborate.RERUN, 0)
    n_corr = by_oracle.get(corroborate.CORROBORATED, 0)
    lines.append(
        f"Generated {_today()}. "
        f"{len(runs)} completed runs ({days[0]} to {days[-1]}), {rerun} re-run by hand, "
        f"{len(state['flakes'])} flakes - {sigged} of them in "
        f"{len([sig for sig in groups if sig])} signatures, the rest with no marker or no log."
    )
    lines.append("")
    lines.append(
        "The two oracles are counted separately on purpose, because the evidence behind "
        "them is not equally strong:"
    )
    lines.append("")
    lines.append(
        f"- **{n_rerun} rerun-confirmed** - failed on one attempt and passed on a later "
        "attempt of the same run, so the commit never changed and there is a passing "
        "twin of that exact job to diff against."
    )
    lines.append(
        f"- **{n_corr} corroborated** - a run nobody re-ran, whose failure signature was "
        "already proven flaky by a maintainer's own re-run elsewhere. There is no passing "
        "twin here, so this is the weaker of the two. Signatures that fail by design, such "
        "as the tests-included gate, are excluded from seeding it."
    )
    lines.append("")
    lines.append(
        "Issue matches below are candidates, "
        "not verdicts - in the study this tool grew out of, 6 of 16 name-based matches "
        "moved once the logs were opened (docs/verification.md). Anything marked "
        "needs-check requires a human before it is used."
    )
    buckets: dict[str, list[tuple[str | None, list[Flake]]]] = collections.defaultdict(list)
    for sig, flakes in groups.items():
        buckets[flakes[0].get("bucket", "unknown")].append((sig, flakes))

    for bucket, title in [
        ("test", "test failures"),
        ("designed", "designed failures - not real flakes"),
        ("infra", "infrastructure"),
        ("unknown", "unmatched - open these by hand"),
        ("no-log", "no retrievable log"),
    ]:
        rows = sorted(buckets.get(bucket, []), key=lambda item: -len(item[1]))
        if not rows:
            continue
        real_sigs = len([sig for sig, _flakes in rows if sig])
        lines.append("")
        head = f"## {title} ({sum(len(flakes) for _, flakes in rows)} flakes"
        head += f", {real_sigs} signatures)" if real_sigs else ")"
        lines.append(head)
        lines.append("")
        lines.append("| n | signature | window | issue candidate |")
        lines.append("|---|---|---|---|")
        for sig, flakes in rows:
            dates = sorted(flake["date"] for flake in flakes)
            window = f"{dates[0]} to {dates[-1]}" if dates[0] != dates[-1] else dates[0]
            candidate = candidates.get(sig)
            cell = ""
            if candidate:
                flag = " needs-check" if candidate["needs_human"] else ""
                cell = f"#{candidate['issue']}{flag}"
            lines.append(f"| {len(flakes)} | `{_shown(sig, 90)}` | {window} | {cell} |")
        model_rows = [
            (sig, flakes)
            for sig, flakes in rows
            if sig and any(flake.get("model") for flake in flakes)
        ]
        if model_rows:
            lines.append("")
            lines.append(
                "model-suggested causes (unverified - a person confirms before "
                "these are used anywhere):"
            )
            for sig, flakes in model_rows[:10]:
                verdict = next(flake["model"] for flake in flakes if flake.get("model"))
                lines.append(
                    f"- `{_shown(sig, 70)}` -> {verdict['cause']} ({verdict['confidence']})"
                )
        families = _families([sig for sig, _flakes in rows if sig])
        if families:
            lines.append("")
            lines.append(
                "possible families - similar signatures that MAY share one cause. "
                "Kept separate above on purpose: similar names can be different "
                "failures, so merging is a human call."
            )
            for family in families:
                total = sum(len(groups[item]) for item in family)
                shown = "; ".join(f"`{_shown(item, 60)}`" for item in family[:4])
                if len(family) > 4:
                    shown += " ..."
                lines.append(f"- {total} flakes across {len(family)}: {shown}")
        # occurrence links for the top signature of each bucket
        if rows and rows[0][0]:
            lines.append("")
            lines.append("top signature occurrences:")
            for flake in rows[0][1][:4]:
                lines.append(f"- {_link(repo, flake)}")

    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / "known-flakes.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"wrote {out}")
    return str(out)


def weekly(log: Callable[..., None] = print) -> str:
    state = classify_all(load_state())
    repo = state["repo"]
    cutoff = (_today() - datetime.timedelta(days=7)).isoformat()
    recent = [flake for flake in state["flakes"] if flake["date"] >= cutoff]
    groups: dict[str | None, list[Flake]] = collections.defaultdict(list)
    for flake in recent:
        groups[flake.get("sig")].append(flake)

    lines = [f"# flake report, week ending {_today()}", ""]
    if not recent:
        lines.append("No confirmed flakes in the window.")
    else:
        lines.append(f"{len(recent)} confirmed flakes in {len(groups)} signatures this week.")
        lines.append("")
        for sig, flakes in sorted(groups.items(), key=lambda item: -len(item[1])):
            shown = _shown(sig, 100) if sig else "(no log / no marker)"
            lines.append(f"## {len(flakes)}x  `{shown}`")
            lines.append(
                f"jobs: {', '.join(sorted({flake['job'].split(' / ')[0] for flake in flakes}))}"
            )
            for flake in flakes[:3]:
                lines.append(f"- {_link(repo, flake)}")
            lines.append("")
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / "weekly.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"wrote {out}")
    return str(out)
