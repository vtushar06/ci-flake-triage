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

from . import gh
from .paths import corpus_path
from .store import RERUN, load_state, save_state, upgrade_to_rerun
from .types import Corpus, Flake, RunRecord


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

    A run is recorded only after its attempts have been read. If a request
    keeps failing, the runs already finished are saved and the error is
    raised, so the next pass continues from there instead of starting over.
    """
    state = load_state()
    if state["repo"] and state["repo"] != repo:
        raise SystemExit(
            f"state in {corpus_path()} is for {state['repo']}; delete it to scan {repo}"
        )
    # resolve the workflow before touching state, so a typo does not
    # rewrite the corpus's repo
    wid = gh.workflow_id(repo, wf_file)
    state["repo"], state["workflow"] = repo, wf_file
    index: dict[tuple[str, str], Flake] = {
        (str(flake["run_id"]), str(flake["job_id"])): flake for flake in state["flakes"]
    }
    processed = 0

    path = f"repos/{repo}/actions/workflows/{wid}/runs?status=completed"
    if created:
        path += f"&created={created}"
    try:
        for run in gh.paginate(path, "workflow_runs"):
            rid = str(run["id"])
            if limit and processed >= limit:
                break
            prev = state["runs"].get(rid)
            if prev and prev["attempts"] >= run["run_attempt"]:
                continue  # incremental: already done at this attempt count
            # a run seen earlier at a lower attempt count was re-run since -
            # skipping it here would lose its flakes for good
            entry: RunRecord = {"attempts": run["run_attempt"], "created": run["created_at"][:10]}
            fresh: list[Flake] = []
            upgrades: list[Flake] = []

            if run["run_attempt"] > 1:
                # jobs that failed on any earlier attempt... A None from the API
                # here means the attempt data is gone (404); an outage raises
                # inside gh.api instead, so this run is not recorded as done.
                failed: dict[str, str] = {}
                for attempt in range(1, run["run_attempt"]):
                    jobs = list(
                        gh.paginate(
                            f"repos/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs",
                            "jobs",
                        )
                    )
                    for job in jobs:
                        if job["conclusion"] == "failure":
                            failed[job["name"]] = str(job["id"])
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
                        existing = index.get((rid, job_id))
                        if existing is not None:
                            # corroborated earlier, re-run since: one record,
                            # the stronger oracle, the signature we already have
                            if existing.get("oracle", RERUN) != RERUN:
                                upgrades.append(existing)
                            continue
                        fresh.append(
                            {
                                "run_id": rid,
                                "job_id": job_id,
                                "job": name,
                                "date": run["created_at"][:10],
                                "oracle": RERUN,
                            }
                        )

            for flake in upgrades:
                upgrade_to_rerun(flake)
            state["flakes"].extend(fresh)
            for flake in fresh:
                index[(rid, str(flake["job_id"]))] = flake
            state["runs"][rid] = entry
            processed += 1
            if processed % 25 == 0:
                save_state(state)
                log(f"  {processed} new runs processed, {len(state['flakes'])} flakes total")
    finally:
        save_state(state)

    log(
        f"done: {len(state['runs'])} runs in state, "
        f"{sum(1 for run in state['runs'].values() if run['attempts'] > 1)} were re-run, "
        f"{len(state['flakes'])} confirmed flakes"
    )
    return state
