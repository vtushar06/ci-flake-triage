# policy

A policy file says when a signature should be quarantined, released,
ignored, or only reported. The rate rules replace the fixed thresholds on
`flaketriage quarantine` when `--policy` is passed. The file does not edit
a workflow. Copy a row out of the quarantine list by hand, the same way
`docs/quarantine.md` describes.

```
flaketriage policy explain policy.toml
flaketriage policy check policy.toml --today 2026-08-27
flaketriage policy explain policy.toml --quarantine quarantine.toml --json
flaketriage quarantine --policy policy.toml --no-issues -o quarantine.toml
flaketriage quarantine check quarantine.toml --policy policy.toml
```

`explain` exits 0 when the file and the corpus can be read. `check` prints
the same report and exits 1 when any subject was quarantined or released.
`ignore`, `notify`, and `hold` do not fail `check`. A usage error exits 2.
An invalid file exits 1 and names every field that is wrong, not only the
first one.

With no path, the command looks for `policy.toml` in the current directory
and then in the workspace (`--data-dir`, then `FLAKETRIAGE_HOME`, then the
current directory).

## What a rule matches

A subject is one job and one signature. The same signature on two jobs is
two decisions, so a linux override does not quarantine the windows job.

A rule matches when every constraint it sets matches:

- `jobs` — text globs. `*` matches any character, including a space. `linux*`
  matches `linux` and `linux / arm64`.
- `paths` — CODEOWNERS globs against the flake's `path`, `file`,
  `test_path`, or `paths`, plus any `[[bindings]]` entry that names this
  job or signature. A path rule does not match a flake that has no path.
- `signatures` — the same text globs as jobs, against the normalised
  signature.
- `buckets` — when the key is omitted, the rule inherits
  `defaults.buckets` (default `test` and `unknown`). Set the key to include
  `designed` or `infra`. The bucket comes from `classify`, not from a
  stored `bucket` field.

The most specific firing rule wins. Specificity is 8 for a signature
constraint, 4 for a path, 2 for a job, and 1 for an explicit bucket list.
A tie goes to the later rule. That is why `release-clean` is declared
after `rate-gate` in `examples/policy.toml`, and why a job-and-path rule
keeps a quarantine even when the general release also fires.

`action` is `quarantine`, `release`, `ignore`, or `notify`. When it is
omitted, `when = "rate"` means quarantine, `when = "clean"` means release,
and `when = "always"` means ignore. A rule that sets neither is a rate
quarantine.

`when = "rate"` fires when the count is at least `min_count` and the rate
is strictly above `min_rate`. Five flakes in 1000 runs is not above
`0.005`. The comparison is on the count, so a ratio that lands on the
threshold stays off the list.

`when = "clean"` fires when the signature is already on the quarantine
file passed with `--quarantine` (or to `quarantine check --policy`) and
the number of clean runs is at least `clean_runs`. A clean run is a dated
workflow run strictly after the signature's last occurrence on that job.
A run on the same day is not clean. Release does not fire for a signature
that was never listed: the rate window simply stops selecting it.

`when = "always"` fires whenever the scope matches. A field that the
chosen `when` does not use (`clean_runs` on a rate rule, a rate field on
a clean rule) is an error.

## The rate

The numerator is confirmed flakes of that signature on that job whose run
is inside the window. The denominator is dated workflow runs in the
window. The corpus does not record how often the test itself ran. A flake
whose run id is not in the corpus is counted when its date falls inside
the window's date span.

`window_runs` keeps the last N runs. `window_days` keeps runs on or after
`anchor - window_days`, through the anchor, inclusive. Zero for either
means no limit of that kind. `anchor = "horizon"` stops at the newest
extracted signature, so later runs whose logs were never read do not
dilute the rate and do not count as clean. `anchor = "today"` uses
`--today` (or the current UTC date) instead.

## Owners

`[owners] file` is a CODEOWNERS path, resolved next to the policy file and
then in the workspace. It is not looked up in the process's current
directory, so `--data-dir` does not silently read a checkout you did not
name. The last matching pattern wins, including a later `!pattern` that
clears the owners. `@user`, `@org/team`, and an email address are
accepted. Section headers are labels in the explanation. A missing file
is a note, unless `required = true`, which fails the command. Paths that
match nothing use `fallback`.

`[[bindings]]` attaches literal repository paths to a signature or a job
when the corpus has no path column. A binding needs a signature or a job.
`..` and absolute paths are rejected.

## Quarantine file

`quarantine --policy` writes one row per signature that won `quarantine`
on at least one job. The `reason` names the rule, the numbers, and the
owners. `expires` is `--today` plus the longest `ttl_days` among those
jobs. The header `min_count`, `min_rate`, `ttl_days`, and `buckets` are
the policy defaults (or the CLI flag, when one was passed). A flag
overrides the default, not a value the rule set itself. `--since` and
`--until` cannot be combined with `--policy`. `--window` sets
`defaults.window_days` for the run. `--no-issues` still skips the issue
query. The command still does not edit a workflow, and it still refuses
to replace an existing file without `--force`.

`quarantine check --policy` keeps the expiry and quiet results. A row that
would otherwise be OK is marked `RELEASE` or `IGNORE` when every job's
winning action says the signature should leave the list. One job that is
still quarantined keeps the row OK, because the file has one row per
signature.

## Flags

| flag | default | applies to |
|---|---|---|
| `FILE` | `policy.toml` | both |
| `--today DATE` | UTC today | both |
| `--quarantine FILE` | unset | both; required for release to fire |
| `--json` | off | both |
| `--policy FILE` on `quarantine` | unset | suggest and check |

## File

`version` must be 1. Unknown keys are errors. Rule names are short
identifiers and must be unique. `examples/policy.toml` is a complete file.

A hand-written rule only needs a name. The rest is inherited:

```toml
version = 1

[defaults]
min_count = 3
min_rate = 0.01
window_runs = 50

[[rules]]
name = "rate-gate"
```
