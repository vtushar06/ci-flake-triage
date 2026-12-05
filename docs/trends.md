# signature trends

`flaketriage trend` answers a different question from the weekly report. The
weekly report lists whatever fired in the last seven days. This one says
whether that is new, worse than the week before, the same shape as last
week, or it stopped.

It reads the corpus and prints. It does not call GitHub, and it does not
decide that a quiet signature is fixed.

## windows

Windows are trailing blocks of days, ending on a UTC date. They are not
calendar weeks. 2026-08-20 is a Thursday; the default 7-day window that
ends that day starts on Friday 2026-08-14, not on Monday.

```
recent  2026-08-14 .. 2026-08-20
prior   2026-08-07 .. 2026-08-13
```

With the default `--history 4` there are two older windows behind those,
2026-07-31..2026-08-06 and 2026-07-24..2026-07-30. The class uses only the
latest two. The older counts are there so a rising signature shows the ramp
instead of two numbers with no past.

Each window is inclusive and the next one starts the day after the previous
one ends, so a flake is in at most one window. `--today` moves the whole
set. The default is the current UTC date, which is also what the tests
inject. Corpus dates are already UTC calendar dates (the day GitHub's
timestamp starts with), so the command does not convert time zones.

A date after `--today` stays in `total` and can move `last_seen`, and it
does not fall in any window. Asking for last Tuesday does not count
Wednesday's flakes as if they had already happened.

## what is counted

One corpus record is one occurrence. Two records of the same signature on
the same day count as two. Rerun-confirmed and corroborated flakes both
count: both are in the corpus, and a spike in either one is a change.

The signature is the stored `sig` with the ends stripped. A newline or a
tab becomes a space so the text report stays one line per signature.
Internal double spaces stay, so two signatures that differ only there stay
two signatures. A blank signature is ignored.

Buckets are not applied. A designed failure that suddenly doubles is still
doubling, and hiding it would make the spike invisible. Compare with the
known-flakes report if you need the bucket.

Records that cannot be counted are totaled under `ignored` instead of being
dropped quietly:

- `no-signature` — no `sig`, or only whitespace
- `bad-date` — missing date, or not `YYYY-MM-DD` / `YYYY-MM-DDT...`
- `bad-record` — the flake is not a record, or `sig` is not text

## classes

Compared in this order, so a first appearance is new and not also rising.

**new.** The first time this signature appears is inside the latest window,
and that window has at least `--new-min` occurrences (default 1). One new
failure is worth seeing. Raise the floor when a single hit is noise.

**gone-quiet.** Nothing in the latest window, and the previous window has
at least `--quiet-min` (default 2). One flake last week that does not
repeat is not "gone quiet"; it may have been a one-off. A signature whose
whole life was the previous window, and that then stopped, is gone-quiet:
new only means the latest window. The week after it goes quiet it drops
out of the report, so a signature that died in June is not listed again
every Friday. This is a count that stopped, not a fix.

**rising.** The latest window has at least `--rise-min` occurrences
(default 3), strictly more than the previous window, and at least
`--rise-ratio` times that window (default 2). An empty previous window
skips the ratio, so a signature that disappeared and came back at
`--rise-min` or more is rising. A comeback of one or two stays steady.

**steady.** It still occurred in the latest window, and it is not new or
rising. That includes a flat count and a drop that has not reached zero.
The text keeps the previous count (`[1 prior 4]`) so a fall is visible
even though it has no class of its own.

Anything else is left out: no activity in the two latest windows, a first
appearance below `--new-min`, or a disappearance below `--quiet-min`.

With the defaults, today 2026-08-20:

| latest | previous | class |
|---|---|---|
| 2, never seen before | 0 | new |
| 1, never seen before, `--new-min 2` | 0 | omitted |
| 4 | 2 | rising (4 is 2 times 2, and 4 ≥ 3) |
| 3 | 2 | steady (3 is less than 2 times 2) |
| 4 | 4 | steady |
| 3 | 8 | steady |
| 3 now, nothing last window, seen before that | 0 | rising (comeback) |
| 2 now, nothing last window, seen before that | 0 | steady |
| 0 | 2 | gone-quiet |
| 0 | 1 | omitted |
| 0, and the previous window is also empty | 0 | omitted |

## flags

```
flaketriage trend [--json] [--today YYYY-MM-DD]
                  [--window DAYS] [--history N]
                  [--new-min N] [--rise-min N] [--rise-ratio X]
                  [--quiet-min N]
```

| flag | default | |
|---|---|---|
| `--today` | UTC today | day the latest window ends |
| `--window` | 7 | days in each window |
| `--history` | 4 | how many windows to count, minimum 2 |
| `--new-min` | 1 | latest-window count for a first appearance |
| `--rise-min` | 3 | latest-window count for rising |
| `--rise-ratio` | 2 | latest must be at least this times the previous |
| `--quiet-min` | 2 | previous-window count for gone-quiet |
| `--json` | off | same result as JSON |

A bad flag or a corpus whose `flakes` is not a list exits 2 and names the
problem. The command exits 0 when the report is empty and when signatures
are rising: it is a report, not a gate.

## text

```
trends as of 2026-08-20
recent 2026-08-14..2026-08-20 (7d)
prior  2026-08-07..2026-08-13 (7d)
thresholds  new>=1  rising recent>=3 x2  quiet prior>=2
new 1  rising 0  gone-quiet 0  steady 0

new (1)
  [1] alpha
      2026-08-20 .. 2026-08-20  weeks 0 0 0 1
```

The signature is printed in full, on one line. `weeks` is oldest window
first. The last number is the latest window.
Empty classes stay in the summary line and do not get a section. The
`ignored` line appears only when a record was skipped.

## json

`--json` prints the same facts. Dates are `YYYY-MM-DD`. `windows` is oldest
first, and `recent` / `prior` repeat the last two so a caller does not have
to know that. `counts` always has all four classes, including zeros.
`rise_ratio` is a number. Signatures are not escaped to `\u` sequences.

```json
{
  "as_of": "2026-08-20",
  "window_days": 7,
  "history": 4,
  "recent": {"start": "2026-08-14", "end": "2026-08-20"},
  "prior": {"start": "2026-08-07", "end": "2026-08-13"},
  "windows": [
    {"start": "2026-07-24", "end": "2026-07-30"},
    {"start": "2026-07-31", "end": "2026-08-06"},
    {"start": "2026-08-07", "end": "2026-08-13"},
    {"start": "2026-08-14", "end": "2026-08-20"}
  ],
  "thresholds": {"new_min": 1, "rise_ratio": 2.0, "rise_min": 3, "quiet_min": 2},
  "ignored": {"no_signature": 0, "bad_date": 0, "bad_record": 0},
  "counts": {"new": 1, "rising": 0, "gone-quiet": 0, "steady": 0},
  "signatures": [
    {
      "signature": "alpha",
      "status": "new",
      "recent": 1,
      "prior": 0,
      "weeks": [0, 0, 0, 1],
      "total": 1,
      "first_seen": "2026-08-20",
      "last_seen": "2026-08-20"
    }
  ]
}
```

`total` is every parsed date for that signature, including days outside
the history windows, so it can be larger than the sum of `weeks`.

## rates

`--stats` keeps the classes above and adds a Wilson interval for the
recent window and the prior window, plus Fisher's exact test of the two
rates. A count that doubled because the week had twice as many runs is
not a rise in the rate. The test is the one in docs/statistics.md. The
classes themselves do not change.
