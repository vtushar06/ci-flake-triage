# Local browser

`flaketriage serve` reads the corpus already on disk and serves two views of
it: HTML pages for a person, and JSON for a script. Both are built from the
same models as `dashboard`, `report`, `trend`, `quarantine`, and `propose`.
The process does not call GitHub. It does not write the corpus, a quarantine
file, a report, or a comment.

```
flaketriage serve
flaketriage serve --port 8765 --today 2026-12-04
flaketriage serve --quarantine quarantine.toml --issues issues.json --logs ./logs
```

The data directory is `--data-dir`, then `FLAKETRIAGE_HOME`, then the current
directory, the same precedence as the rest of the tool. `--quarantine`,
`--issues`, and `--logs` are paths you pass. They are resolved from the
current directory and only read. `--today` is the UTC day the overview, the
week, the trend windows, and the quarantine expiry are computed against. The
default is the current UTC day, read once when the process starts.

Bind address defaults to `127.0.0.1`. `localhost` and `::1` are loopback too.
Any other address needs `--allow-remote`. There is no authentication either
way. The process prints the URL it bound, including the port when `--port 0`
asked the kernel for one. Interrupt it with Ctrl-C.

## Pages

| Path | What it is |
|---|---|
| `/` | The dashboard counts, the weekly window, the buckets, and the daily line |
| `/flakes` | One row per confirmed flake |
| `/signatures` | One row per signature, from the known-flakes report |
| `/families` | Similar signatures, still not merged |
| `/jobs` | Job names and how often they flaked |
| `/runs` | Workflow runs, including runs with no flakes |
| `/trends` | new, rising, steady, gone-quiet |
| `/quarantine` | A suggestion, and the audit of `--quarantine` when you passed one |
| `/diffs` | Attempt diffs from `--logs`, never from GitHub |
| `/proposals` | Draft issue comments from `--issues`, never posted |

Each list has a form. Search, dates, bucket, oracle, sort, and page size are
query parameters, so the URL is the view. The pager and the column headings
are links. JavaScript copies a signature, makes a whole row clickable, and
moves with `j` and `k`. With it off, the links still work.

A signature id is the SHA-256 hex of the signature's UTF-8 bytes, exactly as
stored. A family id is the SHA-256 of the JSON array `[bucket, ...signatures]`.

## JSON

The same paths under `/api`, plus:

```
GET /api/health
GET /api
GET /api/summary
GET /openapi.json
```

`/api` lists the routes. `/api/summary` is the overview as data: the dashboard
model, the known-flakes header, and the week. The week is the same window as
`weekly` (today and the seven days before it, inclusive). A no-log flake stays
inside its oracle.

List bodies are `{total, limit, offset, items}`. `limit` defaults to 50 and
caps at 200. `offset` past the end is an empty page, not an error. Unknown
query parameters, a repeated parameter, a date that is not a real
`YYYY-MM-DD`, and `since` after `until` are HTTP 400.

With no filter, signature counts are the report's counts. A filter counts the
occurrences that matched, and families are rebuilt from those occurrences.
`counts` on `/api/trends` is the whole classification; `matched` is the table
after `status` and `q`.

`/api/quarantine` has two parts. `suggestion` is what `quarantine build` would
write. `audit` is every row of the file you passed, not a page of them: a
stale row must not be hidden on a later page. The file is not modified.

`/api/diffs` only reads `--logs`. A rerun-confirmed flake looks for
`<job-id>.fail.log` and `<job-id>.pass.log`. The job id is one file name. A
symlink that leaves the directory is reported as unavailable and is not
followed. A log over 1 MiB contributes its tail, and `truncated` says so.
The body is the diff lines, not the logs. A line present in both attempts is
left out, which is the point of the diff.

`/api/proposals` builds drafts with `propose` from the report and the issues
file. Without `--issues` the list is empty and `issues_loaded` is false. The
file is a JSON list of `{number, title, body}`. Nothing is posted.

`/api/jobs/{job_id}` is one flake, the id `flaketriage diff` takes. Two runs
sharing that id is HTTP 409; `/api/runs/{run_id}/jobs/{job_id}` names both.
`/api/jobs` itself is the rollup by job name.

## Conditional requests

Every 200 response has a strong `ETag`, the SHA-256 of the body. Send it back
as `If-None-Match` and a match is 304 with an empty body. A `W/` prefix still
matches. `*` matches any current representation. Errors are not turned into
304s. `Cache-Control` is `private, no-cache`. `HEAD` returns the same headers
as `GET`, including `Content-Length`, and no body.

The corpus and the issues file are re-read when their size or modification
time changes. A request keeps the snapshot it started with. A corpus that
cannot be parsed is HTTP 500 for that request; the previous good snapshot is
kept for the next one.

## What the server refuses

Only `GET`, `HEAD`, and `OPTIONS`. Anything else is 405 with `Allow`. A
request body, including `Transfer-Encoding`, is 400 and is not stored.

The `Host` header has to name this listener. On a loopback bind the allowed
names are the bound address, `localhost`, `127.0.0.1`, and `::1`. A port in
the header has to be the port that was bound. This is what stops a page on
another origin from calling the server just because it resolved to
127.0.0.1.

Paths are decoded once. `..`, a null, and a backslash are rejected, including
when they are percent-encoded. Static files are `serve.css` and `serve.js`
only. A workspace file of the same name replaces the copy in the package, the
same way `dashboard.html.tmpl` does, and a symlink that leaves the data
directory or the package directory is not served. `serve.html.tmpl` is the
page shell and can be replaced the same way. It has to provide `title`,
`heading`, `meta`, `nav`, `main`, and `footer`.

Responses send `Content-Security-Policy: default-src 'none'` with script,
style, and images limited to this origin, `X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`. The pages do not
load anything from a CDN.
