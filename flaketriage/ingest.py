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

from .paths import corpus_path
from .providers.select import provider_for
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
    provider = provider_for(state)
    # GitHub: a corpus for another owner/name is refused before any request.
    # GitLab may be addressed by a numeric id, so the canonical path is
    # known only after the project lookup below.
    if provider.name != "gitlab" and state["repo"] and state["repo"] != repo:
        raise SystemExit(
            f"state in {corpus_path()} is for {state['repo']}; delete it to scan {repo}"
        )
    # resolve the workflow before touching state, so a typo does not
    # rewrite the corpus's repo
    workflow = provider.resolve_workflow(repo, wf_file)
    if state["repo"] and state["repo"] != workflow.repo:
        raise SystemExit(
            f"state in {corpus_path()} is for {state['repo']}; delete it to scan {workflow.repo}"
        )
    state["repo"] = workflow.repo
    state["workflow"] = wf_file
    state["provider"] = provider.name
    if provider.name == "gitlab":
        state["endpoint"] = provider.endpoint
        if provider.source:
            state["source"] = provider.source
        if provider.ref:
            state["ref"] = provider.ref
    index: dict[tuple[str, str], Flake] = {
        (str(flake["run_id"]), str(flake["job_id"])): flake for flake in state["flakes"]
    }
    processed = 0

    try:
        for run in provider.completed_runs(workflow, created=created):
            rid = run.id
            if limit and processed >= limit:
                break
            prev = state["runs"].get(rid)
            if provider.already_scanned(prev, run):
                continue  # incremental: already done at this attempt count
            # A run seen earlier at a lower attempt count was re-run since.
            # Skipping it here would lose its flakes for good. A missing
            # attempt is an empty job list (404), and an outage raises, so
            # this run is not recorded as done.
            loaded = provider.with_jobs(run)
            entry: RunRecord = provider.run_record(loaded)
            fresh: list[Flake] = []
            upgrades: list[Flake] = []

            if loaded.attempts > 1:
                # Aggregate jobs ("Total Success" style) fail whenever any
                # real job fails, so they double-count.
                for confirmed in provider.failed_then_passed(loaded):
                    if confirmed.name.lower().startswith("total "):
                        continue
                    existing = index.get((rid, confirmed.job_id))
                    if existing is not None:
                        # corroborated earlier, re-run since: one record,
                        # the stronger oracle, the signature we already have
                        if existing.get("oracle", RERUN) != RERUN:
                            upgrades.append(existing)
                        continue
                    flake: Flake = {
                        "run_id": rid,
                        "job_id": confirmed.job_id,
                        "job": confirmed.name,
                        "date": loaded.created_at[:10],
                        "oracle": RERUN,
                    }
                    if confirmed.web_url:
                        flake["web_url"] = confirmed.web_url
                    fresh.append(flake)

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
