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
from collections.abc import Callable, Sequence
from typing import Any

from . import gh
from .paths import journals_dir
from .providers.gitlab.provider import GitLabProvider
from .providers.select import provider_for
from .store import load_state
from .types import Flake


def _artifact_names(job_name: str) -> list[str]:
    # "sys local rootless debian-sid / lima" -> the artifact holding its journal.
    # Upstream renamed these in early August 2026, so both shapes exist in the
    # history: "journal-<job>.log" before, "<job>.logs" after.
    base = job_name.split(" / ")[0].replace(" ", "-")
    return [f"journal-{base}.log", f"{base}.logs"]


def pick_zip_member(members: Sequence[str], wanted: Sequence[str]) -> str | None:
    """The archive entry whose basename is a wanted journal name.

    Directory entries are ignored. Nothing is returned when the name is
    absent: the first entry is often a sibling file, and the wrong journal
    is worse than no journal.
    """
    by_base: dict[str, str] = {}
    for member in members:
        if not member or member.endswith("/"):
            continue
        by_base.setdefault(member.rsplit("/", 1)[-1], member)
    for name in wanted:
        found = by_base.get(name)
        if found is not None:
            return found
    return None


def fetch(job_id: str, log: Callable[..., None] = print) -> str | None:
    """Download the journal for one corpus flake. Returns the local path."""
    state = load_state()
    repo = state["repo"]
    flake = next((item for item in state["flakes"] if str(item["job_id"]) == str(job_id)), None)
    if not flake:
        log(f"job {job_id} is not in the corpus")
        return None

    wanted = _artifact_names(flake["job"])
    provider = provider_for(state)
    if isinstance(provider, GitLabProvider):
        return _fetch_gitlab(provider, repo or "", flake, wanted, log)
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
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        log(f"artifact {hit['name']} is not a zip")
        return None
    with archive:
        member = pick_zip_member(archive.namelist(), [str(hit["name"]), *wanted])
        if member is None:
            found = [name for name in archive.namelist() if name and not name.endswith("/")]
            log(
                f"archive {hit['name']} has no member named {' or '.join(wanted)}; "
                f"found {found[:8]}"
            )
            return None
        payload = archive.read(member)
    directory = journals_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{job_id}.log"
    out.write_bytes(payload)
    log(f"wrote {out} ({out.stat().st_size} bytes)")
    return str(out)


def _fetch_gitlab(
    provider: GitLabProvider,
    repo: str,
    flake: Flake,
    wanted: Sequence[str],
    log: Callable[..., None],
) -> str | None:
    """The failing job's artifact archive.

    GitLab keeps that archive on the job that produced it. The corpus job
    id is the failed attempt, so the passing retry's archive is a different
    job and is not the one read here.
    """
    blob = provider.artifact_zip(repo, str(flake["job_id"]))
    if blob is None:
        log(f"no artifact archive on job {flake['job_id']}")
        return None
    if not blob:
        log("download failed")
        return None
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        log(f"artifact archive for job {flake['job_id']} is not a zip")
        return None
    with archive:
        member = pick_zip_member(archive.namelist(), wanted)
        if member is None:
            found = [name for name in archive.namelist() if name and not name.endswith("/")]
            log(f"archive has no member named {' or '.join(wanted)}; found {found[:8]}")
            return None
        payload = archive.read(member)
    directory = journals_dir()
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{flake['job_id']}.log"
    out.write_bytes(payload)
    log(f"wrote {out} ({out.stat().st_size} bytes)")
    return str(out)
