"""Second oracle: recognise a known flake in a run nobody re-ran.

The rerun oracle in ingest.py only sees a failure once a maintainer has
clicked re-run. Measured on this corpus that is 28% of runs, so roughly
seven out of ten runs are invisible to it - a job failed once, irritated
somebody, and got papered over by a push.

This module covers part of that gap without needing a re-run. If a failure
signature has already been *proven* flaky by a maintainer's own re-run
somewhere else, then the same signature appearing in a run nobody re-ran is
the same known flake showing up again. The evidence is weaker than the rerun
oracle - there is no passing twin of that exact job to diff against - so
these are recorded with oracle="corroborated" and are never mixed into the
rerun-confirmed counts.

Two guards matter, and both cost real accuracy if dropped:

  1. Only signatures confirmed by the *rerun* oracle seed this. A
     corroborated flake never corroborates another one, so a single wrong
     match cannot spread through the corpus.
  2. Signatures that classify as "designed" are excluded. podman's
     tests-included gate fails on purpose until a maintainer applies a
     label; it is the single most frequent signature in the corpus and
     labelling every one of its instances a flake would be wrong.

What this still cannot see: a failure whose signature has never once been
re-run to green, and anything with no framework marker at all.
"""

from collections.abc import Callable

from .classify import classify
from .extract import log_unavailable
from .providers.select import provider_for
from .signatures import find_failure, normalise, prepare_log
from .store import CORROBORATED, RERUN, load_state, save_state
from .types import Corpus, Flake

# a rerun-confirmed flake carries no oracle field in corpora written before
# this module existed; treat those as the rerun oracle they came from.
# The strings live in store so the migration and this oracle agree.


def oracle_of(flake: Flake) -> str:
    return flake.get("oracle", RERUN)


def confirmed_signatures(state: Corpus) -> dict[str, int]:
    """Signatures the rerun oracle has proven, minus the designed failures.

    Returns {signature: number of distinct runs it was confirmed in}. The
    count is kept because a signature confirmed across several independent
    runs is much stronger evidence than one confirmed once.
    """
    runs_per_sig: dict[str, set[str]] = {}
    for flake in state["flakes"]:
        if oracle_of(flake) != RERUN:
            continue
        sig = flake.get("sig")
        if not sig:
            continue
        if classify(sig, flake.get("raw", ""))[0] == "designed":
            continue
        runs_per_sig.setdefault(sig, set()).add(flake["run_id"])
    return {sig: len(runs) for sig, runs in runs_per_sig.items()}


def signature_of(text: str) -> tuple[str, str]:
    """The failure line for a log, using framework markers only.

    Same rule as extract: never a bare grep for "Error", because podman's
    negative tests print expected errors that a naive grep reads as failures.
    The stored raw line is capped at 300 characters before it is normalised,
    which is what this oracle has always done.
    """
    found = find_failure(text)
    if not found:
        return "", ""
    raw = found[:300]
    return raw, normalise(raw)


def _prepared(text: str, provider: str) -> str:
    return prepare_log(text, provider)


def corroborate(
    limit: int | None = None,
    created: str | None = None,
    min_runs: int = 1,
    log: Callable[..., None] = print,
) -> Corpus:
    """Walk runs that were never re-run and match their failures to known flakes.

    min_runs raises the bar on the seeding side: with min_runs=2 only
    signatures the rerun oracle confirmed in two or more distinct runs are
    allowed to corroborate anything.
    """
    state = load_state()
    repo, workflow = state.get("repo"), state.get("workflow")
    if not repo:
        raise SystemExit("no corpus yet - run scan first")

    known = {sig: count for sig, count in confirmed_signatures(state).items() if count >= min_runs}
    log(f"{len(known)} rerun-confirmed signatures eligible to corroborate")
    if not known:
        return state

    seen = {(str(flake["run_id"]), str(flake["job_id"])) for flake in state["flakes"]}
    scanned = added = nolog = 0
    provider = provider_for(state)
    try:
        workflow_ref = provider.resolve_workflow(repo, workflow or "")
        for run in provider.completed_runs(workflow_ref, created=created):
            rid = run.id
            entry = state["runs"].get(rid)
            # only runs the rerun oracle cannot help with, and only failing ones.
            # GitLab does not know the attempt count until jobs are loaded, so
            # a zero means "not loaded yet" and is checked again below.
            if run.attempts > 1 or run.conclusion != "failure":
                continue
            if entry and entry.get("corr"):
                continue  # incremental: already corroborate-scanned
            if limit and scanned >= limit:
                break
            loaded = provider.with_jobs(run)
            if loaded.attempts > 1:
                continue

            # held until every job on this run has been read, so a failure
            # halfway does not mark the run done or keep a partial flake
            pending: list[Flake] = []
            missed = 0
            for job in provider.failed_jobs(loaded):
                # aggregate gate jobs go red whenever any real job does
                if job.name.lower().startswith("total "):
                    continue
                job_id = job.id
                if (rid, job_id) in seen:
                    continue
                text = provider.job_log(repo, job_id)
                if text is not None:
                    text = _prepared(text, provider.name)
                if text is None or log_unavailable(text):
                    missed += 1
                    continue
                raw, sig = signature_of(text)
                if not sig or sig not in known:
                    continue
                record: Flake = {
                    "run_id": rid,
                    "job_id": job_id,
                    "job": job.name,
                    "date": loaded.created_at[:10],
                    "raw": raw,
                    "sig": sig,
                    "oracle": CORROBORATED,
                    "confirmed_in_runs": known[sig],
                }
                if job.web_url:
                    record["web_url"] = job.web_url
                pending.append(record)

            state["flakes"].extend(pending)
            for record in pending:
                seen.add((rid, str(record["job_id"])))
            added += len(pending)
            nolog += missed
            state["runs"].setdefault(rid, provider.run_record(loaded))
            state["runs"][rid]["corr"] = True
            scanned += 1
            if scanned % 10 == 0:
                save_state(state)
                log(f"  {scanned} never-rerun failing runs scanned, {added} corroborated")
    finally:
        save_state(state)

    log(
        f"done: {scanned} never-rerun failing runs scanned, "
        f"{added} corroborated flakes added, {nolog} jobs had no retrievable log"
    )
    return state


def summary(state: Corpus | None = None) -> dict[str, int]:
    """Counts per oracle, so the two are never reported as one number."""
    loaded = state if state is not None else load_state()
    out = {RERUN: 0, CORROBORATED: 0}
    for flake in loaded["flakes"]:
        which = oracle_of(flake)
        out[which] = out.get(which, 0) + 1
    return out
