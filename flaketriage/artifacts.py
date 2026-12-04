"""Fetch the systemd journal artifact for a flake's job.

The reason this module exists at all: the job log can point the wrong way.
The most frequent signature in the corpus got a wrong first diagnosis from
its job log; the journal artifact showed the event the test waits for
firing 19-60 ms before the test starts listening. Any diagnosis that
matters gets checked against the journal, so fetching one should be one
command, not five API calls done by hand.
"""

import io
import zipfile
from collections.abc import Callable
from typing import Any

from . import gh
from .paths import journals_dir
from .store import load_state


def _artifact_names(job_name: str) -> list[str]:
    # "sys local rootless debian-sid / lima" -> the artifact holding its journal.
    # Upstream renamed these in early August 2026, so both shapes exist in the
    # history: "journal-<job>.log" before, "<job>.logs" after.
    base = job_name.split(" / ")[0].replace(" ", "-")
    return [f"journal-{base}.log", f"{base}.logs"]


def fetch(job_id: str, log: Callable[..., None] = print) -> str | None:
    """Download the journal for one corpus flake. Returns the local path."""
    state = load_state()
    repo = state["repo"]
    flake = next((item for item in state["flakes"] if str(item["job_id"]) == str(job_id)), None)
    if not flake:
        log(f"job {job_id} is not in the corpus")
        return None

    wanted = _artifact_names(flake["job"])
    arts = gh.api(f"repos/{repo}/actions/runs/{flake['run_id']}/artifacts?per_page=100")
    hits = sorted(
        (item for item in (arts or {}).get("artifacts", []) if item["name"] in wanted),
        key=lambda item: item["created_at"],
    )
    if not hits:
        names = [item["name"] for item in (arts or {}).get("artifacts", [])]
        log(f"no artifact named {' or '.join(wanted)}; artifacts on that run: {names[:8]}")
        return None
    # A re-run leaves two artifacts with the same name on the run - the
    # failing attempt's and the passing re-run's. The flake lives on the
    # early attempt, so take the earliest. Picking the wrong one silently
    # hands you a healthy journal, which is worse than no journal.
    hit: dict[str, Any] = hits[0]
    if len(hits) > 1:
        log(f"{len(hits)} artifacts named {hit['name']}; taking the earliest ({hit['created_at']})")
    if hit.get("expired"):
        log(f"artifact {hit['name']} has expired")
        return None

    blob = gh.api_bytes(f"repos/{repo}/actions/artifacts/{hit['id']}/zip")
    if not blob:
        log("download failed")
        return None
    directory = journals_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{job_id}.log"
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        member = archive.namelist()[0]
        with archive.open(member) as src, out.open("wb") as dst:
            dst.write(src.read())
    log(f"wrote {out} ({out.stat().st_size} bytes)")
    return str(out)
