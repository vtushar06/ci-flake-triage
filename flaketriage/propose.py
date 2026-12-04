"""Draft what the tool WOULD post, without posting anything.

There is deliberately no write path to GitHub anywhere in this package.
On this data, automated issue matching was wrong often enough (6 of 16
moved on log inspection) that publishing without a human gate would erode
the exact trust the tool exists to build. So this stage renders the
drafts into a file and stops. A person reads them, checks the flagged
ones, and posts what survives.
"""

import datetime
from collections.abc import Callable

from . import match as matcher
from .classify import classify_all
from .paths import reports_dir
from .report import _groups, _link
from .store import load_state


def proposals(min_count: int = 3, log: Callable[..., None] = print) -> str:
    state = classify_all(load_state())
    repo = state["repo"]
    groups = _groups(state)
    issues = matcher.fetch_issues(repo)
    sig_counts = {sig: len(flakes) for sig, flakes in groups.items() if sig}
    rows = matcher.match(sig_counts, issues)

    lines = [
        f"# proposed issue comments - {datetime.date.today()}",
        "",
        "Drafts only. Nothing below has been posted and this tool has no code path",
        "that can post. Matches marked needs-check failed the verbatim-error test",
        "and must not be used without opening the logs first.",
        "",
    ]
    count = 0
    for row in rows:
        if row["count"] < min_count:
            continue
        count += 1
        flakes = groups[row["sig"]]
        dates = sorted(flake["date"] for flake in flakes)
        flag = "  [needs-check]" if row["needs_human"] else ""
        lines.append(f"## draft {count}: issue #{row['issue']}{flag}")
        lines.append(f"match basis: {row['basis']}")
        lines.append("")
        lines.append("```")
        lines.append(
            f"this is still firing - {row['count']} times between {dates[0]} and {dates[-1]}:"
        )
        lines.append("")
        lines.append(f"    {row['sig'][:120]}")
        lines.append("")
        for flake in flakes[:3]:
            lines.append(_link(repo, flake))
        lines.append("```")
        lines.append("")
    if count == 0:
        lines.append(f"No matched signature reached {min_count} occurrences.")
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / "proposed-comments.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"wrote {out} ({count} drafts)")
    return str(out)
