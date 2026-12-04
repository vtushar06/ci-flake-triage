"""Match flake signatures against the repo's open flake-labelled issues.

Output is CANDIDATES with a stated basis, never verdicts. On the podman
data, 6 of 16 name-based matches moved once the actual logs were opened -
in both directions. A tool that publishes name matches as facts would have
shipped a report with wrong entries, so this one refuses to.
"""

import re
from typing import Any

from . import gh
from .profile import active


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{3,}", (text or "").lower())) - active().stopwords


def fetch_issues(repo: str | None, label: str | None = None) -> list[dict[str, Any]]:
    # the issues endpoint returns a bare list, so page manually.
    # the label is the profile's unless the caller names one.
    if label is None:
        label = active().issue_label
    out = []
    page = 1
    while True:
        data = gh.api(f"repos/{repo}/issues?state=open&labels={label}&per_page=100&page={page}")
        if not data:
            break
        for issue in data:
            if "pull_request" not in issue:
                out.append(
                    {
                        "number": issue["number"],
                        "title": issue["title"],
                        "body": issue.get("body") or "",
                    }
                )
        if len(data) < 100:
            break
        page += 1
    return out


def match(signatures: dict[str, int], issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """signatures: {sig: count}. Returns candidate rows sorted by score."""
    rows = []
    for sig, count in signatures.items():
        if not sig:
            continue
        sig_tokens = _tokens(sig)
        best, best_score, basis = None, 0.0, ""
        for issue in issues:
            title_tokens = _tokens(issue["title"])
            body_tokens = _tokens(issue["body"])
            # symmetric overlap - normalising by the issue title alone let a
            # one-word generic title score 1.0 and beat the real match
            title_overlap = len(sig_tokens & title_tokens) / max(len(sig_tokens | title_tokens), 1)
            # an error string appearing verbatim in the issue body outranks
            # any amount of name similarity
            err = sig.split(":", 1)[-1].strip()
            verbatim = bool(err) and len(err) > 20 and err.lower() in issue["body"].lower()
            score = (
                (2.0 if verbatim else 0.0)
                + title_overlap
                + 0.3 * (len(sig_tokens & body_tokens) / max(len(sig_tokens), 1))
            )
            if score > best_score:
                best, best_score = issue, score
                basis = "error string appears in issue body" if verbatim else "name similarity only"
        # 0.3 is set from the hand-verified triage: a confirmed-true name
        # match (quadlet image tag) scores 0.30 under this metric. Recall
        # matters more than precision here - every name-based row is flagged
        # needs-check and a human filters them.
        if best and best_score >= 0.3:
            rows.append(
                {
                    "sig": sig,
                    "count": count,
                    "issue": best["number"],
                    "title": best["title"][:70],
                    "basis": basis,
                    "needs_human": basis != "error string appears in issue body",
                }
            )
    return sorted(rows, key=lambda row: -row["count"])
