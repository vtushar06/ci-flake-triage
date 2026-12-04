import json

from flaketriage.paths import corpus_path
from flaketriage.store import empty_state, load_state, save_state


def test_missing_corpus_is_empty_and_creates_nothing() -> None:
    assert load_state() == empty_state()
    assert not corpus_path().exists()


def test_roundtrip_matches_json_dump() -> None:
    state = {
        "repo": "o/r",
        "workflow": "ci.yml",
        "runs": {"1": {"attempts": 2, "created": "2026-08-01"}},
        "flakes": [{"run_id": "1", "job_id": 5, "job": "sys", "date": "2026-08-01"}],
    }
    save_state(state)
    assert not corpus_path().with_name("corpus.json.tmp").exists()
    assert corpus_path().read_text(encoding="utf-8") == json.dumps(state, indent=1)
    assert load_state()["repo"] == "o/r"
    assert load_state()["flakes"][0]["job_id"] == 5
