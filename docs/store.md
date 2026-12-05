# corpus store

The corpus is schema 2: job ids are strings, every flake names its oracle,
and a job that was both corroborated and re-run is one record. Two backends
hold that document.

- `data/corpus.json` is the default. `load_state` and `save_state` read and
  write it, and a missing file is an empty corpus.
- `data/corpus.sqlite` is opt-in. The same two functions use it when the
  backend says so, so `scan`, `extract`, `corroborate`, `report`, `trend`,
  and `quarantine` do not change.

`flaketriage.toml` names the profile and the CI provider. A store setting
there is rejected as an unknown key, so the backend is `store.toml` in the
workspace root:

```toml
backend = "sqlite"
path = "data/corpus.sqlite"   # optional; this is the default
```

`FLAKETRIAGE_STORE=sqlite` overrides the file. `FLAKETRIAGE_STORE_PATH`
overrides `path`. A relative path is resolved from the workspace
(`--data-dir`, then `FLAKETRIAGE_HOME`, then the current directory). The
names are `json` and `sqlite`, lowercase.

Switching the file on does not copy the corpus. Run `store migrate` once.
Until that import, `store check` fails while `data/corpus.json` still has
rows and the database does not.

## commands

```
flaketriage store migrate
flaketriage store migrate --from json --to sqlite
flaketriage store migrate --from sqlite --to json --replace
flaketriage store export -o data/corpus.json
flaketriage store vacuum
flaketriage store check
flaketriage store check --plans
```

`store migrate` with no flags rewrites the active backend. On JSON that is
the canonical schema-2 file (`json.dumps(..., indent=1)`), and only when the
bytes would change. On sqlite it applies any storage migrations that are
missing, then imports `data/corpus.json` when the database has no rows.

`--from` and `--to` copy one backend onto the other. `--replace` is required
when the destination already has a corpus: a sqlite file with rows, or a
`corpus.json` that is already there. The copy does not delete the source.

`store export` writes the active corpus as that same canonical JSON. Without
`-o` it writes stdout and nothing else, so it can be piped. `-` is stdout.

`store vacuum` runs `VACUUM`, a WAL checkpoint, and `PRAGMA optimize` on
sqlite. On JSON it rewrites the canonical form when the file is not already
that form. A missing file is skipped.

`store check` exits 1 when the file is unreadable, the storage schema is not
the one this build writes, an index is missing, or an index disagrees with
the documents. `--plans` prints the query plan for each indexed read. A v1
JSON file still passes: it loads, and the line `canonical: no` means
`store migrate` has not rewritten it yet.

## what is stored

Corpus schema 2 and the storage schema are different numbers. The document
schema lives in the `corpus_schema` meta row and is 2. The storage schema
is the version in `schema_migrations` and `PRAGMA user_version`.

Storage version 1 is the tables. Each run and each flake is stored as the
canonical JSON object, in corpus order (`position`), plus columns copied
from that object for the reads below. Unknown keys are inside the object,
so a round trip is the same bytes `save_state` would write. Version 2 adds
the indexes. `store migrate` applies a missing version and does not rewrite
rows that are already there. A database newer than this build is refused.

| index | read |
| --- | --- |
| `flakes_trend` | every occurrence `trend` would count, in signature order |
| `flakes_window` | the same occurrences bounded by day |
| `flakes_quarantine` | signature, job, and raw inside a day range |
| `flakes_report` | per-signature count, oracle split, first and last day |
| `flakes_sig_job` | the job names on each signature |
| `flakes_sig_position` | one signature's flakes, in corpus order |
| `runs_day` | runs whose `created` day is inside a window |
| `runs_position` | runs in corpus order, for `load` |
| `flakes_bad_sig` | a signature that is not text; the group reads refuse it |

Trend and quarantine do not use the same date. Trend accepts `YYYY-MM-DD`
and the day prefix of `YYYY-MM-DDT...`. Quarantine accepts only a calendar
day, because that is what `date.fromisoformat` accepts. A timestamp is in
the trend scan and not in the quarantine scan. A signature of only spaces
is ignored by trend and kept by quarantine. Those are the rules the
commands already had; the indexes follow them.

`open_store()` is the interface. `load` and `save` are the whole corpus.
`trend_points`, `quarantine_hits`, `run_days`, `signature_groups`, and
`flakes_with_signature` are the scans. The JSON backend answers them by
walking the file. The sqlite backend answers them from the indexes, and
`store check` fails if the two answers diverge.

## concurrency

The database is WAL, with `synchronous=FULL` and a five-second busy timeout.
`save` is one `BEGIN IMMEDIATE` transaction: it commits completely or leaves
the previous corpus in place, and it does not return until the WAL is on
disk. That is the same durability as the JSON writer's fsync-before-replace.
A reader that started before the commit keeps seeing the old snapshot until
it finishes its own transaction. Two writers take the lock one at a time.

`tools/bench_store.py` times both backends on `data/corpus.json`. It does
not modify the checkout. A full load of this corpus is one JSON parse, and
that is still cheaper than parsing one document per row, so `load corpus`
in the table can favor JSON. The indexed reads are the ones that skip the
documents. `trend window, including load` is the comparison that matches
what `flaketriage trend` does today: read the whole file, then keep a week.
