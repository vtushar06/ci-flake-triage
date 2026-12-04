# deploy

Fork the repo, and it runs itself: `.github/workflows/triage.yml` scans daily, runs the tests
first, then `scan`, `extract`, `corroborate`, `report`, `weekly` and `propose`. If one of those
steps fails, the runs it had already finished stay in `data/corpus.json` and the workflow
commits that file anyway, then fails the job so the red run is visible.

The job reads logs with `PODMAN_READ_TOKEN`, a read-only personal access token that has
`actions:read`. The default `GITHUB_TOKEN` cannot read job logs in another repository, and a 403
from that used to be stored as a missing log. When the secret is unset the workflow falls back
to `GITHUB_TOKEN` and the next log fetch fails with a message that names `PODMAN_READ_TOKEN`.

Daily commits land on the default branch. Set the repository variable `FLAKETRIAGE_DATA_BRANCH`
to an existing branch (for example `triage-data`) to check out and push the refresh there
instead, so the default branch is not moved by the data. That branch needs the tool on it; merge
the default branch into it when the code changes.

To point it at another project, change the repo and workflow name in the scan step. First run on
a fresh project: expect the ~1000-result listing cap - backfill older history with
`scan --created A..B` windows.

The model stage is optional and off by default. To enable it anywhere:

    FLAKETRIAGE_MODEL_URL   openai-compatible endpoint (default http://localhost:11434/v1, ollama)
    FLAKETRIAGE_MODEL       model name (default qwen2.5:3b)
    FLAKETRIAGE_MODEL_KEY   only for hosted endpoints

Local setup: Python 3.11 or newer, `python3 -m pip install -e ".[dev]"`, and a logged-in `gh`.
The model stage is optional: install ollama and `ollama pull qwen2.5:3b` to enable it. There is
no service, no database, no queue - state is one JSON file.
