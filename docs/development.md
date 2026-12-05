# development

Where the code lives, how a corpus moves through it, where the tests and
fixtures are, and how a command is registered. Behaviour of each module is
in `docs/architecture.md`.

## module map

Every file under `flaketriage/`. The command modules parse arguments and
call the library next to them. `flaketriage/commands/__init__.py` only
documents that split. `flaketriage/cli.py` imports each command module and
calls its `register`.

| path | role | tests |
| --- | --- | --- |
| `flaketriage/__init__.py` | package version | `tests/test_cli.py` (`--version`) |
| `flaketriage/__main__.py` | `python -m flaketriage`, which calls `cli.main` | no test imports this module; `tests/test_cli.py` calls `cli.main` |
| `flaketriage/cli.py` | parser, exit codes | `tests/test_cli.py` |
| `flaketriage/gh.py` | `gh` client and error types | `tests/test_gh.py`, `tests/test_fakegh.py` |
| `flaketriage/store.py` | corpus load, migrate, atomic save | `tests/test_store.py` |
| `flaketriage/types.py` | corpus TypedDicts | `tests/test_types.py` |
| `flaketriage/paths.py` | workspace paths and `resource()` | `tests/test_paths.py` |
| `flaketriage/profile.py` | TOML profiles | `tests/test_profile.py` |
| `flaketriage/signatures.py` | markers and normalisation | `tests/test_signatures.py` |
| `flaketriage/classify.py` | rule buckets | `tests/test_classify.py` |
| `flaketriage/ingest.py` | `scan` | `tests/test_ingest.py`, `tests/test_pipeline.py` |
| `flaketriage/extract.py` | `extract` | `tests/test_extract.py`, `tests/test_nolog.py`, `tests/test_pipeline.py` |
| `flaketriage/corroborate.py` | `corroborate` | `tests/test_corroborate.py`, `tests/test_pipeline.py` |
| `flaketriage/commands/acquire.py` | registers `scan`, `extract`, `corroborate` | the three suites above, plus `tests/test_cli.py` |
| `flaketriage/artifacts.py` | `journal` | `tests/test_artifacts.py` |
| `flaketriage/attemptdiff.py` | `diff` and the attempt evidence `analyze` sends | `tests/test_attemptdiff.py`, `tests/test_analyze.py` |
| `flaketriage/commands/forensics.py` | registers `journal` and `diff` | `tests/test_artifacts.py`, `tests/test_attemptdiff.py`, `tests/test_cli.py` |
| `flaketriage/match.py` | issue candidates | `tests/test_match.py` |
| `flaketriage/check.py` | `check` | `tests/test_check.py` |
| `flaketriage/commands/lookup.py` | registers `check` | `tests/test_check.py`, `tests/test_cli.py` |
| `flaketriage/report.py` | report model, markdown, JSON, weekly | `tests/test_report.py` |
| `flaketriage/propose.py` | draft comments | `tests/test_propose.py` |
| `flaketriage/commands/reports.py` | registers `report`, `weekly`, `propose` | `tests/test_report.py`, `tests/test_propose.py` |
| `flaketriage/trend.py` | rolling-window classes | `tests/test_trend.py` |
| `flaketriage/commands/trend.py` | registers `trend` | `tests/test_trend.py` |
| `flaketriage/export.py` | JUnit, CSV, SARIF, JSON | `tests/test_export.py` |
| `flaketriage/commands/export.py` | registers `export` | `tests/test_export.py` |
| `flaketriage/quarantine.py` | quarantine TOML and audit | `tests/test_quarantine.py` |
| `flaketriage/commands/quarantine.py` | registers `quarantine` and `quarantine check` | `tests/test_quarantine_cli.py` |
| `flaketriage/globmatch.py` | path and text globs for rules and CODEOWNERS | `tests/test_globmatch.py` |
| `flaketriage/owners.py` | CODEOWNERS parser | `tests/test_owners.py` |
| `flaketriage/policy.py` | quarantine policy load and evaluation | `tests/test_policy.py` |
| `flaketriage/commands/policy.py` | registers `policy check` and `policy explain` | `tests/test_notify.py` |
| `flaketriage/notify/__init__.py` | notify public entry points | `tests/test_notify.py` |
| `flaketriage/notify/template.py` | notification templates | `tests/test_notify_template.py` |
| `flaketriage/notify/events.py` | event records for a sink | `tests/test_notify.py` |
| `flaketriage/notify/state.py` | dedup memory and the digest queue | `tests/test_notify.py` |
| `flaketriage/notify/send.py` | webhook POST | `tests/test_notify.py` |
| `flaketriage/notify/sinks.py` | Slack, Teams, webhook, GitHub, and email payloads | `tests/test_notify.py` |
| `flaketriage/notify/config.py` | notify TOML | `tests/test_notify.py` |
| `flaketriage/notify/deliver.py` | dry-run and send | `tests/test_notify.py` |
| `flaketriage/commands/notify.py` | registers `notify` | `tests/test_notify.py` |
| `flaketriage/dashboard.py` | HTML model and template fill | `tests/test_dashboard.py` |
| `flaketriage/commands/dashboard.py` | registers `dashboard` | `tests/test_dashboard.py` |
| `flaketriage/model.py` | chat client and verdict checks | `tests/test_model.py` |
| `flaketriage/analyze.py` | `analyze` | `tests/test_analyze.py` |
| `flaketriage/evalcmd.py` | `eval` and `score` | `tests/test_eval.py`, `tests/test_evalcmd.py` |
| `flaketriage/commands/model.py` | registers `analyze` and `eval` | `tests/test_analyze.py`, `tests/test_eval.py` |
| `flaketriage/actionrun.py` | composite-action runner | `tests/test_action.py` |
| `flaketriage/resources/causes.json` | cause list | `tests/test_analyze.py`, `tests/test_paths.py` |
| `flaketriage/resources/classify.txt` | classify prompt | `tests/test_analyze.py` |
| `flaketriage/resources/dashboard.html.tmpl` | dashboard page | `tests/test_dashboard.py` |
| `flaketriage/resources/profiles/podman.toml` | default profile | `tests/test_profile.py`, `tests/test_signatures.py` |
| `flaketriage/resources/profiles/generic.toml` | generic profile | `tests/test_profile.py`, `tests/test_signatures.py` |
| `flaketriage/resources/podman.toml` | symlink to the podman profile | `tests/test_profile.py` |
| `flaketriage/resources/generic.toml` | symlink to the generic profile | `tests/test_profile.py` |

`action.yml` is the composite action `tests/test_action.py` reads.
`tests/test_hygiene.py` checks repository files (workflows, issue forms,
changelog, security policy) and does not exercise a library function.
`tests/test_pipeline.py` runs scan, extract, and corroborate against one
recorded history. `tests/__init__.py` marks the tests as a package so
`tests.fakegh` imports without a path hack.

## data flow

The workspace is `--data-dir`, then `FLAKETRIAGE_HOME`, then the current
directory. The corpus file is `data/corpus.json`.

1. `scan` (`ingest.scan`) lists completed runs through `gh.paginate`. A
   job that failed on an earlier attempt and passed on the final attempt
   is appended with `oracle` `rerun` and no `sig` key. Runs already stored
   at the current attempt count are skipped. `store.save_state` runs every
   25 new runs and in a `finally` once the workflow id has resolved.
2. `extract` (`extract.extract_all`) fetches each log that has no `sig`
   key yet. A real log stores `raw`, `sig`, and `context`. A gone, empty,
   or storage-error body stores `sig: null` and `no_log: true`. Saves
   follow the same checkpoint pattern, every 25 flakes.
3. `corroborate` reads rerun signatures that `classify` does not call
   `designed`, then stores the same signature from a failing run nobody
   re-ran as `oracle` `corroborated`. It sets `runs[id].corr` after the
   run's jobs have all been read.
4. `classify` and `match` have no command. `report`, `weekly`, `propose`,
   `export`, `quarantine`, `dashboard`, and the corroborate seed check
   call `classify` while they read. `report`, `propose`, and `quarantine`
   call `match` when issue lookup is left on. None of those calls write
   `bucket` back to the corpus. `classify_all` can write `bucket` and
   `why` in memory, and nothing in `cli.py` calls it.
5. `report` writes `reports/known-flakes.md` and
   `reports/known-flakes.json` from one `Report`. `weekly` writes
   `reports/weekly.md` from the same model, with an empty issue list.
   `propose` writes `reports/proposed-comments.md` and stops.
6. `trend`, `export`, `dashboard`, and `check` only read the corpus.
   `quarantine` reads it and writes the TOML path the user named.
   `policy` reads the corpus and a rule file and prints. `notify` reads
   both and, unless `--send` is passed, only prints. `--send` writes
   `data/notify-state.json`, `data/notify-pending.json`, and the file
   sinks.
   `analyze` reads evidence (the context block, or logs via
   `attemptdiff.attempt_evidence`) and stores a `model` object on the
   flake. `eval` reads `data/labels.json` and does not write the corpus.
7. `journal` reads the flake, downloads one artifact zip, and writes
   `data/journals/<job_id>.log`. `diff` reads both attempt logs and
   prints. Neither command edits the corpus.

A failed `gh` call raises `ApiError` after retries. `cli.main` prints it
and returns 1. Scan, extract, and corroborate have already saved the runs
or logs they finished. `analyze` saves verdicts it finished and leaves the
corpus untouched when the first call fails.

## tests and fixtures

`pytest` is configured in `pyproject.toml` (`testpaths = ["tests"]`,
coverage of `flaketriage` with a floor of 85). The autouse fixtures in
`tests/conftest.py` apply to every test.

| fixture | used by |
| --- | --- |
| `tests/fixtures/api/runs/` | `tests/test_pipeline.py` (workflows, runs, job lists, logs, `faults.json`) |
| `tests/fixtures/api/issues/flakes.json` | `tests/test_report.py`, `tests/test_propose.py` |
| `tests/fixtures/corpus/mini.json` | `tests/test_report.py`, `tests/test_propose.py` |
| `tests/fixtures/corpus/golden/known-flakes.md` | `tests/test_report.py` |
| `tests/fixtures/corpus/golden/known-flakes.json` | `tests/test_report.py` |
| `tests/fixtures/corpus/golden/weekly.md` | `tests/test_report.py` |
| `tests/fixtures/corpus/golden/proposed-comments.md` | `tests/test_propose.py` |
| `tests/fixtures/logs/` | `tests/test_signatures.py` (bats, ginkgo, go, jest, make, pytest, and the negative-test log) |
| `tests/fixtures/dashboard/golden.html` | `tests/test_dashboard.py` |
| `tests/fixtures/export/` | `tests/test_export.py` (`corpus.json`, `known.json`, `known.csv`, `known.junit.xml`, `known.sarif.json`) |
| `data/corpus.json` | `tests/test_types.py`, `tests/test_export.py` (the committed corpus still exports) |
| `data/labels.json` | the file `eval` reads from the workspace; the eval tests write their own copy under the temporary workspace |

`tests/test_ingest.py`, `tests/test_extract.py`, `tests/test_corroborate.py`,
`tests/test_gh.py`, `tests/test_artifacts.py`, `tests/test_quarantine.py`,
`tests/test_trend.py`, `tests/test_analyze.py`, and `tests/test_model.py`
build their inputs in the test and route GitHub through `tests/fakegh.py`
or a stub runner. `tests/test_action.py` parses `action.yml`,
`.github/workflows/action-smoke.yml`, and
`examples/workflows/flake-triage.yml` with `tests/workflow_yaml.py`.

## the fake gh client and the network guard

`tests/conftest.py` installs two autouse fixtures.

`workspace` clears any pinned data directory, sets `FLAKETRIAGE_HOME` to a
temporary directory, and clears the pin again after the test. A test
cannot write the checkout's `data/corpus.json` unless it opts into a path
of its own.

`_block_gh_and_network` replaces three functions:

- `subprocess.run` raises `AssertionError` when argv starts with `gh` or
  ends with `/gh`. Any other command is passed to the real `subprocess.run`.
- `urllib.request.urlopen` raises `AssertionError`.
- `socket.create_connection` raises `AssertionError`.

`tests/test_gh.py` (`test_real_gh_is_refused`) and `tests/test_model.py`
(`test_real_urlopen_is_refused`) call the real entry points with no fake
installed, and the guard fails the test.

`tests/fakegh.py` is the stand-in for a test that needs a GitHub body.
`install(monkeypatch, routes)` builds a `FakeGh` and replaces
`gh.subprocess.run` and `gh.time.sleep`. The sleep replacement records the
delay and returns, so a retry does not wait. Because `gh.subprocess` is
the same module the guard patched, `FakeGh.run` is what `gh` calls for the
rest of that test. `urlopen` and `create_connection` stay refused.

A route table maps a path, query string ignored, to a response:

- a dict or list is JSON, exit 0. Page 2 and later is `{}` or `[]`, which
  stops `gh.paginate`.
- a str is text, exit 0. bytes are returned as-is, exit 0.
- `None` is a 404. An int is that HTTP status, with a gh-shaped stderr line.
- a `Fail` is an arbitrary stderr and return code (a dropped connection).
- a `Steps` yields one response per request and then repeats the last.
- a callable is called with the full path and returns one of the above.

A callable or a `Steps` is not rewritten into an empty later page, so a
test that needs a real second page scripts it. An unknown path raises
`AssertionError` and does not use the network. `calls` is every argv,
`paths` is every API path, and `slept` is every delay.

The model client uses `urlopen`, so a test that wants a chat response
patches `urllib` itself (see `tests/test_model.py`). `fakegh` does not
speak HTTP.

## adding a command

The pattern is the one `flaketriage/commands/acquire.py` uses for `scan`.

1. Put the work in a module under `flaketriage/`. Read and write the
   corpus with `store.load_state` and `store.save_state`, so `--data-dir`
   and `FLAKETRIAGE_HOME` apply. Reach GitHub only through
   `flaketriage.gh`, so the retry and error types stay in one place.
2. Add `register(subparsers)` on a module under `flaketriage/commands/`,
   or extend the group that already owns that kind of command. The parser
   sets `func` to a callable that takes the namespace and returns an int.

```python
def register(subparsers: Any) -> None:
    scan = subparsers.add_parser(
        "scan",
        help="walk completed runs and record failed-then-passed jobs",
    )
    scan.add_argument("repo", help="owner/name")
    scan.add_argument("workflow", help="workflow file name, for example ci.yml")
    scan.add_argument("--limit", type=int, help="stop after this many new runs")
    scan.add_argument("--created", help="window YYYY-MM-DD..YYYY-MM-DD")
    scan.set_defaults(func=_scan)


def _scan(args: argparse.Namespace) -> int:
    ingest.scan(args.repo, args.workflow, limit=args.limit, created=args.created)
    return 0
```

3. Import that module in `flaketriage/cli.py` and call `register` inside
   `build_parser`. The call order is the order `flaketriage --help` prints.
   `commands/__init__.py` does not import the groups.
4. `cli.main` catches `gh.ApiError`, prints it, and returns 1. argparse
   usage errors return 2. Return an int from `func`. A `SystemExit` raised
   inside the command is not turned into that int. It ends the process.
5. Add a test module under `tests/`. The workspace and the network guard are
   already active. Call `tests.fakegh.install(monkeypatch, routes)` when
   the test needs a GitHub response. Assert on `fake.paths` if the test
   must show which URLs were requested.

`flaketriage --help` is the list in `docs/architecture.md`. After the
command is registered, these exit 0:

```
flaketriage --help
flaketriage scan -h
flaketriage extract -h
flaketriage corroborate -h
flaketriage check -h
flaketriage report -h
flaketriage weekly -h
flaketriage propose -h
flaketriage export -h
flaketriage quarantine -h
flaketriage quarantine check -h
flaketriage policy -h
flaketriage policy check -h
flaketriage policy explain -h
flaketriage notify -h
flaketriage analyze -h
flaketriage eval -h
flaketriage journal -h
flaketriage diff -h
flaketriage trend -h
flaketriage dashboard -h
flaketriage store -h
flaketriage serve -h
```

`flaketriage quarantine check -h` is the nested subcommand. The top-level
list has a single `quarantine` entry and a separate `check` entry for the
lookup command.
