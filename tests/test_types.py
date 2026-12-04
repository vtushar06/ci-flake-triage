import json
from pathlib import Path


def test_committed_corpus_keys_fit_the_record_shapes() -> None:
    root = Path(__file__).resolve().parents[1]
    with (root / "data" / "corpus.json").open(encoding="utf-8") as handle:
        state = json.load(handle)
    assert set(state) <= {"repo", "workflow", "runs", "flakes"}
    flake_keys: set[str] = set()
    for flake in state["flakes"]:
        flake_keys.update(flake)
    assert flake_keys <= {
        "run_id",
        "job_id",
        "job",
        "date",
        "sig",
        "raw",
        "no_log",
        "context",
        "oracle",
        "confirmed_in_runs",
        "bucket",
        "why",
        "model",
    }
    run_keys: set[str] = set()
    for run in state["runs"].values():
        run_keys.update(run)
    assert run_keys <= {"attempts", "created", "corr"}
