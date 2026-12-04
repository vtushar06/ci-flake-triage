# Dashboard

`flaketriage dashboard` writes one HTML file from the corpus already on disk.
It is the same numbers as `known-flakes.md`, arranged so a long signature list
can be scanned and re-sorted. The page does not call GitHub and does not match
issues. Issue candidates stay in the markdown report, because that pass needs a
live fetch.

```
flaketriage dashboard
flaketriage dashboard -o /tmp/flakes.html
```

The default path is `reports/dashboard.html` under the data directory. That
directory is `--data-dir`, then `FLAKETRIAGE_HOME`, then the current directory,
the same precedence as the rest of the tool. Open the file in a browser. It
loads no script, stylesheet, or font from the network, so `file://` is enough.

## What is on the page

**Summary.** Completed runs, how many of those runs were re-run (`attempts`
greater than 1), confirmed flakes, how many of those flakes have a signature,
how many distinct signatures that is, and the two oracles. A flake with no
`oracle` field is rerun-confirmed. That is the corpus written before the second
oracle existed. Any other oracle value is counted under "Other oracle" and is
still included in the flake total.

**Buckets.** The same five `classify` uses, in the same order: test failures,
designed failures, infrastructure, unmatched, no retrievable log. Designed
failures are listed so they are not mistaken for tests. A flake that has never
been through `extract` has no `sig` key. That is "not extracted yet", not
"no retrievable log". Treating a fetch that failed as a missing log is how a
token error once hid inside the no-log count.

**Flakes per day.** One point per calendar day from the earliest run or flake
date through the latest, including days with zero so a quiet stretch stays
visible. The dot marks the busiest day, and the earliest day wins a tie. A
value is a date only when it is `YYYY-MM-DD` and a real calendar day. Anything
else is left off the line and named in the caption. The line is an inline SVG.

**Signatures.** One row per non-empty signature, opened in count order. Click a
heading to sort; the order is already useful with JavaScript off. The count is
flakes, not runs. `latest` links to the newest occurrence when the repo is a
single `owner/name` and the run and job ids are ASCII digits. Anything else is
shown as text and is not linked. The newest occurrence is the latest date, then
the highest run id, then the highest job id.

Whitespace inside a signature is collapsed for display. Two signatures that
differ by more than whitespace stay two rows.

## Escaping

Signatures, job names, and the repo are log and config text. Every one of them
is escaped before it is placed in the page, including inside attributes. The
template is `string.Template` from the standard library. A literal dollar sign
in a signature is data, not a template placeholder.

## Template

The bundled file is `flaketriage/resources/dashboard.html.tmpl`. A file named
`dashboard.html.tmpl` in the workspace root replaces it. That root is
`--data-dir`, then `FLAKETRIAGE_HOME`, then the current directory: the same
directory that contains `data/` and `reports/`, and the same override the
other bundled resources use. The replacement still has to provide the
placeholders the renderer fills (`title`, `heading`, `meta`, `summary`,
`buckets`, `sparkline`, `spark_caption`, `head`, `rows`, `footer`).
