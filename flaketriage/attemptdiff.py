"""Diff the failing attempt's log against the passing attempt's log.

Every confirmed flake gives us both, for the same job on the same commit -
a control group nothing else in the survey had. Races, infra blips and
network timeouts separate here deterministically, before any model runs:
a line class present only in the failing run is signal; everything the two
runs share is noise.
"""

import re
from collections.abc import Callable

from . import gh
from .signatures import normalise
from .store import load_state
from .types import Corpus, Flake


def _lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        line = line.split("Z ", 1)[-1]  # strip the actions timestamp
        line = normalise(line)
        if line:
            out.append(line)
    return out


def _find(state: Corpus, job_id: object) -> Flake | None:
    for flake in state["flakes"]:
        if str(flake["job_id"]) == str(job_id):
            return flake
    return None


def logs_for(state: Corpus, flake: Flake) -> tuple[str | None, str | None]:
    """Return (failing log, passing log) for one corpus flake.

    None means that log is gone (404/410). Any other GitHub failure raises,
    so a 403 or a 502 is not treated as "there was no passing attempt".
    """
    repo = state["repo"]
    if not repo:
        return None, None
    fail = gh.api_text(f"repos/{repo}/actions/jobs/{flake['job_id']}/logs")
    run = gh.api(f"repos/{repo}/actions/runs/{flake['run_id']}")
    if not run:
        return fail, None
    final = run["run_attempt"]
    jobs = list(
        gh.paginate(
            f"repos/{repo}/actions/runs/{flake['run_id']}/attempts/{final}/jobs",
            "jobs",
        )
    )
    twin = next((job for job in jobs if job["name"] == flake["job"]), None)
    ok = gh.api_text(f"repos/{repo}/actions/jobs/{twin['id']}/logs") if twin else None
    return fail, ok


def attempt_evidence(state: Corpus, flake: Flake) -> str | None:
    """The diff as one block, or None when the pair is gone or empty.

    An empty diff is not evidence. It means the failure window contained
    nothing the passing run lacked, and sending it would invite a guess.
    """
    fail, ok = logs_for(state, flake)
    if not fail or not ok:
        return None
    lines = diff(fail, ok)
    if not lines:
        return None
    return "\n".join(lines)


def fetch_pair(job_id: str) -> tuple[str | None, str | None, Flake | None]:
    """Return (fail_text, pass_text, flake) for a corpus flake."""
    state = load_state()
    flake = _find(state, job_id)
    if not flake:
        return None, None, None
    fail, ok = logs_for(state, flake)
    return fail, ok, flake


MARKER = re.compile(r"not ok [0-9]+ |#\| FAIL: |\[FAIL\] |make: \*\*\* ")

NOISE = re.compile(
    r"runner name|machine name|git config|##\[|hostagent|ssh local port|"
    r"downloaded the image|decompressing|qemu|ovmf|guest agent|"
    r"removing|sigkill|deleted|github_log_summary|leaving directory",
    re.IGNORECASE,
)


def diff(
    fail_text: str | None,
    pass_text: str | None,
    max_lines: int = 40,
    window: int = 400,
) -> list[str]:
    """Lines unique to the failing run, anchored around the failure.

    Diffing whole logs drowns the signal in per-machine setup noise
    (runner names, VM boot, git plumbing) - measured on a real flake, the
    first 60 unique lines were all setup. So: the passing log contributes
    its full line set for membership, but candidate lines come only from a
    window around the failure marker in the failing log, with known
    infrastructure chatter dropped.
    """
    failing, passing_lines = _lines(fail_text or ""), _lines(pass_text or "")
    passing = set(passing_lines)
    index = next((i for i, line in enumerate(failing) if MARKER.search(line)), None)
    if index is not None:
        failing = failing[max(0, index - window) : index + 10]
    seen: set[str] = set()
    only_fail: list[str] = []
    for line in failing:
        if line in passing or line in seen or NOISE.search(line):
            continue
        seen.add(line)
        only_fail.append(line)
    only_fail = [line for line in only_fail if not re.fullmatch(r"[<>A-Z0-9_ :.\-]+", line)]
    return only_fail[-max_lines:]


def render(job_id: str, log: Callable[..., None] = print) -> list[str] | None:
    fail, ok, flake = fetch_pair(job_id)
    if not flake:
        log(f"job {job_id} is not in the corpus")
        return None
    if not fail:
        log("failing log is no longer available")
        return None
    if not ok:
        log("passing attempt log is no longer available - showing nothing rather than guessing")
        return None
    lines = diff(fail, ok)
    log(f"{len(lines)} lines appear only in the failing attempt of {flake['job']}:")
    for line in lines:
        log(f"  {line[:160]}")
    return lines
