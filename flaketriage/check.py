"""answer the one question REVIEWING.md actually asks a reviewer.

    "check to see if those tests failed due to known flakes"

Paste the failing test name, get back whether this project has seen it flake,
how often, when it last happened, and on which jobs.
"""

import json
import re
from collections.abc import Callable
from typing import Any

from .profile import active
from .store import load_state


def _norm(text: str) -> str:
    """Lowercase, drop the profile's query noise, keep letters and digits.

    Podman's strips remove the bats numbering, so a pasted
    ``not ok 212 |220| podman healthcheck in 15635ms`` matches the stored
    ``not ok |N| podman healthcheck``.
    """
    text = text.lower()
    for pattern in active().query_strips:
        text = pattern.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _score(needle: str, hay: str) -> float:
    """cheap containment score - no dependencies, and precision matters more
    than recall here because a wrong 'known flake' answer is worse than none.

    Containment is by whole words: ``podman healthcheck`` is inside
    ``not ok n podman healthcheck``, but ``a`` or ``heal`` are not inside
    ``healthcheck`` just because the letters appear in it.
    """
    if not needle:
        return 0.0
    if needle == hay:
        return 1.0
    if f" {needle} " in f" {hay} ":
        return 0.9
    needle_words, hay_words = set(needle.split()), set(hay.split())
    if not needle_words:
        return 0.0
    return len(needle_words & hay_words) / len(needle_words) * 0.8


def lookup(query: str, limit: int = 5) -> dict[str, Any] | None:
    """The known flakes that match ``query``, best first.

    ``None`` means there is no corpus yet. Otherwise a dict with the query,
    the number of runs in the corpus, and up to ``limit`` matches. A match
    carries its signature, how often it was seen, the first and last date
    (``None`` when no record has one), every job it was seen on, and whether
    the name only partly matched.
    """
    state = load_state()
    flakes = state.get("flakes") or []
    if not flakes:
        return None

    needle = _norm(query)
    seen: dict[str, dict[str, Any]] = {}
    for flake in flakes:
        sig = flake.get("sig") or ""
        if not sig or sig == "(no log / no marker)":
            continue
        score = _score(needle, _norm(sig))
        if score < 0.55:
            continue
        entry = seen.setdefault(sig, {"n": 0, "score": score, "dates": [], "jobs": set()})
        entry["n"] += 1
        entry["score"] = max(entry["score"], score)
        if flake.get("date"):
            entry["dates"].append(flake["date"])
        if flake.get("job"):
            entry["jobs"].add(flake["job"])

    ranked = sorted(seen.items(), key=lambda kv: (-kv[1]["score"], -kv[1]["n"]))[:limit]
    matches = []
    for sig, entry in ranked:
        dates = sorted(entry["dates"])
        matches.append(
            {
                "signature": sig,
                "count": entry["n"],
                "first_seen": dates[0] if dates else None,
                "last_seen": dates[-1] if dates else None,
                "jobs": sorted(entry["jobs"]),
                "partial": entry["score"] < 0.9,
            }
        )
    return {"query": query, "runs": len(state.get("runs") or {}), "matches": matches}


def check(
    query: str,
    limit: int = 5,
    log: Callable[..., None] = print,
    as_json: bool = False,
) -> int:
    found = lookup(query, limit)
    if found is None:
        log("no corpus yet - run scan first")
        return 1

    if as_json:
        log(json.dumps(found, indent=2))
        return 0

    if not found["matches"]:
        log(f'no flake on record matching "{query}"')
        log("")
        log("that is not the same as 'not a flake'. it means this project has not")
        log("re-run and passed this test since the corpus began. treat the failure")
        log("as real until something says otherwise.")
        return 0

    total = found["runs"]
    for match in found["matches"]:
        log("")
        log(f"  {match['signature']}")
        # a record can lack a date (a hand-edited or older corpus); the count is
        # still worth printing, the range just has nothing to say
        span = f", {match['first_seen']} to {match['last_seen']}" if match["first_seen"] else ""
        log(f"  seen {match['count']}x across {total} runs{span}")
        log(f"  jobs: {', '.join(match['jobs'][:4])}")
        if match["partial"]:
            log("  (partial name match - confirm this is the same test)")
    log("")
    log("known flake means it failed and later passed on the same commit.")
    log("it does not mean this particular failure is safe to ignore.")
    return 0
