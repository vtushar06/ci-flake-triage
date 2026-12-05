# ci-flake-triage

A pipeline that finds confirmed flakes in GitHub Actions or GitLab CI, classifies them, matches
them against the repo's open flake issues, and writes the report a reviewer can actually use.
It needs no change to the CI it watches. It reads only what that CI already stores. GitHub is
the default. GitLab is `--provider gitlab`; the setup, the token, and the self-hosted URL are
in `docs/gitlab.md`.

I built it against podman's CI, on that project's `ci` workflow after the move off Cirrus.
The committed corpus is that history. The daily job rewrites `reports/`, so the live counts
are the header of `reports/known-flakes.md`, not a number in this file.

One thing worth knowing: the Actions runs listing stops at about 1000 results per query, so one
pass cannot see a longer history. `scan --created A..B` windows past the cap, and state is keyed
by run id so overlapping windows never double-count.

## the idea

Maintainers re-run jobs they believe failed for no real reason. That judgement is already in the
API: a job that failed on one attempt and passed on a later attempt of the same run cannot have
been the code, because the commit never changed. Walk the rerun history and you get a corpus of
confirmed flakes with zero instrumentation.

That is the strong oracle. It only sees a failure after somebody clicked re-run, which on this
corpus is a minority of runs. The second oracle is weaker on purpose and is never folded into the
first: if a signature has already been proved flaky by a maintainer's own re-run, the same
signature in a run nobody re-ran is the same flake showing up again. There is no passing twin of
that exact job to diff against, so those rows are `corroborated`, not `rerun`. A signature that
fails by design, such as the tests-included make gate, is not allowed to seed it.

```
scan         incremental walk of completed runs, diff attempts, keep failed-then-passed jobs
extract      fetch each failing job's log, take the failure line via framework markers only
corroborate  second oracle: known signatures in runs nobody re-ran
classify     rule buckets: test / designed / infra / no-log / unknown
match        candidate links to open flake-labelled issues, with the basis stated
report       known-flakes.md and known-flakes.json
weekly       the last 7 UTC days
propose      draft issue comments, one per issue, never posts
```

## install

Python 3.11 or newer, and a logged-in `gh`. The package has no runtime dependencies.

```
python3 -m pip install -e ".[dev]"
```

That puts `flaketriage` on your path and installs the linters and the test runner.
`python3 -m flaketriage` still works. `python3 -m pip install .` is the tool without
the dev extra.

State is the current directory (`data/corpus.json`, `reports/`), unless you pass
`--data-dir` or set `FLAKETRIAGE_HOME`. That directory is the workspace root, not the
`data/` folder inside it. A `causes.json` or `classify.txt` in the workspace overrides
the copy shipped in the package. `store.toml` can point the same commands at a sqlite
database instead; JSON stays the default. See docs/store.md.

## run it

```
flaketriage scan podman-container-tools/podman ci.yml
flaketriage --provider gitlab scan group/project .gitlab-ci.yml
flaketriage extract
flaketriage corroborate          # known flakes in runs nobody re-ran
flaketriage report               # known-flakes.md and known-flakes.json
flaketriage report --no-issues   # same, with no GitHub calls
flaketriage weekly               # last 7 UTC days
flaketriage propose              # draft issue comments - never posts
flaketriage journal <job-id>     # fetch the job's systemd journal artifact
flaketriage diff <job-id>        # lines only in the failing attempt
flaketriage analyze              # model verdicts - optional, local by default
flaketriage check "<test name>"  # is this a known flake? --limit N, --json
flaketriage eval                 # measure the model against hand labels
```

`flaketriage --version` prints the version. `-h` exits 0. A bad invocation exits 2.
A failed provider request prints the reason and exits 1.

`scan` takes `--limit` and `--created A..B`. `extract --retry-no-log` queues logs
that were filed as missing.

`diff` is the piece nothing else in the survey had: every rerun-confirmed flake has both a
failing and a passing log for the same job on the same commit, so the lines unique to the
failing attempt are the mechanism evidence. `analyze` feeds exactly that, or the context
block, to a small model and stores the verdict in its own field. It never overrides the
rule bucket. docs/tuning.md is how a maintainer changes its behaviour, and docs/evaluation.md
is how they know whether the change helped.

Read-only against the CI provider. Nothing in this package creates or edits an
issue, a comment, a pull request, or a pipeline, and it does not retry a job.
`notify --send` can POST a rendered payload to an incoming webhook the operator
named; the default is a dry run and opens no connection. State lives
in `data/corpus.json` (or the sqlite database named by `store.toml`) and scanning is
incremental, so after the first pass a daily run only touches new runs.

It runs itself: `.github/workflows/triage.yml` does the scan daily, runs the tests first, and
commits the refreshed corpus and reports back to the repo, so `reports/` on the default branch
is always current.

## reports

`report` builds one model and renders it twice. `reports/known-flakes.md` is the thing a
person reads: every signature, bucketed, with the date window, an issue candidate when the
matcher has one, and the two oracles counted apart. `reports/known-flakes.json` is the same
model for anything that should not scrape the markdown. `report --no-issues` skips the issue
query, so it runs against the corpus on disk with no network.

`weekly` is the last seven UTC days, counting today and the day seven days earlier. The
headline keeps three numbers apart: rerun-confirmed, corroborated, and how many of those
flakes have no retrievable log. The no-log count is not a third oracle. A missing log is
still the rerun or the corroborated flake it came from, and the sentence says so. One flake
is "1 flake" and one signature is "1 signature".

When flakes with no log are a majority of that window, the header says so. A failed fetch is
stored the same way as a log that is gone, so a week of empty signatures is a data problem,
not a quiet week. That is what the August log-token failure looked like, and the report
never said it.

`propose` writes `reports/proposed-comments.md` and stops. Designed failures (the make gate
fails until a person acts) and flakes with no log are left out, even when an issue title
matches them. Several signatures that land on one issue become one draft, and each draft
keeps the rerun count and the corroborated count separate. Anything marked needs-check
failed the verbatim-error test and has to be opened before it is used. On this data, 6 of
16 automated matches were wrong. The gate is a design decision, not a missing feature.

## borrowed, with credit

Two ideas here come from kubernetes/test-infra's triage tool: part of the masking set in
normalise(), and the similarity grouping behind the "possible families" section of the report.
Their version merges similar failure text into one cluster. Measured on this corpus, that joins
genuinely different tests (mount + stop, --since + --until), so here similar signatures are
only suggested as a family and never merged. The counts stay separate and a human decides.

## the three rules that came from being wrong

Everything opinionated in this pipeline exists because the naive version produced a wrong answer
on real data first.

**Framework markers only, never a generic error grep.** Negative tests print expected errors
constantly. A greedy `Error:` pattern once produced a confident top flake out of a test literally
named "bad machine name".

**Issue matches are candidates, not verdicts.** Of 16 name-based matches against podman's open
flake issues, opening the actual logs moved six, in both directions. The matcher states its
basis (error string found verbatim in the issue body, or name similarity only) and flags
everything in the second class as needs-check.

**The job log can point the wrong way.** The most frequent signature in the corpus got a wrong
first diagnosis from its job log; the run's journal artifact showed the event the test waits for
firing 19-60 ms before the test starts listening. Classification here stops at what the log can
actually support, and the report says which results need a human with the artifact.

## tests

`pytest`. The tests do not call `gh` or the network; a test that does is failed by the suite.
The fixtures are real log shapes, including the negative-test trap that once produced a
confident wrong answer. CONTRIBUTING.md lists the four checks CI runs.

`journal` exists because the job log can point the wrong way. It turns the five-API-call
artifact dance into one command. A re-run leaves two same-named journal artifacts on a run;
the tool takes the failing attempt's, because the passing re-run's journal is a healthy journal
and silently answers the wrong question.

## files

- `flaketriage/` - the package, stdlib only
- `flaketriage/resources/` - the cause list and the classify prompt, bundled with the package
- `data/corpus.json` - full scan state; buckets are derived when the report is built
- `docs/store.md` - the sqlite backend, the schema, and `store migrate`
- `reports/known-flakes.md` - generated: every signature, bucketed, with issue candidates
- `reports/known-flakes.json` - the same report as data
- `reports/weekly.md` - generated: the last seven UTC days
- `reports/proposed-comments.md` - generated: the drafts a human reviews before anything is posted
- `docs/verification.md` - the hand-verified triage of the open flake issues
- `docs/healthcheck-deep-dive.md` - the worked example behind the journal rule
- `docs/tuning.md`, `docs/evaluation.md` - how the optional model is changed and measured
- `docs/test-reports.md` - test-level flakes from JUnit, go test, and pytest JSON

## trends

`flaketriage trend` compares each signature across rolling UTC weeks and prints which are new,
rising, steady, or gone quiet. It reads the corpus only. Thresholds and the window length are
flags; the rules and the JSON shape are in docs/trends.md.

## export

`flaketriage export --format junit|csv|sarif|json` writes one record per known flake
signature for another tool to consume. `--since YYYY-MM-DD` keeps flakes on or after
that UTC day, and `-o FILE` writes a file instead of stdout. Columns, the JUnit flaky
marker, and the SARIF shape are in docs/export.md.

## test reports

`flaketriage tests ingest` reads JUnit, `go test -json`, and pytest JSON from a rerun's artifacts, and `flaketriage tests report` lists the tests that failed and later passed on the same commit. The formats, the attempt pairing, and the ledger under `data/test-results/` are in docs/test-reports.md.

## quarantine

`flaketriage quarantine` writes a TOML list of signatures that flake often enough to skip for a
while, each with an expiry date. `flaketriage quarantine check quarantine.toml` exits 1 when a
row has expired or gone quiet, so a stale skip fails until somebody removes it. The command never
edits a workflow. See docs/quarantine.md.

## policy

`flaketriage policy explain policy.toml` prints which quarantine rule fired
for each job, and why: the rate or the clean-run count, the severity, and the
CODEOWNERS owners. `policy check` exits 1 when a quarantine or a release
fired. `quarantine --policy policy.toml` writes the list from those rules.
The file format is `docs/policy.md`. `examples/policy.toml` is a complete file.

## notify

`flaketriage notify` renders Slack, Teams, generic webhook, GitHub comment,
and email messages from those decisions. Repeats inside a window are
suppressed, and a digest can hold them until a batch window elapses. The
default is a dry run. `--send` is what POSTs a webhook. GitHub text and email
are files, and nothing is posted to GitHub. See `docs/notify.md`.

## statistics

`flaketriage stats` estimates a flake rate per signature and per job: a Wilson interval, a
beta-binomial credible interval, a score that down-weights small samples and old days, and a
ranking by estimated wasted CI minutes. `stats changes` looks for the day a rate shifted.
`stats compare --split DATE` tests whether that split actually reduced the rate. `report
--stats`, `trend --stats`, and `quarantine --stats` add the same intervals to those commands.
The formulas and the flags are in docs/statistics.md.

## from another repository

`action.yml` is a composite action. It installs this package and runs the commands
you list, with the corpus in a directory you pass as `--data-dir`. The inputs, the
token, and a workflow to copy are in `docs/action.md`.

## dashboard

`flaketriage dashboard` writes `reports/dashboard.html`, one self-contained page of the
local corpus: the counts, the buckets, a daily sparkline, and every signature. Click a
column heading to sort. It does not call GitHub. docs/dashboard.md describes the page.

## store

`flaketriage store migrate` rewrites the corpus to schema 2, or copies it into sqlite.
`store export` writes that database back as the same JSON `save_state` produces.
`store check` exits 1 when the file or its indexes do not match the documents, and
`store vacuum` compacts the file. The daily commands keep calling `load_state`.
docs/store.md is the schema and the WAL rules.

## local browser

`flaketriage serve` reads the corpus on disk and serves it at
`http://127.0.0.1:8765/`. The HTML pages and the JSON API under `/api/` are
the same numbers as the dashboard and the known-flakes report. `/openapi.json`
describes the routes. The process does not call GitHub and does not write
the corpus. Attempt diffs need a local `--logs` directory, and draft comments
need a local `--issues` file. docs/serve.md is the map.

## security and updates

Report a vulnerability the way `SECURITY.md` describes. Do not put a token or a full
job log in an issue. `.github/dependabot.yml` opens a weekly pull request for GitHub
Actions and for the dev tools pinned in `pyproject.toml`.

