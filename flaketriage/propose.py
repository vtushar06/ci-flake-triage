"""Draft what the tool WOULD post, without posting anything.

There is deliberately no write path to GitHub anywhere in this package.
On this data, automated issue matching was wrong often enough (6 of 16
moved on log inspection) that publishing without a human gate would erode
the exact trust the tool exists to build. So this stage renders the
drafts into a file and stops. A person reads them, checks the flagged
ones, and posts what survives.

Designed failures (the tests-included gate fails on purpose) and flakes
with no log are not drafted. Several signatures that land on one issue
become one draft, and the rerun and corroborated counts stay separate
inside it.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from . import match as matcher
from .report import Report, Row, _today, build_report, write_output
from .store import load_state


@dataclass(frozen=True)
class DraftSig:
    signature: str
    rerun: int
    corroborated: int
    basis: str
    needs_human: bool
    links: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    issue: int
    needs_human: bool
    rerun: int
    corroborated: int
    start: str
    end: str
    signatures: tuple[DraftSig, ...]


_SKIPPED_BUCKETS = frozenset({"designed", "no-log"})


def build_drafts(report: Report, *, min_count: int = 3) -> tuple[Draft, ...]:
    """One draft per issue, from the report model. No fetching, no writing."""
    grouped: dict[int, list[Row]] = {}
    for bucket in report.buckets:
        if bucket.key in _SKIPPED_BUCKETS:
            continue
        for row in bucket.rows:
            if not row.signature or row.issue is None:
                continue
            grouped.setdefault(row.issue.number, []).append(row)

    drafts: list[Draft] = []
    for number, rows in grouped.items():
        rerun = sum(row.rerun for row in rows)
        corroborated = sum(row.corroborated for row in rows)
        if rerun + corroborated < min_count:
            continue
        ordered = sorted(
            rows, key=lambda row: (-(row.rerun + row.corroborated), row.signature or "")
        )
        signatures = tuple(
            DraftSig(
                signature=row.signature or "",
                rerun=row.rerun,
                corroborated=row.corroborated,
                basis=row.issue.basis if row.issue is not None else "",
                needs_human=bool(row.issue.needs_human) if row.issue is not None else False,
                links=tuple(item.url for item in row.occurrences[:3]),
            )
            for row in ordered
        )
        dates = [edge for row in rows for edge in (row.start, row.end)]
        drafts.append(
            Draft(
                issue=number,
                needs_human=any(item.needs_human for item in signatures),
                rerun=rerun,
                corroborated=corroborated,
                start=min(dates),
                end=max(dates),
                signatures=signatures,
            )
        )
    drafts.sort(key=lambda draft: (-(draft.rerun + draft.corroborated), draft.issue))
    return tuple(drafts)


def _fence_sig(sig: str) -> str:
    # the draft body is a fenced block; a signature that contains the fence
    # would close it early. Newlines would break the line the human copies.
    text = sig.replace("```", "'''").replace("\r", " ").replace("\n", " ")
    return text[:120]


def render_drafts(
    drafts: Sequence[Draft],
    today: datetime.date,
    *,
    min_count: int = 3,
) -> str:
    lines = [
        f"# proposed issue comments - {today.isoformat()}",
        "",
        "Drafts only. Nothing below has been posted and this tool has no code path",
        "that can post. Matches marked needs-check failed the verbatim-error test",
        "and must not be used without opening the logs first.",
        "Designed failures and flakes with no retrievable log are omitted.",
        "",
    ]
    if not drafts:
        lines.append(
            "No matched signature outside the designed and no-log buckets "
            f"reached {min_count} occurrences."
        )
        return "\n".join(lines) + "\n"
    for number, draft in enumerate(drafts, start=1):
        flag = "  [needs-check]" if draft.needs_human else ""
        lines.append(f"## draft {number}: issue #{draft.issue}{flag}")
        bases = {item.basis for item in draft.signatures}
        if len(bases) == 1:
            lines.append(f"match basis: {draft.signatures[0].basis}")
        lines.append("")
        lines.append("```")
        lines.append(
            "this is still firing - "
            f"{draft.rerun} rerun-confirmed and {draft.corroborated} corroborated "
            f"between {draft.start} and {draft.end}:"
        )
        lines.append("")
        for item in draft.signatures:
            if len(bases) != 1:
                lines.append(f"    match basis: {item.basis}")
            lines.append(f"    {item.rerun} rerun-confirmed, {item.corroborated} corroborated")
            lines.append(f"    {_fence_sig(item.signature)}")
            lines.append("")
            lines.extend(item.links)
            lines.append("")
        lines.append("```")
        lines.append("")
    return "\n".join(lines) + "\n"


def proposals(
    min_count: int = 3,
    log: Callable[..., None] = print,
    today: datetime.date | None = None,
) -> str:
    today = today or _today()
    state = load_state()
    issues: list[dict[str, Any]] = []
    if state["repo"]:
        issues = matcher.fetch_issues(state["repo"])
    drafts = build_drafts(build_report(state, issues, today), min_count=min_count)
    path = write_output("proposed-comments.md", render_drafts(drafts, today, min_count=min_count))
    log(f"wrote {path} ({len(drafts)} drafts)")
    return str(path)
