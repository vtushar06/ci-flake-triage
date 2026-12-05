# test reports

Job-level reruns say a job failed and later passed. They do not say which test. `flaketriage tests` reads the reports CI already uploads and applies the same rule one level down: on one commit, the same test failed on an earlier attempt and passed on a later one.

The commit is the run. Attempts of one GitHub Actions run share it. A test that is missing from an attempt is not a pass, and a skip is not a pass. A pass followed by a failure, with no later pass, is listed separately as a rerun that got worse.

Dates are the run's `created_at`, or the `--date` you pass for a file on disk. The commands do not read the clock.

## commands

```
flaketriage tests ingest --path FILE --run ID --attempt N --date YYYY-MM-DD [--job NAME] [--sha SHA]
flaketriage tests ingest [--run ID]
flaketriage tests report [--since YYYY-MM-DD] [--until YYYY-MM-DD] [-o FILE]
flaketriage tests history --key KEY | --contains TEXT | --suite NAME
flaketriage tests parse FILE
```

`ingest` without `--path` reads the corpus and downloads test-report artifacts for every run whose attempt count is greater than one. `--run` limits that to one run. `--repo owner/name` is only needed when that run is not in the corpus. `--force` parses a source again. `--all-artifacts` downloads every artifact under the size cap; by default only names that look like test reports are fetched, and `journal-*.log` is left for `flaketriage journal`.

`report` writes `reports/flaky-tests.md` and `reports/flaky-tests.json`. `--stdout md` or `--stdout json` writes one of them to stdout instead. `--since` and `--until` are inclusive UTC days.

`history` prints every stored execution that matches. `--json` prints the same rows as JSON.

`parse` prints the normalised results and does not write the ledger.

Exit 0 when the command finished. Exit 1 when a download or a report failed. Exit 2 when a flag is wrong. A member that fails to parse is recorded, so the next ingest does not download it again; that first run still exits 1.

## formats

JUnit XML, including the shapes written by pytest, Maven Surefire, Gradle, Jest-junit, and CTest. `go test -json`. pytest-json-report (`--json-report`) and pytest's `--report-log` JSON lines.

Pytest's JUnit file and pytest's JSON report of the same test share a key when the classname and the `file` attribute agree, including when one path is absolute and the other is relative. Gradle's `method()` and Surefire's `method` share a `java:` key. Other producers are not joined to each other.

Surefire `<flakyFailure>` and `<flakyError>` are a pass that took more than one try inside that invocation. The failure text is kept. `<rerunFailure>` followed by `<failure>` is still a failure. A go or pytest rerun that fails and then passes inside one file is the same kind of intra-attempt flake. Those are listed on their own when no later attempt passed.

A package that fails `go test` before any test runs is stored as `go:<package>::__package__`. A later attempt whose package passes can then show that the compile error went away. A package failure that is only there because a test failed is not stored again.

## where the bytes live

`data/test-results/sources.json` is the index. Each source is a JSONL shard under `data/test-results/shards/`. This is not `data/corpus.json`, and it is local state: the directory is gitignored, the same way `data/journals/` is. Re-ingesting a source that is already in the index does nothing until `--force`.

Artifact bytes are not extracted onto disk. Member names are stored, not used as paths. A report is capped (64 MiB by default, `--max-bytes` on ingest). A DOCTYPE is rejected before it is parsed, so a crafted artifact cannot expand entities into a stored message. A `<!DOCTYPE` that appears later, inside a failure message, is text and is kept.

## pairing attempts

GitHub lists artifacts for the whole run. An artifact that carries `run_attempt` (on the artifact or on `workflow_run`) uses that. A one-attempt run owns every artifact. Otherwise the artifact's `created_at` is matched to the attempt whose jobs were running, with a grace period after the last job (`--grace-seconds`, default 600) for the upload. A name like `junit-attempt-2` is used only when the timestamp did not decide. Anything else is stored with attempt 0 and is not paired.

When the attempt has a single real job, or the artifact name is that job's name, the scope is `job:<name>`. Two attempts then pair even if the artifact was renamed. Otherwise the scope is the artifact name, and two uploads of the same name in one attempt are `#0` and `#1` in `created_at` order. A matrix that uploads `junit` from two jobs pairs `#0` with `#0` on the next attempt. The report shows the scope, so a wrong pairing is visible. Different jobs are not merged.

## messages

The report counts a failure message by a fingerprint: paths, addresses, durations, timestamps, and long hex strings are masked, and the assertion text is kept. The example in the report is the stored message, capped at 8 KiB. The markdown shows a shorter line.
