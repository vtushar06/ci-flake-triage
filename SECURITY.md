# Security policy

## Supported versions

No release is published. `main` is the only supported line. The package requires
Python 3.11 or newer, and CI runs the checks on 3.11, 3.12 and 3.13.

## Reporting a vulnerability

Do not open a public issue. Do not paste a token, a model key, or a full job log.

Open a draft advisory if you can:

<https://github.com/vtushar06/ci-flake-triage/security/advisories/new>

Otherwise email Tushar Verma at tusharmyself06@gmail.com. That address is the
one in `pyproject.toml`.

## What to report

GitHub access goes through `gh` and is read-only. Nothing in this package
creates or edits an issue, a comment, or a pull request. `propose` writes
`reports/proposed-comments.md` and stops. `notify` renders the same kind of
draft and writes it to a file. A code path that posts to GitHub is a
vulnerability.

`notify --send` is the one network write. It POSTs a JSON payload to an
incoming-webhook URL taken from the environment (`FLAKETRIAGE_WEBHOOK_URL`,
`FLAKETRIAGE_TEAMS_WEBHOOK`, or the variable named in the notify config).
The default command is a dry run and does not open a connection. Redirects
are not followed, and proxy variables are ignored, so the payload is not
sent to a second host. A send to a host other than the configured webhook,
or a webhook URL printed into a report or an error, is a vulnerability.
The GitHub sink and the email sink never use this path: email is an `.eml`
file, and the GitHub sink is markdown on disk.

Also report:

- `GH_TOKEN`, `GITHUB_TOKEN`, `PODMAN_READ_TOKEN` or `FLAKETRIAGE_MODEL_KEY`
  showing up in command output, a generated report, or the committed corpus.
  Those are credentials this tool was given. A secret that an upstream job
  already printed is that log's contents; still say if this repository then
  committed the line.
- `analyze` sending the prompt to a host other than `FLAKETRIAGE_MODEL_URL`,
  or attaching `FLAKETRIAGE_MODEL_KEY` to a request for a different host. The
  default URL is `http://localhost:11434/v1` (a local ollama). The key is sent
  as a bearer token only when the variable is set.
- A journal download that writes outside `data/journals/<job-id>.log` under
  the data directory (`--data-dir`, then `FLAKETRIAGE_HOME`, then the current
  directory). The zip member name is not used as the output path.

The tool does not execute lines from a job log or a journal.

## What this is not

A wrong bucket, a missed signature, or a designed failure counted as a test
is a flake-signature report, not a vulnerability. Use the issue form.

## Private logs

`scan` stores failure lines. The daily workflow commits `data/corpus.json`
and `reports/`. Do not point the tool at a repository whose logs contain
secrets you cannot publish.

`PODMAN_READ_TOKEN` is a read-only personal access token with `actions:read`.
The daily workflow scans `podman-container-tools/podman` with it, because
`GITHUB_TOKEN` cannot read job logs in another repository, and falls back to
`GITHUB_TOKEN` only when that secret is unset. The tool should not print
either token.

## Dependencies

There is no runtime dependency. The dev tools are pinned in `pyproject.toml`.
`.github/dependabot.yml` updates those and the GitHub Actions each week.
CodeQL runs on the Python in this repository. It does not scan the project
whose workflow is being triaged.
