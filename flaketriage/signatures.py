"""Failure lines and the normalisation that makes one flake one signature.

Markers only, never a generic ``Error:`` grep. Negative tests print expected
errors all the time, and a greedy pattern will hand you a confident, wrong
top result.

``find_failure`` is the one search both extract and corroborate use. The
patterns come from the active profile: framework markers are tried first,
in the order the profile lists them, and an infrastructure line is used
only when none of those match.

Profile masks run first. The shared masks below then run for every profile.
They borrow from kubernetes/test-infra triage: mask what varies per run,
keep what identifies the failure. The make-target collapse sits after
hashes and before addresses, and the port mask only fires on a token the
address mask has already written, so a ``file:line`` reference stays put.
"""

import re
from collections.abc import Callable

from .profile import active

# Order is the tail of the normalise() this tool shipped with. Podman's own
# masks (the bats "in <N>ms" strip, the numbering) live in its profile and
# run first, which is what keeps "in 15635ms" from becoming "<DUR>".
_SHARED: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in (
        (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<UUID>"),
        (r"\b0x[0-9a-f]+\b", "<PTR>"),
        (r"\bgoroutine \d+\b", "goroutine <N>"),
        (r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "<TIME>"),
        (r"\b\d+(?:\.\d+)?(?:ms|us|ns)\b", "<DUR>"),
        (r"\b[0-9a-f]{12,64}\b", "<HASH>"),
        (r"make: \*\*\* \[[^\]]*\]", "make: *** [TARGET]"),
        (r"\b\d+\.\d+\.\d+\.\d+\b", "<IP>"),
        (r"(?<=<IP>):\d{2,5}\b", ":<PORT>"),
    )
)


def _literal(replacement: str) -> Callable[[re.Match[str]], str]:
    """A replacement that does not treat backslashes as backreferences."""

    def replacer(_match: re.Match[str]) -> str:
        return replacement

    return replacer


def normalise(text: str) -> str:
    """Apply the profile's masks, then the shared ones, each in order."""
    for mask in active().masks:
        text = mask.pattern.sub(_literal(mask.replace), text)
    for pattern, replacement in _SHARED:
        text = pattern.sub(_literal(replacement), text)
    return text.strip()


# GitLab Runner frames a trace with ANSI clears, CR-rewritten section
# markers, and an optional RFC3339 stamp plus a two-digit stream id.
# Those bytes sit on the failure line and would stop a framework marker
# from matching. GitHub's log prefix is a different shape and is left
# for the diff to strip, so a GitHub signature does not move.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RUNNER_STAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z [0-9A-Fa-f]{2}[EO][+ ]"
)
_SECTION = re.compile(r"^section_(?:start|end):\d+:\S+\s*")


def prepare_log(text: str, provider: str = "github") -> str:
    """The log ``find_failure`` should see.

    GitHub logs are returned unchanged. GitLab traces lose the runner's
    framing first, so a pytest or go line wrapped in a section marker is
    still the line the marker was written to find.
    """
    if provider != "gitlab" or text == "":
        return text
    cleaned = _ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for line in cleaned.split("\n"):
        line = _RUNNER_STAMP.sub("", line)
        line = _SECTION.sub("", line)
        if line.strip() == "":
            continue
        kept.append(line)
    return "\n".join(kept)


def find_failure(text: str) -> str:
    """The first framework or infrastructure line in a log, or ``""``."""
    prof = active()
    for pattern in (*prof.markers, *prof.infra_lines):
        found = pattern.search(text)
        if found and found.group(0):
            return found.group(0)
    return ""
