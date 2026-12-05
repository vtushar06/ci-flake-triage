# architecture

The modules and commands as they are in the tree. Field-level notes that
already have their own page stay there: `docs/profiles.md`,
`docs/gitlab.md`, `docs/store.md`, `docs/serve.md`,
`docs/trends.md`, `docs/export.md`, `docs/quarantine.md`,
`docs/policy.md`, `docs/notify.md`, `docs/dashboard.md`,
`docs/action.md`, `docs/evaluation.md`, `docs/tuning.md`, `docs/deploy.md`.

## short summary

A pipeline that turns CI retry history into a corpus of confirmed
flakes, classifies signatures from a profile, and writes reports a person
can read. GitHub Actions is the default provider and talks to GitHub
through the `gh` CLI. GitLab CI is the other provider: a retried job that
later passed, on the same pipeline, is the same confirmed flake. The
package has no function that creates or updates an issue, a comment, a
workflow, or a pipeline. `notify --send` can POST a rendered payload to an
incoming-webhook URL the operator named. The default is a dry run.

## objective

Reviewers are asked whether a failing test is a known flake, and the
answer is in the rerun history. A job that failed on one attempt and
passed on a later attempt of the same run failed on a commit that later
went green. This tool keeps that record, plus a second, weaker oracle for
the same signature in a run nobody re-ran.

## workspace

`flaketriage/paths.py` resolves the workspace. `flaketriage/cli.py` calls
`set_data_dir` when `--data-dir` is passed. Otherwise the directory is
`FLAKETRIAGE_HOME`, then the current directory.

| path under the workspace | module |
| --- | --- |
| `data/corpus.json` | `flaketriage/store.py` (`corpus_path`) |
| `data/labels.json` | `flaketriage/evalcmd.py` (`labels_path`) |
| `data/journals/<job_id>.log` | `flaketriage/artifacts.py` (`journals_dir`, created on fetch) |
| `reports/` | `flaketriage/report.py`, `flaketriage/commands/dashboard.py` |
| `flaketriage.toml` | `flaketriage/profile.py` |
| `profiles/<name>.toml` | `flaketriage/profile.py` |
| `causes.json`, `classify.txt` | `flaketriage/paths.py` `resource()` |
| `store.toml` | `flaketriage/storage/config.py` |

`flaketriage.toml` also selects the CI provider. `provider = "gitlab"` and
the `gitlab_url`, `gitlab_source`, and `gitlab_ref` keys are described in
`docs/gitlab.md` and `docs/profiles.md`. `store.toml` selects the sqlite
corpus; JSON stays the default. `docs/store.md` and `docs/serve.md` cover
that backend and the local browser.

`resource(name)` returns `<workspace>/<name>` when that file exists, and
the copy under `flaketriage/resources/` otherwise. The cause list and the
classify prompt use that override. Profiles use the resolver in
`flaketriage/profile.py`, described below.

`flaketriage/__init__.py` holds `__version__` (`0.2.0`).
`flaketriage/__main__.py` calls `flaketriage.cli.main`. The installed
command is the same function (`flaketriage.cli:main` in `pyproject.toml`).

## github client

`flaketriage/gh.py` is the only module that runs `gh`. The module-level
functions `api`, `api_text`, `api_bytes`, `paginate`, and `workflow_id`
delegate to one `GitHubClient`. A test can pass in the runner, the
sleeper, and the jitter draw. The defaults are `subprocess.run`,
`time.sleep`, and `random.random`, looked up on each call.

`classify_failure` turns stderr into one of four error types, all
subclasses of `ApiError` except the authentication case:

- `NotFound` — HTTP 404 or 410, or stderr that says "not found" or
  "gone". `api`, `api_text`, and `api_bytes` turn this into `None`.
- `Forbidden` — HTTP 403, or "resource not accessible", when the text is
  not a rate limit. Raised at once. The message names
  `PODMAN_READ_TOKEN` and says `GITHUB_TOKEN` cannot read logs in another
  repository.
- `RateLimited` — HTTP 429, or stderr that contains "rate limit".
  Retried.
- `TransientError` — any other `gh` failure, a 5xx, a dropped connection
  (`OSError`), or a body `api` cannot parse as JSON. Retried.
- Authentication (HTTP 401, "bad credentials", or "gh auth login") raises
  `SystemExit` with `gh is not authenticated: ...`. A missing `gh` binary
  raises `ApiError`.

`api` returns parsed JSON. It returns `None` when the resource is gone or
the body is empty. `api_text` returns `""` for an empty body and `None`
only when the log is gone. `api_bytes` is the same split for an artifact
zip. Callers decide whether an empty log is a missing log; that test is
`extract.log_unavailable`.

The client tries `DEFAULT_TRIES` (3) times. `backoff` waits
`BACKOFF_BASE` (5 seconds) on the first retry, then an exponential that
stops at `BACKOFF_CAP` (60 seconds), with equal jitter after the first
retry. The attempt argument is 0 on the first retry. A caller that passes
`tries` below 1 gets `ValueError`.

`paginate` appends `per_page=100&page=N` and yields the list under the
given key until that list is empty. `workflow_id(repo, wf_file)` returns
the Actions id of the workflow whose `path` ends with `/` + `wf_file`, or
raises `SystemExit` when no workflow matches.

`flaketriage/cli.py` catches `ApiError`, prints the message on stdout, and
returns 1. It catches `StoreError` from the corpus backend and prints that
message on stderr, also exiting 1. It does not print a traceback for either
case.

## corpus

`flaketriage/types.py` is the shape of `data/corpus.json`: `Corpus`,
`RunRecord`, `Flake`, and `ModelVerdict`. Schema 2 stores `job_id` as a
string. A v1 file used an int on rerun records and a string on
corroborated ones. Callers compare ids with `str()`.

`flaketriage/store.py` loads and saves that file.

- `SCHEMA` is 2. The oracle strings are `rerun` and `corroborated`.
- A missing file loads as an empty corpus and is not created.
- `migrate` rewrites job ids and run ids to strings, defaults a missing
  oracle to `rerun`, and folds two records with the same `(run_id,
  job_id)` into one. The rerun oracle wins. The record that already has a
  signature supplies it. `confirmed_in_runs` is dropped on a rerun
  record. `no_log` is dropped when a signature is present. Extra keys on
  the corpus are kept. `migrate(migrate(s))` equals `migrate(s)`.
- Key order is part of the file: state keys `schema`, `repo`,
  `workflow`, `provider`, `endpoint`, `source`, `ref`, `runs`, `flakes`;
  run keys `attempts`, `created`, `corr`, `updated`; flake keys `run_id`,
  `job_id`, `job`, `date`, `oracle`, `raw`, `sig`, `context`, `no_log`,
  `confirmed_in_runs`, `bucket`, `why`, `model`, `web_url`.
  Keys outside that list are appended in sorted order. A corpus that does
  not have the provider fields keeps those keys out of the file.
- `save_state` migrates, then `json.dumps(..., indent=1,
  ensure_ascii=False)`. Saving twice writes the same bytes.
- The write is atomic. A temporary file is created in the same directory,
  flushed, `fsync`ed, and `os.replace`d into place. The directory is then
  `fsync`ed. A crash mid-write leaves the previous corpus.

`upgrade_to_rerun` is what `ingest.scan` calls when a corroborated job is
later re-run to green: the oracle becomes `rerun`, and the signature
already stored stays.

## profiles, signatures, and classify

`flaketriage/profile.py` loads a TOML profile. `flaketriage.toml` in the
workspace names it (`profile = "podman"`). A missing selector file means
`podman`. The name has to match `[A-Za-z0-9][A-Za-z0-9_-]*`. The selector
may also set `provider`, `gitlab_url`, `gitlab_source`, and `gitlab_ref`.
A store setting in that file is still rejected.

Resolution order for `<name>`: `<workspace>/profiles/<name>.toml`, then
`flaketriage/resources/profiles/<name>.toml`, then
`flaketriage/resources/<name>.toml`. The last two shipped files are
symlinks to the copies under `profiles/`, because package data is
`resources/*` and a wheel does not include the nested directory. Shipped
names are `podman`, `generic`, and `gitlab`. A bad file raises `ProfileError`, a
`SystemExit`, with one line that starts with the file path.

A profile holds `issue_label`, `stopwords`, `markers`, `infra_lines`,
`masks`, `rules`, and optional `query_strips`. Buckets a rule may name
are `test`, `designed`, `infra`, `no-log`, and `unknown`. The compiled
profile is cached on the selector bytes, the path, and the file bytes.
`docs/profiles.md` is the schema.

`flaketriage/signatures.py` is the one search `extract` and `corroborate`
share. `find_failure` tries the profile's markers, then its
`infra_lines`, and returns the first pattern that matches. An empty match
is skipped. No match returns `""`. `normalise` applies the profile masks
in order, then the shared masks, in this order: UUID, hex pointer,
`goroutine N`, timestamp, duration (`ms` / `us` / `ns`), a 12-to-64 digit
hex hash, a make target (`make: *** [TARGET]`), an IPv4 address, and a
port that sits on the `<IP>` token. Replacements are literal.
`docs/profiles.md` records which of those masks have to stay in the
podman profile so they run first.

`flaketriage/classify.py` maps a signature to `(bucket, why)`:

- `sig is None` is `no-log` / `no retrievable log`.
- an empty signature and raw text is `unknown` / `no framework marker
  matched`.
- the first profile rule whose pattern matches supplies its bucket and
  `why`.
- anything left is `unknown` / `no rule matched`.

`classify_all` writes `bucket` and `why` onto each flake in memory. No
command calls it. `report`, `export`, `quarantine`, `dashboard`, and the
corroborate seed check call `classify` when they read.

## scan, extract, and corroborate

The command group is `flaketriage/commands/acquire.py`.

`scan` is `flaketriage/ingest.py` `scan(repo, workflow, limit, created)`.
It refuses a corpus whose `repo` is already a different repository. It
resolves the workflow id before it changes state. It lists completed runs
of that workflow, newest first, and skips a run already stored at an
equal or higher `run_attempt`. For `run_attempt > 1` it records a job that
failed on an earlier attempt and whose conclusion on the final attempt is
`success`. A job whose lowercased name starts with `total ` is skipped.
Each new flake is `oracle` `rerun`, with `run_id`, `job_id`, `job`, and
`date` (the first ten characters of `created_at`). A job already in the
corpus is left in place; a corroborated one is passed through
`upgrade_to_rerun`. The run record stores `attempts` and `created`. State
is saved every 25 new runs, and again in a `finally` after the workflow
id has resolved, so a request that keeps failing keeps the runs already
finished and the command exits 1 via `ApiError`. `--limit` stops after
that many new runs. `--created` is appended as the API `created` query.
The module docstring records that one listing is capped at about 1000
results, which is why a longer history is several `--created` windows.
Run ids are the key, so overlapping windows do not double-count.

GitLab is the other provider, selected with `--provider gitlab` or
`provider = "gitlab"` in `flaketriage.toml`. A pipeline is a run. Jobs are
read with `include_retried=true` and grouped by name. A chain whose latest
job succeeded and an earlier job failed is the same rerun-confirmed flake.
The attempt count stored on the run is the longest chain, and `updated_at`
is stored so a later scan does not fetch jobs for a pipeline that has not
changed. The client is `flaketriage/providers/gitlab/` and uses `urllib`.
It only sends GET. `docs/gitlab.md` is the walkthrough.

`extract` is `flaketriage/extract.py`. It fetches
`repos/<repo>/actions/jobs/<job_id>/logs` for every flake that has no
`sig` key yet. `log_unavailable` is true for `None`, an empty or
whitespace body, an XML page whose code is `BlobNotFound`,
`ResourceNotFound`, or `ContainerNotFound`, and a first line that is
`BlobNotFound` or `The specified blob does not exist`. Those flakes get
`sig` `None` and `no_log` true. A real log stores `raw` (the failure line,
capped at 300 characters), `sig` (`normalise` of that line, or `""` when
no marker matched), and `context` when there was a raw line. The context
is the failure line, 8 lines before it, and 12 lines after it, with the
Actions timestamp prefix stripped at `Z `, capped at 2000 characters. Progress is saved
every 25 flakes and in a `finally`. `--retry-no-log` drops `no_log` and
`sig` on flakes that have the marker, then `extract_all` fetches them
again.

`corroborate` is `flaketriage/corroborate.py`. It exits with `no corpus
yet - run scan first` when `repo` is missing. Seeds are signatures whose
oracle is `rerun`, which have a non-empty `sig`, and which `classify` does
not call `designed`. The count is distinct runs. `--min-runs` (default 1)
drops seeds below that count. It then walks completed runs with
`run_attempt == 1` and conclusion `failure` that do not already have
`runs[id].corr`. Failed jobs whose lowercased name starts with `total `
are skipped, as are jobs already in the corpus. A log that is gone or
unavailable is counted and not stored. A signature that is in the seed
set is stored with `oracle` `corroborated`, `raw` (the failure line capped
at 300 characters), `sig`, and `confirmed_in_runs`. The run is marked `corr` only after every job on it
has been read. Progress is saved every 10 runs and in a `finally`. A
corroborated flake is never itself a seed. `summary` counts flakes per
oracle and is not a command.

## journal and the attempt diff

The command group is `flaketriage/commands/forensics.py`. Both commands
take a `job_id` and exit 1 when the library function returns `None`.

`journal` is `flaketriage/artifacts.py` `fetch`. The job has to be in the
corpus. `_artifact_names` takes the job name before ` / `, replaces spaces
with `-`, and looks for `journal-<base>.log` and `<base>.logs`. The job
`sys local rootless debian-sid / lima` therefore looks for
`journal-sys-local-rootless-debian-sid.log` and
`sys-local-rootless-debian-sid.logs`. Among artifacts of those names on
the run, the earliest `created_at` is the one that is downloaded. An
expired artifact is reported and not written. The zip is read with
`api_bytes`. `pick_zip_member` chooses the member whose basename is the
artifact name or one of the wanted names, ignoring directory entries. The
bytes go to `data/journals/<job_id>.log`.

`diff` is `flaketriage/attemptdiff.py`. `logs_for` fetches the failing job
log and the same job name on the run's final attempt. `None` means that
log is gone. Any other GitHub failure raises. `render` prints nothing
when either log is missing. `diff` normalises both logs, drops blank
lines, and keeps lines that appear only in the failing log. Candidate
lines come from a window around the first line matching `MARKER`
(`not ok <digits>`, `#| FAIL:`, `[FAIL]`, or `make: *** `), 400 lines
before it and 10 after, when such a line exists. Lines matching `NOISE`
(runner and VM setup chatter, compiled in this module) are dropped, as
are lines whose characters are only uppercase letters, digits, and
`<>_ :.-`. At most 40 lines are returned, from the end of that list. `attempt_evidence` joins those lines for the
model, and returns `None` when the pair is gone or the diff is empty.

`MARKER` and `NOISE` are regular expressions in `attemptdiff.py`. They
are not profile keys.

## match and check

`flaketriage/match.py` links signatures to open issues. `fetch_issues`
pages `repos/<repo>/issues?state=open&labels=<label>`. The label is the
profile's `issue_label` unless the caller passes one. Pull requests are
skipped. `match` tokenises on `[a-z0-9_]{3,}` after lowercasing and drops
the profile stopwords. The score is 2 when the text after the first colon
of the signature is longer than 20 characters and appears in the issue
body, plus the symmetric title overlap, plus 0.3 times the share of
signature tokens that also appear in the body. Rows at or above 0.3 are
kept, sorted by signature count. `basis` is `error string appears in
issue body` or `name similarity only`. `needs_human` is true for the
second basis. The module comment records that a confirmed name match
scored 0.30, which is why the cutoff is 0.3, and that name matches are
candidates.

`check` is `flaketriage/commands/lookup.py` and `flaketriage/check.py`.
The positional words are joined into one query. With no flakes it prints
`no corpus yet - run scan first` and returns 1. Otherwise it lowercases
the query and each signature, applies the profile `query_strips`, and
keeps letters and digits. An exact normalised match scores 1, a query
that appears as a run of whole words inside the signature scores 0.9
(`pod` is not inside `podman`), and a word overlap scores up to 0.8. Rows
below 0.55 are dropped. The top signatures are printed with the count, the
date window (left out when no record has a date), and up to four job
names. `--limit N` sets how many, default 5. A score below 0.9 is labelled
a partial name match. No hit still returns 0, with a line that a missing
record means this corpus has not seen the name.

`--json` prints the same lookup as JSON instead of text:
`{"query", "runs", "matches": [{"signature", "count", "first_seen",
"last_seen", "jobs", "partial"}]}`. `first_seen` and `last_seen` are null
when no record has a date, `jobs` lists every job, and `partial` is true
for a score below 0.9. With no corpus it still prints the one text line
and returns 1. `check.lookup()` returns that same data to Python callers.

## reports and propose

The command group is `flaketriage/commands/reports.py`. The model is
`flaketriage/report.py`. `build_report` does not fetch, write, or modify
the corpus. It groups flakes by `sig`, calls `classify`, and calls
`match` when an issue list was passed in.

`Report` carries the repo, the UTC day, run counts, the rerun and
corroborated totals, a no-log count, a no-marker count, and buckets in
this order: `test`, `designed`, `infra`, `unknown`, `no-log`. Empty
buckets are omitted. Rows inside a bucket are ordered by count, then
signature. Each `Row` keeps both oracle counts, the date window, job
names with the ` / ` suffix removed, an `IssueRef` when the matcher had a
hit, a `ModelNote` (cause and confidence) from the first flake in the
group that has a `model.cause`, and occurrences newest first.
`_families` groups signatures whose `difflib` ratio is at least 0.90 and
whose lengths are within 10 percent. A family is stored on the bucket and
rendered as a suggestion. The counts in the table stay per signature.

`render_markdown` writes `reports/known-flakes.md`: a header, the two
oracle definitions, the issue-match caveat, one table per bucket, up to
ten model suggestions, the families, and up to four links for the top
signature. `_quality_warning` adds a warning when flakes with no log are
a majority of the set (`no_log * 2 > total`). `render_json` writes the
same model as `reports/known-flakes.json` with `"version": 1`.
`render_weekly` keeps occurrences whose date is on or after seven days
before `today`, and writes `reports/weekly.md`. The headline counts
rerun-confirmed, corroborated, and how many of those flakes are in the
no-log bucket. The no-log count is inside the oracle totals. The same
majority warning is applied to that week's counts.

`full_report` loads state, fetches issues unless the caller passed
`with_issues` false (`report --no-issues`), and writes both files. With
no runs it prints `no state yet - run scan first` and writes nothing. The
command still returns 0. `weekly` builds a report with an empty issue
list and always writes `weekly.md`. `write_output` creates `reports/` and
writes the file as UTF-8. It does not use the corpus `fsync` replace.

`propose` is `flaketriage/propose.py`. `proposals` fetches issues when
the corpus has a repo, builds the report, and writes
`reports/proposed-comments.md`. `build_drafts` skips the `designed` and
`no-log` buckets, skips rows with no signature or no issue, and groups
the rest by issue number. A group whose rerun plus corroborated count is
below 3 is omitted. That minimum is the function default; the command
does not expose a flag. Each draft keeps the two counts apart, the basis,
and up to three occurrence URLs. A signature that contains a code fence is
rewritten so the fence stays closed, newlines are flattened, and the line
is capped at 120 characters. The file says the drafts have not been
posted. There is no post function in this module.

## trend

`flaketriage/trend.py` classifies signatures across rolling UTC windows.
`flaketriage/commands/trend.py` parses flags, calls `store.load_state`,
and prints. It does not call GitHub. `commands/trend.py` also defines
`main` for tests; the installed command is `flaketriage trend`.

Windows are inclusive blocks of `--window` days (default 7). `--history`
(default 4, minimum 2) of them end on `--today` (default the current UTC
date), oldest first. A flake's date is the stored `YYYY-MM-DD`. One
record is one occurrence. Both oracles count. Blank signatures, unparsed
dates, and bad records are counted under `ignored` and left out of the
classes. Buckets are not applied.

`_status_for` decides, in this order:

- `new` — `first_seen` falls in the latest window and the latest count is
  at least `--new-min` (default 1). A first appearance below that minimum
  is omitted.
- `gone-quiet` — nothing in the latest window, and the previous window
  has at least `--quiet-min` (default 2). A quieter disappearance is
  omitted.
- `rising` — the latest count is at least `--rise-min` (default 3),
  strictly above the previous window, and either the previous window is
  empty or the latest count is at least `--rise-ratio` (default 2) times
  the previous count.
- `steady` — any other signature that still occurs in the latest window.

Text output is the default. `--json` prints `render_json`. A bad window
or date prints `trend: ...` to stderr and exits 2. The comparisons are
also written up in `docs/trends.md`.

## export

`flaketriage/export.py` groups the corpus into one row per signature.
`flaketriage/commands/export.py` is the command. It reads
`store.load_state` and does not call GitHub. `--format` is required and
is one of `junit`, `csv`, `sarif`, `json` (`FORMATS`). `--since` is an
inclusive `YYYY-MM-DD`. `-o` writes a file, replaced via a temporary file
in the same directory and `os.replace`. A missing parent directory is an
error. `-o -` and a missing `-o` write stdout.

Records with no signature are counted as `omitted_without_signature` and
left out. Designed failures stay in the file and are not marked flaky.
A missing oracle is `rerun`. Exit 2 is a bad `--format` or `--since`.
Exit 1 is a corpus record, invalid JSON, or an output path. `docs/export.md`
is the per-format field list.

## quarantine

`flaketriage/quarantine.py` builds and audits an expiring TOML list.
`flaketriage/commands/quarantine.py` is the command. It writes a file. It
does not edit a workflow.

`build` keeps signatures whose `classify` bucket is in the requested set
(default `test` and `unknown`), whose count in the window is at least
`--min-count` (default 5), and whose rate is at least `--min-rate`
(default 0.005). The rate is confirmed flakes with that signature divided
by dated workflow runs in the window. `--ttl` (default 14) sets `expires`
from `--today` or the current UTC date. `--limit` (default 20) caps the
list. `--quiet-days` defaults to 21. With no window flags the window
stops at the newest extracted signature, so later runs whose logs were
never read do not dilute the rate. `--since`, `--until`, and `--window`
select the window. `--no-issues` skips `match.fetch_issues`. A linked
issue, when one matches, is stored on the entry. The default output is
`quarantine.toml`. An existing file is left in place unless `--force` is
passed. `-o -` writes the TOML to stdout and the summary to stderr. The
write uses a temporary file, `fsync`, and `os.replace`.

`quarantine check FILE` parses the TOML and calls `audit`. A row is stale
when today is after `expires` (the expiry date itself still passes), or
when `gone_quiet` is true. Quiet means the signature is absent from the
corpus, the corpus has no extracted signature, or the signature's last
seen date is more than `quiet_days` before the newest extracted signature.
The command prints a report and returns 1 when any row is stale.
`docs/quarantine.md` is the file format.

`flaketriage/policy.py` loads a rule file and decides, per job and
signature, whether to quarantine, release, ignore, or only notify.
`flaketriage/commands/policy.py` registers `policy check` and
`policy explain`. `quarantine --policy` builds the TOML list from the
decisions whose action is quarantine. `quarantine check --policy` marks a
row RELEASE or IGNORE when the policy says it should leave the list.
Expiry and quiet are unchanged. `docs/policy.md` is the rule file.

`flaketriage/notify/` renders those decisions. Webhook payloads are built
for a dry run and POSTed only when `notify --send` is passed. The GitHub
sink writes markdown. The email sink writes an `.eml` file. Dedup state
and a pending digest live under the workspace as
`data/notify-state.json` and `data/notify-pending.json`.
`docs/notify.md` is the config.

## dashboard

`flaketriage/dashboard.py` builds a `DashboardModel` from the local
corpus and fills `flaketriage/resources/dashboard.html.tmpl`.
`flaketriage/commands/dashboard.py` writes the page. The default path is
`reports/dashboard.html`. `-o` selects another file. A path that is an
existing directory exits 1. The parent directory is created. The write is
`Path.write_text`.

The model counts completed runs, runs with `attempts` greater than 1,
flakes, flakes with a signature, distinct signatures, rerun-confirmed,
and corroborated. A missing oracle counts as rerun. Any other oracle
string is an "Other oracle" stat and still counts as a flake. A flake
with no `sig` key is the bucket `pending` (label "not extracted yet"),
and that bucket is added only when such a flake exists. `sig` `None` is
`no-log`. The other buckets come from `classify`. The five classify
buckets are listed even when their counts are zero. The daily series is
one point per calendar day from the earliest usable run or flake date
through the latest, including zeros. The page embeds its stylesheet, an
inline sparkline SVG, and a script that re-sorts the signature table.
Log text is escaped. The template's content-security policy is
`default-src 'none'`, with inline style and script allowed. The page
loads nothing from the network and does not query issues.
`docs/dashboard.md` walks the sections.

## model, analyze, and eval

`flaketriage/model.py` is an OpenAI-compatible chat client in the
standard library. Settings are read on each call: `FLAKETRIAGE_MODEL_URL`
(default `http://localhost:11434/v1`), `FLAKETRIAGE_MODEL` (default
`qwen2.5:3b`), and `FLAKETRIAGE_MODEL_KEY` (empty unless a hosted
endpoint needs it). `chat` POSTs to `<url>/chat/completions` with
`temperature` 0 and `response_format` `json_object`, timeout 120 seconds.
`ensure_available` GETs the base URL with a 5-second timeout. An HTTP
response, including a 404, means the endpoint is up. A connection failure
raises `ModelUnavailable` with the text `model unavailable: ...`.

`parse_verdict` keeps a cause that is in the cause list and a confidence
of `high`, `medium`, or `low`. Anything else becomes
`cause=unknown`, `confidence=low`, with a `note` of `unparseable`,
`invalid label`, or `invalid confidence`. `verify_deciding_line` turns a
non-unknown cause into unknown when `deciding_line` is empty or is not a
substring of the evidence (`missing deciding_line`,
`deciding_line not found in evidence`). An unknown may omit the quote.

`flaketriage/analyze.py` sends pre-extracted evidence. The cause list is
`resource("causes.json")` and the prompt is `resource("classify.txt")`,
with `{causes}` and `{evidence}` filled in. `select_evidence`:

- `context` uses the stored context block and does not call GitHub.
- `diff` uses `attempt_evidence` and does not fall back.
- `auto` uses a non-empty attempt diff, otherwise the context block.

The verdict is stored on the flake under `model`, with the model name and
`evidence` of `context` or `diff`. The report bucket still comes from
`classify`. Flakes that already have `model` are skipped. `min_count`
defaults to 1 and is not a CLI flag. The corpus is saved every 10
verdicts and at the end. Verdicts finished before an error are saved. A
failure before the first verdict does not rewrite the corpus. When
`--evidence` is not `context`, `ensure_available` runs before any GitHub
call.

`flaketriage/evalcmd.py` scores the model against `data/labels.json`, a
map of signature to cause under the key `labels`. `score` is pure: it
takes `(want, got)` pairs and returns agreement (including unknown matched
to unknown), coverage (predictions other than unknown),
accuracy-given-attempted, per-class precision and recall, and the
confusion pairs. `collect` asks the model once per labelled signature
that has a stored context, using the same evidence modes. The command
default is `context`. `--json` prints the same result as JSON. A missing
label file prints `no data/labels.json yet - label some signatures first`
and the command returns 0. `docs/evaluation.md` defines the rates.
`docs/tuning.md` is the prompt and cause-list loop.

The command group is `flaketriage/commands/model.py`. `ModelUnavailable`
prints the message and returns 1.

## action

`action.yml` is a composite action. `flaketriage/actionrun.py` is the
program its last step runs (`python -P -m flaketriage.actionrun`).

Inputs are `repo` (default the calling repository), `workflow` (default
`ci.yml`), `token` (default the calling workflow token, exported only as
`GH_TOKEN`), `data-dir` (default the calling workspace), and `commands`.
The default command list is `scan`, `extract`, `report`, `weekly`,
`propose`, one per line. Blank lines and lines that start with `#` are
ignored. Each remaining line is split with `shlex` and run as
`python -P -m flaketriage --data-dir <data-dir> <line>`. A line that
repeats `--data-dir` raises `ActionUsageError`. A `scan` line with no
repository receives the `repo` and `workflow` inputs. A `scan` line that
already has both keeps them. The value flags recognised on a scan line
are `--limit` and `--created`. `repo` has to look like `owner/name`.
`workflow` has to be a file name ending in `.yml` or `.yaml`, with no
slash and no `..`.

A usage error prints `flaketriage action: ...` and exits 2. A command
that exits non-zero stops the list and that status is returned. The
output `reports-dir` is `<data-dir>/reports`, written to `GITHUB_OUTPUT`
when that variable is set. The install step pip-installs
`github.action_path`. Python in the action is 3.12.
`docs/action.md` is the input list. The daily job that runs this
repository against podman is `.github/workflows/triage.yml`, described in
`docs/deploy.md`.

## commands

`flaketriage --help` lists these commands, in this order, and no others:

- `scan` — walk completed runs and record failed-then-passed jobs
- `extract` — fetch failing logs and take the failure line
- `corroborate` — find known signatures in runs nobody re-ran
- `check` — is this test name a known flake?
- `report` — write reports/known-flakes.md and known-flakes.json
- `weekly` — write reports/weekly.md for the last 7 UTC days
- `propose` — draft issue comments, skip designed failures, never post
- `export` — write known flakes as JUnit, CSV, SARIF, or JSON
- `quarantine` — suggest an expiring quarantine list, or audit one
- `policy` — evaluate quarantine rules from a TOML file
- `notify` — render flake notifications; dry-run unless --send
- `analyze` — ask the model about pre-extracted evidence
- `eval` — measure the model against hand labels
- `journal` — fetch the earliest journal artifact; an expired one is not saved
- `diff` — lines only in the failing attempt
- `trend` — flag new, rising, and gone-quiet signatures
- `dashboard` — write a self-contained HTML report of the corpus
- `store` — migrate, export, check, or vacuum the corpus
- `serve` — serve the corpus in a browser and as JSON

`--data-dir DIR` and the provider flags (`--provider`, `--gitlab-url`,
`--gitlab-source`, `--gitlab-ref`) are options of the top-level parser.
They are accepted before the command name. The provider flags are also
accepted after it. `--version` and `-h` exit 0. A usage error exits 2.
An `ApiError` exits 1 with the message on stdout. A `StoreError` exits 1
with the message on stderr. A `SystemExit` raised by
a command (a bad profile, a missing workflow, `corroborate` with no
corpus) is not caught in `main`. Python prints that message to stderr and
exits 1 when the exit code is a string.

`quarantine` registers a nested `check` subcommand
(`flaketriage quarantine check FILE`). That name does not appear in the
list above. `flaketriage check` is the lookup command.

Registration order in `flaketriage/cli.py` is `commands/acquire.py`,
`commands/lookup.py`, `commands/reports.py`, `commands/export.py`,
`commands/quarantine.py`, `commands/policy.py`, `commands/notify.py`,
`commands/model.py`, `commands/forensics.py`,
`commands/trend.py`, `commands/stats.py`, `commands/dashboard.py`,
`commands/store.py`, `commands/serve.py`.
`flaketriage/commands/__init__.py` does not register commands.

These help lines exit 0:

```
flaketriage --help
flaketriage --version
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
flaketriage stats -h
flaketriage dashboard -h
flaketriage store -h
flaketriage serve -h
```

## what is built

Each module named on this page is in the package, and each command in the
list above is registered.

Shipped and covered by the test suite: the GitHub client and its error
types, the GitLab provider, the schema-2 corpus and its atomic write, the
sqlite backend, the local browser, workspace resolution,
profiles, signatures, classify, scan, extract, corroborate, journal, the
attempt diff, match, check, the report model and its markdown, JSON, and
weekly renderers, propose, trend, flake-rate statistics, export,
quarantine, the policy engine, notify, the dashboard, the model client,
analyze, eval, and the composite action.

`classify_all` is a library function. There is no `classify` command and
no `match` command. Issue text is fetched by `report`, `propose`, and
`quarantine` when they are allowed to, and the result is a candidate on
the report or the draft.

Two details stay outside the profile. `flaketriage/profile.py` says they
remain in the code until a follow-up, and `docs/profiles.md` names them:

- Journal artifact names, built in `flaketriage/artifacts.py`
  `_artifact_names`. The job `sys local rootless debian-sid / lima`
  looks for `journal-sys-local-rootless-debian-sid.log` and
  `sys-local-rootless-debian-sid.logs`.
- The aggregate-job prefix `total `. `flaketriage/ingest.py` and
  `flaketriage/corroborate.py` skip a job whose lowercased name starts
  with that prefix, so a gate job is not stored as its own flake.

Moving either into a profile is the follow-up those two files already
record.