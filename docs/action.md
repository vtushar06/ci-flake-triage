# action

`action.yml` is a composite action. A workflow in another repository pins a
revision of this one, and the action installs that revision and runs the
flaketriage commands you list. The package is read-only against GitHub.
`propose` writes `reports/proposed-comments.md` and stops.

Forking this repository and editing `.github/workflows/triage.yml` is the
other way to run it. That workflow is described in `docs/deploy.md`.

## inputs

| input | default | what it does |
| --- | --- | --- |
| `repo` | the calling repository | `owner/name`. Applied to a `scan` line that does not already name a repository. |
| `workflow` | `ci.yml` | Workflow file name, applied together with `repo`. |
| `token` | the calling workflow token | Exported as `GH_TOKEN` for the `gh` CLI. It is not placed on a command line. |
| `data-dir` | the calling workspace | Passed as `--data-dir`. |
| `commands` | `scan`, `extract`, `report`, `weekly`, `propose` | One flaketriage invocation per line. |

The action also sets the output `reports-dir` to `<data-dir>/reports`.

Python is 3.12, inside the range this package supports. The install is
`pip install` of `github.action_path`, the checkout of the revision the
workflow pinned, so the code that runs is the code you pinned. The package
has no runtime dependencies. pip still downloads a build backend on a cold
runner.

## commands

Blank lines and lines whose first character is `#` are ignored. Each
remaining line is split with `shlex` and run as:

```
python -P -m flaketriage --data-dir <data-dir> <line>
```

`-P` keeps the caller's working directory off `sys.path`, so a checkout that
happens to contain a `flaketriage` directory cannot shadow the install.

A `scan` line with no repository becomes `scan <repo> <workflow>`, and any
flags stay after those two arguments. A line that already has both keeps
them. `--limit` and `--created` take a value (`--limit 10` or `--limit=10`).
The runs listing stops at about 1000 results, so an older window is a
separate line, `scan --created 2026-01-01..2026-03-01`.

`extract --retry-no-log` clears the no-log marker before fetching again.
`corroborate` is the second oracle and is not in the default list; put it
after `extract` when you want it. `report --no-issues` skips the issue
query and is the offline command. `trend` reads the corpus and prints which
signatures are new, rising, steady, or gone quiet; the rules are in
`docs/trends.md`. `export --format junit|csv|sarif|json` writes the known
signatures for another tool. `--since YYYY-MM-DD` and `-o FILE` belong on
that line; the shape is in `docs/export.md`. `quarantine` writes an expiring
TOML list and does not edit a workflow. `quarantine check FILE` exits 1 when
a row has expired or gone quiet, which fails the action step until the row
is removed. See `docs/quarantine.md`. `policy check FILE` exits 1 when a
rule would quarantine or release. `notify` is a dry run unless the line
includes `--send`, which POSTs only to a webhook named in the notify
config; it is not in the default command list. See `docs/policy.md` and
`docs/notify.md`. `analyze --evidence context` stays off
GitHub; `auto` and `diff` fetch logs. `analyze` still needs a model endpoint,
so it stays off the default list.

The `data-dir` input is the only place `--data-dir` is set. A command line
that repeats the flag is rejected, so the two cannot disagree.

A usage problem exits 2 and the remaining lines do not run. A line that
exits non-zero stops the list and the step fails with that status. Whatever
that command already wrote stays in `data-dir`.

## token

`gh` reads `GH_TOKEN`. Scanning the same repository the workflow runs in
needs `actions: read` on that token. `report` and `propose` list issues, so
they also need `issues: read`.

The workflow token can read Actions in its own repository. It cannot read
job logs in a different repository. A 403 from that token is an auth
failure, not a missing log. Point `token` at a read-only personal access
token with `actions: read` on the repository you are scanning, the same
shape this repo uses as `PODMAN_READ_TOKEN` for podman:

```yaml
token: "${{ secrets.FLAKE_READ_TOKEN }}"
repo: podman-container-tools/podman
workflow: ci.yml
```

## data directory

`--data-dir` is the workspace root:

- `data/corpus.json` is the corpus
- `reports/known-flakes.md` and `reports/known-flakes.json` are the full report
- `reports/weekly.md` and `reports/proposed-comments.md` are the other reports

The action does not commit and does not push. A scheduled run is incremental
only when the next job can see `data/corpus.json`. `examples/workflows/flake-triage.yml`
restores that file from the Actions cache and uploads `reports/` as an
artifact. Committing `data/corpus.json` and `reports/` is the other way to
keep them; that needs `contents: write` and a later step of your own.

The example grants `actions: write` so the cache can be saved. The tool
itself only reads. A workflow that commits the corpus instead of caching it
can narrow that to `actions: read`.

## pinning

Third-party actions in `action.yml`, the smoke workflow and the example are
pinned to a full commit SHA, with the version in a comment on the same line.
Pin `vtushar06/ci-flake-triage` the same way before you depend on it. This
repository is private, so another repository can use the action only when
its workflow is allowed to read this one. A workflow in this repository can
use `./`.

## smoke

`.github/workflows/action-smoke.yml` copies the committed corpus to an empty
directory and runs the action with `report --no-issues` and a token that is
not a credential. The job fails unless `reports/known-flakes.md` was created
there and names `podman-container-tools/podman`. Setting up Python still
downloads a Python build. The triage command does not call GitHub.
