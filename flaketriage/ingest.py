"""Find confirmed flakes in a workflow's rerun history.

A confirmed flake: a job that failed on one attempt and passed on a later
attempt of the SAME run. The commit is identical across attempts, so the
failure cannot have been the code. Every manual re-run in the history is a
maintainer saying "I think that failure was not real" - that human judgement
is the ground truth here, and it needs no change to the CI under test.

State lives in data/corpus.json and is incremental: runs already processed
are never fetched again, so after the first full pass a daily run only
touches the new runs.
"""

from collections.abc import Callable
from typing import Any

from . import gh
from .paths import corpus_path
from .store import load_state, save_state
from .types import Corpus, RunRecord


def workflow_id(repo: str, wf_file: str) -> Any:
    for workflow in (gh.api(f"repos/{repo}/actions/workflows") or {}).get("workflows", []):
        if workflow["path"].endswith("/" + wf_file):
            return workflow["id"]
    raise SystemExit(f"workflow {wf_file} not found in {repo}")


def scan(
    repo: str,
    wf_file: str,
    limit: int | None = None,
    created: str | None = None,
    log: Callable[..., None] = print,
) -> Corpus:
    """Walk completed runs newest-first, diff attempts on re-run ones.

    The runs listing is capped at about 1000 results per query, so one pass
    cannot see a history longer than that. Pass created="YYYY-MM-DD..YYYY-MM-DD"
    to scan an older window; state is keyed by run id, so overlapping windows
    are harmless and a few backfill passes cover any history.
    """
    state = load_state()
    if state["repo"] and state["repo"] != repo:
        raise SystemExit(
            f"state in {corpus_path()} is for {state['repo']}; delete it to scan {repo}"
        )
    state["repo"], state["workflow"] = repo, wf_file
    wid = workflow_id(repo, wf_file)
    seen_flakes = {(flake["run_id"], flake["job_id"]) for flake in state["flakes"]}
    processed = 0

    path = f"repos/{repo}/actions/workflows/{wid}/runs?status=completed"
    if created:
        path += f"&created={created}"
    for run in gh.paginate(path, "workflow_runs"):
        rid = str(run["id"])
        if limit and processed >= limit:
            break
        prev = state["runs"].get(rid)
        if prev and prev["attempts"] >= run["run_attempt"]:
            continue  # incremental: already done at this attempt count
        # a run seen earlier at a lower attempt count was re-run since -
        # skipping it here would lose its flakes for good
        processed += 1
        entry: RunRecord = {"attempts": run["run_attempt"], "created": run["created_at"][:10]}

        if run["run_attempt"] > 1:
            # jobs that failed on any earlier attempt... A None from the API
            # here means the attempt data is gone (404); an outage raises
            # inside gh.api instead, so this run is not recorded as done.
            failed: dict[str, Any] = {}
            for attempt in range(1, run["run_attempt"]):
                jobs = list(
                    gh.paginate(
                        f"repos/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs",
                        "jobs",
                    )
                )
                for job in jobs:
                    if job["conclusion"] == "failure":
                        failed[job["name"]] = job["id"]
            # ...and passed on the final one. Aggregate jobs ("Total Success"
            # style) fail whenever any real job fails, so they double-count.
            if failed:
                final = {
                    job["name"]: job["conclusion"]
                    for job in gh.paginate(
                        f"repos/{repo}/actions/runs/{rid}/attempts/{run['run_attempt']}/jobs",
                        "jobs",
                    )
                }
                for name, job_id in failed.items():
                    if final.get(name) != "success" or name.lower().startswith("total "):
                        continue
                    if (rid, job_id) in seen_flakes:
                        continue
                    state["flakes"].append(
                        {
                            "run_id": rid,
                            "job_id": job_id,
                            "job": name,
                            "date": run["created_at"][:10],
                        }
                    )
        state["runs"][rid] = entry
        if processed % 25 == 0:
            save_state(state)
            log(f"  {processed} new runs processed, {len(state['flakes'])} flakes total")

    save_state(state)
    log(
        f"done: {len(state['runs'])} runs in state, "
        f"{sum(1 for run in state['runs'].values() if run['attempts'] > 1)} were re-run, "
        f"{len(state['flakes'])} confirmed flakes"
    )
    return state
