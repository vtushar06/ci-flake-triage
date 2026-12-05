# quarantine

A quarantine hides a test that flakes often enough to block merges. The list
rots: the test is fixed, or it simply stops failing, and the skip stays in CI
forever. `flaketriage quarantine` writes a TOML file of signatures that clear
a rate threshold, each with an expiry date. `flaketriage quarantine check`
reads that file against the current corpus and exits 1 when a row has expired
or the signature has gone quiet, so the skip has to be removed on purpose.

The command does not edit a workflow, a skip file, or any other CI config.
Copy a row into the project's own skip list by hand, and delete it when check
fails.

## Suggest

```
flaketriage quarantine -o quarantine.toml
flaketriage quarantine --no-issues -o -
flaketriage quarantine --window 28 --min-count 5 --min-rate 0.005 --ttl 14
```

The corpus is the one the other commands read (`--data-dir`, then
`FLAKETRIAGE_HOME`, then the current directory).

A signature is suggested when all of these hold:

- it has a non-empty signature, and its bucket is `test` or `unknown`
  (the default). `designed` failures, including the tests-included make gate,
  and `infra` failures are left out. `--buckets test,unknown,infra` opts in.
- its count in the window is at least `--min-count` (default 5)
- its rate is at least `--min-rate` (default 0.005, which is 0.50 per 100 runs)
- it has not already gone quiet (see below)

The rate is confirmed flakes with that signature divided by dated workflow
runs in the window. It is not the test's own failure rate. The corpus does
not record how often the test ran, only how often a confirmed flake carried
this signature, so a test that only runs on one job looks rarer than it is.

With no window flags, the window is every dated run on or before the
observation horizon: the date of the newest extracted signature in the
corpus. Runs after that date are ones whose logs were not read. Counting
them would dilute every rate and hide flakes that are still the top of the
corpus. `--since`, `--until`, and `--window DAYS` override that. `--window`
matches `weekly`: dates from `END - DAYS` through `END`, inclusive, where
`END` is `--until` or `--today`. `--today` defaults to the current UTC date.

Signatures already gone quiet are omitted, even when the all-time rate is
high. Suggesting a skip for a test that stopped failing is the rot this
command exists to avoid.

At most `--limit` rows are written (default 20), highest rate first, then
higher count, then signature. `--limit 0` writes every row that passed.
`--ttl DAYS` (default 14) sets `expires` to `--today` plus that many days.
The expiry date itself is still valid; the day after it is not.

An existing output file is left untouched unless `--force` is passed.
`-o -` writes the TOML to stdout and the one-line summary to stderr.
Suggesting again does not merge with the previous file. That is how a list
is renewed: a new selection and a new expiry.

## Issues

By default each row is matched against the repo's open `flakes` issues, the
same matcher `report` uses. A match is a candidate. When the basis is name
similarity only, `issue_needs_check` is true. `--no-issues` skips the network
and writes no issue fields. A repo that is not `owner/name` still records
the issue number and omits `issue_url`.

## Check

```
flaketriage quarantine check quarantine.toml
flaketriage quarantine check quarantine.toml --quiet-days 30 --today 2026-12-04
```

Exit 0 when every row is inside its expiry and the signature is not quiet.
Exit 1 when any row is expired or quiet, or the file cannot be parsed.
Exit 2 on a usage error. An API failure while suggesting also exits 1, with
the error text and no traceback.

Suggest exits 1 when the window has no dated runs, `--window` is combined
with `--since`, the corpus is not valid JSON, the output path is a directory,
or the output file already exists and `--force` was not passed. A flag that
is not a date, an integer, or a known bucket name exits 2.

Check does not delete rows, rewrite the file, or decide that the rate has
fallen under the threshold. A row stands until it expires or goes quiet.
The `last_seen` stored in the file is not evidence; check re-reads the corpus.
A hand-edited date cannot keep a dead signature in the list, and a stale
`last_seen` cannot retire one that is still occurring.

This is not the weekly classification `flaketriage trend` prints. Trend calls
a signature gone-quiet when the latest week has no occurrences and the
previous week had at least its quiet minimum. A quarantine row stays until
the rule below says so, because a skip should outlast one quiet week and
should not be retired by a gap in which no signatures could be extracted.

A signature is quiet when either:

- the corpus has no extracted signatures at all, or this signature is not in
  the corpus (the skip names something there is no current evidence for), or
- its last occurrence is more than `quiet_days` before the observation
  horizon

The horizon is the newest extracted signature, not the wall clock. Logs that
aged out of retention must not mark every row quiet: a signature last seen
on the horizon is still active, even if that date was months ago. `quiet_days`
comes from the file (default 21 when the file omits it). `--quiet-days`
overrides the file for one run.

The report is one line per row, in file order, then the horizon and the
date check used:

```
quarantine.toml: 2 entries, 1 stale
OK      not ok |N| podman healthcheck  expires 2026-09-10, last seen 2026-08-27
QUIET   not ok |N| podman stop - basic test  last seen 2026-06-02 (more than 21 days before horizon 2026-08-27)
observation horizon: 2026-08-27 (a signature is quiet when its last occurrence is more than 21 days before this date)
today: 2026-08-27
```

`EXPIRED` means the expiry date has passed. `STALE` means both.

## File

`id` and `signature` are the same string. This corpus has no separate test
id; the normalised signature is the id (`|N|`, `<DUR>`, and the other masks
from extract). Check compares it exactly. A raw bats line with the original
numbers does not match the stored signature, and that row is reported as
not in the corpus.

`window_start` and `window_end` are the first and last dated runs that
entered the rate, after the window flags. `reason` states the count, the
run denominator, and the threshold that was applied. `jobs` is the sorted
set of job names the signature was seen on inside the window.

```toml
version = 1
generated = 2026-08-27
repo = "acme/widgets"
workflow = "ci.yml"
window_start = 2026-08-27
window_end = 2026-08-27
runs = 100
min_count = 5
min_rate = 0.005
ttl_days = 14
quiet_days = 21
limit = 20
buckets = ["test", "unknown"]

[[entry]]
id = "not ok |N| podman healthcheck"
signature = "not ok |N| podman healthcheck"
reason = "5 flakes in 100 runs from 2026-08-27 to 2026-08-27 (5.00 per 100 runs); threshold is 5 flakes and 0.50 per 100 runs"
bucket = "test"
count = 5
rate = 0.05
first_seen = 2026-08-27
last_seen = 2026-08-27
expires = 2026-09-10
jobs = ["linux"]
issue = 23871
issue_url = "https://github.com/acme/widgets/issues/23871"
issue_needs_check = false
```

A hand-written file only needs `version = 1` and, on each row, `signature`
(or `id`) and `expires`. Dates may be quoted. `id` and `signature` must
agree when both are set. Version 2 is rejected. Check fails closed on a
file that is not valid TOML or that gives a known field the wrong type.

## Flags

| flag | default | applies to |
|---|---|---|
| `-o`, `--output` | `quarantine.toml` | suggest |
| `--force` | off | suggest |
| `--since`, `--until` | horizon window | suggest |
| `--window DAYS` | unset | suggest |
| `--min-count` | 5 | suggest |
| `--min-rate` | 0.005 | suggest |
| `--ttl DAYS` | 14 | suggest |
| `--quiet-days DAYS` | 21, or the file's value on check | both |
| `--limit` | 20 (`0` = no cap) | suggest |
| `--buckets` | `test,unknown` | suggest |
| `--today DATE` | UTC today | both |
| `--no-issues` | off | suggest |
| `--policy FILE` | unset | both; see docs/policy.md |
| `--stats` | off | both |
| `--conservative` | off | suggest |
| `--rank` | `rate` | suggest |
| `--minutes` | 15 | suggest |
| `--no-retry` | off | suggest |
| `check FILE` | | check |

## Policy

`--policy FILE` selects rows with the rules in that file instead of
`--min-count` and `--min-rate`. A flag that is still passed replaces the
policy default for the run, not a value a rule set itself. `--since` and
`--until` cannot be combined with `--policy`. `check --policy` adds
`RELEASE` and `IGNORE` to the report when the policy says an otherwise OK
row should leave the list. The rule file, the precedence, and the rate
window are in `docs/policy.md`.

## intervals

`--stats` writes `rate_low`, `rate_high`, `score`, and `wasted_minutes` on
each row. The interval is Wilson's, on distinct runs that carried the
signature, which is the binomial version of the point rate in `rate`.
`score` is the recency-weighted lower posterior bound from
docs/statistics.md. `wasted_minutes` charges `--minutes` (default 15) per
failed job and, unless `--no-retry`, the same again for the passing retry.

`--conservative` drops a row whose Wilson lower bound is under `--min-rate`.
The point rate can clear a threshold that the interval does not. The
reason line says which bound was applied. `--rank score` or `--rank waste`
reorders the file; the default is still the point rate.

`check --stats` prints the current interval after the audit. It does not
change the exit code, and it does not read the bounds stored in the file.
