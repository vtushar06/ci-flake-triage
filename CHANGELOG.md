# Changelog

## Unreleased

Changes that are not in a release yet are files in `changelog.d/`, one per
pull request. They are folded into this file when a version is cut.

## 0.2.0

### Reports

- `report` writes `reports/known-flakes.json` from the same model as the
  markdown.
- `weekly` counts rerun-confirmed, corroborated and no-log flakes separately,
  uses UTC, and pluralises.
- The report header warns when flakes with no log are a majority of the window.
- `propose` skips designed failures and flakes with no log, writes one draft
  per issue, and keeps the two oracle counts apart.

### Trends

- `flaketriage trend` flags signatures that are new, rising, steady, or gone
  quiet across rolling UTC weeks. Thresholds are flags. See docs/trends.md.

### Export

- `flaketriage export` writes each known flake signature as JUnit, CSV,
  SARIF 2.1.0, or JSON (`--since`, `-o`).

### GitHub client

- A 502 or a dropped connection is retried. A 403 stops at once and names
  `PODMAN_READ_TOKEN`, instead of being stored as a missing log.
- `scan`, `extract` and `corroborate` save the runs they finished when a
  request keeps failing, and the command exits 1.
- The corpus is schema 2: job ids are strings, every flake names its oracle,
  and a corroborated job that is later re-run stays one record.
- An empty log or a storage-error page is a missing log. A short log is still
  read.
- The daily workflow runs `corroborate`, commits whatever progress was saved
  if a step fails, and can push that commit to another branch.

### Model

- The model client reads its URL, name and key when it is called. An endpoint
  that cannot be reached makes `analyze` and `eval` exit 1 and print
  `model unavailable`, with no traceback, and verdicts already written stay
  written.
- `analyze --evidence auto|context|diff` prefers the attempt diff when both
  logs are still there, otherwise the context block, and records which one a
  verdict used. `auto` is the default. A run that stops early keeps the
  verdicts it finished.
- A cause other than unknown is kept only when its quote is non-empty and
  appears in the evidence. Confidence has to be high, medium or low.
- `eval` scores verdict pairs with per-class precision and recall, prints the
  evidence used on each row, and `--json` prints the same result. It defaults
  to the context block so it still runs after the logs expire.
- Journal download chooses the zip member by name. It already took the
  earliest artifact, and it reports an expired artifact instead of writing a
  file.

### Profiles

- Failure markers, classify rules, normalisation masks, the issue label and
  match stopwords come from a TOML profile. `podman` is the default and
  matches the previous behaviour. `generic` covers pytest, go test, jest and
  make. Set `profile` in `flaketriage.toml` to switch. See docs/profiles.md.

### Quarantine

- `flaketriage quarantine` writes an expiring TOML list of signatures whose
  confirmed-flake rate clears a threshold, and `quarantine check` exits 1
  when a row has expired or the signature has gone quiet.

### Reusable action

- `action.yml` is a composite action. Another repository can pin it, and the
  action installs that revision and runs the flaketriage commands you list.
  The token is passed only as `GH_TOKEN`.
- `.github/workflows/action-smoke.yml` runs `report --no-issues` against a
  copy of the committed corpus and does not call GitHub. `docs/action.md`
  describes the inputs, and `examples/workflows/flake-triage.yml` is a
  workflow to copy.

### Dashboard

- `flaketriage dashboard` writes one self-contained HTML file from the local
  corpus: summary counts, the classify buckets, a daily sparkline, and a
  signature table that sorts in the browser. Log text is escaped, and the
  page loads nothing from the network.

### Repository

- Security reports go through SECURITY.md. A token the tool was given is not
  a bug-report issue.
- Issue forms ask for a command or a signature, and they say not to paste a
  token or a full job log.
- Dependabot opens a weekly pull request for the pinned dev tools and for
  GitHub Actions.

## 0.1.0

- The tool installs with pip. `flaketriage` is a command, and
  `python -m flaketriage` still works.
- State is read from `--data-dir`, then `FLAKETRIAGE_HOME`, then the current
  directory, so an install does not write inside site-packages.
- The cause list and the classify prompt ship inside the package. A
  same-named file in the data directory overrides the bundled copy.
- Lint, types and tests run on Python 3.11, 3.12 and 3.13 for every push to
  main and every pull request.
