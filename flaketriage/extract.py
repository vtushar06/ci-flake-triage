"""Pull each flake's log and extract the failure using framework markers only.

Never a generic "Error:" grep. Negative tests print expected errors all the
time, and a greedy pattern will hand you a confident, wrong top result -
it produced a fake number-one flake out of a test literally named "bad
machine name" before this rule existed.

Signatures are normalised: timings, sequence numbers and hashes vary per
run and would split one flake into many.
"""

import re
from collections.abc import Callable

from . import gh
from .signatures import find_failure, normalise
from .store import load_state, save_state
from .types import Corpus

# Azure's log storage answers a missing blob with a small XML page, and gh
# follows the redirect, so the "log" comes back as HTTP 200. Length is the
# wrong test for that: a short framework line is still a log, and a long
# error page is not.
_STORAGE_CODES = ("BlobNotFound", "ResourceNotFound", "ContainerNotFound")
_STORAGE_LINE = re.compile(r"^(?:BlobNotFound|The specified blob does not exist)")


def log_unavailable(text: str | None) -> bool:
    """True for an empty body or a storage-error page, false for a real log."""
    if text is None or not text.strip():
        return True
    head = text.lstrip()[:2000]
    if head.startswith("<?xml"):
        for code in _STORAGE_CODES:
            if f"<Code>{code}</Code>" in head:
                return True
    first = head.splitlines()[0]
    return _STORAGE_LINE.match(first) is not None


def _context(text: str, raw: str, before: int = 8, after: int = 12, width: int = 2000) -> str:
    """A small block around the failure line - what a model would see.

    Never the whole log: the model layer only ever gets a pre-extracted
    block, which keeps a 3B local model workable and the cost bounded.
    """
    index = text.find(raw)
    if index < 0:
        return ""
    lines = text[:index].splitlines()[-before:] + text[index:].splitlines()[: after + 1]
    block = "\n".join(line.split("Z ", 1)[-1] for line in lines)
    return block[:width]


def retry_no_log(log: Callable[..., None] = print) -> int:
    """Drop the no-log marker so the next extract fetches those logs again.

    The marker is terminal by design, which is right when the log is really
    gone and wrong when the fetch failed for any other reason. Run this once
    after fixing the reason.
    """
    state = load_state()
    count = 0
    for flake in state["flakes"]:
        if flake.get("no_log"):
            flake.pop("no_log", None)
            flake.pop("sig", None)
            count += 1
    save_state(state)
    log(f"done: {count} flakes queued for another attempt")
    return count


def extract_all(log: Callable[..., None] = print) -> Corpus:
    state = load_state()
    repo = state["repo"]
    done = no_log = 0
    try:
        for flake in state["flakes"]:
            if "sig" in flake:
                continue
            text = gh.api_text(f"repos/{repo}/actions/jobs/{flake['job_id']}/logs")
            if text is None or log_unavailable(text):
                # gone, empty, or a storage-error page. Count it, never
                # guess a signature for it. A short real log falls through.
                flake["sig"] = None
                flake["no_log"] = True
                no_log += 1
            else:
                raw = find_failure(text)
                flake["raw"] = raw[:300]
                flake["sig"] = normalise(raw) if raw else ""
                if raw:
                    flake["context"] = _context(text, raw)
                done += 1
            if (done + no_log) % 25 == 0:
                save_state(state)
                log(f"  {done} logs extracted")
    finally:
        # a 403 or an exhausted retry must not drop the logs already read
        save_state(state)
    log(f"done: {done} extracted, {no_log} had no retrievable log")
    return state
