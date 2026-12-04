"""Failure lines and the normalisation that makes one flake one signature.

Markers only, never a generic ``Error:`` grep. Negative tests print expected
errors all the time, and a greedy pattern will hand you a confident, wrong
top result.

``find_failure`` is the one search both extract and corroborate use: the
first matching pattern wins, and framework markers are tried before the
infrastructure lines.
"""

import re

# ordered: first match wins
MARKERS = [
    r"not ok [0-9]+ .*",  # bats
    r"#\| FAIL: .*",  # bats helper detail
    r"\[FAIL\] .*",  # ginkgo
    r"make: \*\*\* \[[^\]]*\] Error [0-9]+",  # make targets
]

# When no framework marker matches, the failure is usually the machine, not
# a test. These lines are worth keeping as the raw text so classify can put
# the flake in the infra bucket instead of unknown.
INFRA_LINES = [
    r"retrieved architecture .* does not match.*",
    r"(?:Could not connect to .*mirror|Temporary failure resolving).*",
    r"(?:limactl|lima).*(?:timed out|failed to start).*",
]


def normalise(text: str) -> str:
    """Mask the parts of a failure line that vary per run.

    The mask set borrows from kubernetes/test-infra triage, which runs the
    same idea at much larger scale: mask what varies per run, keep what
    identifies the failure.
    """
    text = re.sub(r"\s+in \d+ms$", "", text)
    text = re.sub(r"^not ok \d+ ", "not ok ", text)
    text = re.sub(r"\|\d+\|", "|N|", text)
    text = re.sub(r"\[\d+\]", "[N]", text)
    text = re.sub(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        "<UUID>",
        text,
    )
    text = re.sub(r"\b0x[0-9a-f]+\b", "<PTR>", text)
    text = re.sub(r"\bgoroutine \d+\b", "goroutine <N>", text)
    text = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "<TIME>", text)
    text = re.sub(r"\b\d+(?:\.\d+)?(?:ms|us|ns)\b", "<DUR>", text)
    text = re.sub(r"\b[0-9a-f]{12,64}\b", "<HASH>", text)
    text = re.sub(r"make: \*\*\* \[[^\]]*\]", "make: *** [TARGET]", text)
    text = re.sub(r"\b\d+\.\d+\.\d+\.\d+\b", "<IP>", text)
    # only a port after an address - a bare :NNNN also matches file:line
    # references and would collapse different failures into one signature
    text = re.sub(r"(?<=<IP>):\d{2,5}\b", ":<PORT>", text)
    return text.strip()


def find_failure(text: str) -> str:
    """The first framework or infrastructure line in a log, or ``""``."""
    for pattern in MARKERS + INFRA_LINES:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return ""
