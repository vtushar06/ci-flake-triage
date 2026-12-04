# export

`flaketriage export` writes the known flake signatures in the corpus as JUnit, CSV, SARIF 2.1.0, or JSON. It reads the corpus with `store.load_state()` and does not call GitHub. Job URLs are assembled from the repo, run id, and job id already stored on each flake.

```
flaketriage export --format junit|csv|sarif|json [--since DATE] [-o FILE]
```

`--since` is a UTC day, `YYYY-MM-DD`, and it is inclusive. `-o FILE` writes that file (replaced atomically). `-o -` and a missing `-o` both write stdout. The data directory is the same one the other commands use: `--data-dir`, then `FLAKETRIAGE_HOME`, then the current directory.

Exit 0 when the file is written, including when the window is empty. Exit 2 when `--format` is missing or `--since` is not a real date. Exit 1 when a flake record is missing a date or an id, the corpus is not JSON, or the output directory does not exist. Messages go to stderr, so a pipe of the document stays a document. An empty corpus writes a valid empty document of the chosen format.

## which flakes

One record per signature, not per night it fired. Records with no signature (no log, or no framework marker) are left out and counted as `omitted_without_signature`. A signature that is only whitespace is treated the same way. The signature text is kept as stored, including any trailing space.

A missing `oracle` is the rerun oracle. That is the same default the rest of the tool uses for corpora written before the field existed. Any other oracle string is kept on the occurrence and is not added to the rerun or corroborated counts. `count` is every occurrence in the window.

Designed failures stay in the file, because the known-flakes report lists them, but they are not marked flaky. The tests-included gate fails on purpose.

Rows are ordered by count descending, then by signature ascending (Unicode code point order). Occurrences of one signature are oldest first, and run id, job id, and job name break ties as text. Ids are not parsed as integers: `job_id` 15 and `"15"` both become the string `15`, and `"20"` sorts before `"3"`. The last occurrence is the sample cited by CSV and SARIF.

Buckets come from `classify.classify(signature, raw)` using the raw text of the latest occurrence. The corpus is not modified.

## json

Version 1. `since` is null when the command was not given `--since`. `repo` and `workflow` are null when the corpus has none. Each signature carries `bucket`, `why`, the two oracle counts, the sorted job names, and every occurrence (`date`, `run_id`, `job_id`, `job`, `oracle`, `url`). `url` is empty when the corpus has no repo.

## csv

One header row, then one row per signature, UTF-8, LF line endings. Quoting is the usual CSV rule (quotes doubled, a field with a comma or a quote is quoted). Empty strings stand where JSON uses null. `jobs` is the job names joined with `"; "` in ordinal order. A job name that itself contains `"; "` cannot be split back apart; use JSON for the list.

Columns, in this order:

```
repo,workflow,since,signature,bucket,count,first_seen,last_seen,rerun_count,corroborated_count,jobs,sample_run_id,sample_job_id,sample_url
```

`sample_*` is the latest occurrence.

## junit

A single `testsuite` named `known-flakes`. Each signature is a `testcase` whose `name` is the signature and whose `classname` is `flaketriage.<bucket>`. `failures` and `errors` stay 0: these jobs passed on a later attempt. The timestamp is the UTC day at `00:00:00Z` and is the only field that changes from one run to the next.

Real flakes (every bucket other than `designed`) contain a `flakyFailure` element, and a property `flaky=true`. Designed failures contain `skipped` and `flaky=false`, with the occurrence list in `system-out`. Properties on every case, in order: `flaky`, `bucket`, `count`, `first_seen`, `last_seen`, `rerun_count`, `corroborated_count`, `jobs`, `sample_url`. The suite properties are `repo`, `workflow`, `since`, and `omitted_without_signature`.

Signature text is escaped. A control character XML 1.0 cannot carry is replaced with U+FFFD, so one bad log line does not make the file unreadable.

## sarif

SARIF 2.1.0 (`$schema` `https://json.schemastore.org/sarif-2.1.0.json`). One run, tool driver `flaketriage`. One rule and one result per signature.

The rule id is `flake/` plus the first 16 hex digits of SHA-256 over the UTF-8 signature. A collision inside one file is suffixed `-2`, `-3`, and so on. `partialFingerprints.signatureSha256` is the full 64 hex digits, so a consumer can match a signature without parsing the text. `fullDescription` is the whole signature. `shortDescription` is the same text collapsed to one line and cut at 120 characters. The result message is cut at 400.

| bucket | level | kind |
|---|---|---|
| test, unknown, and anything else | warning | review |
| infra | note | review |
| designed | none | informational |

The primary location is the latest occurrence. Its `uri` is the job URL, or `urn:flaketriage:<run id>:<job id>` when the corpus has no repo. Earlier occurrences are `relatedLocations`, oldest first, `id` starting at 1. `hostedViewerUri` is set when the sample URL is `https`. Result properties repeat the signature, the bucket, the counts, the jobs, and the sample URL. Run properties carry `repo`, `workflow`, `since`, and `omitted_without_signature`.

GitHub code scanning displays results that point at a file in the repository. These URIs point at the Actions job, which is the artifact that actually failed, so a code-scanning upload may list them without anchoring them to a line.
