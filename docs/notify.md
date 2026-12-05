# notify

`flaketriage notify` turns policy decisions into messages. The default is
a dry run: payloads are printed, nothing is written, and no connection is
opened. `--send` POSTs webhook payloads and writes the GitHub and email
files. It does not create or edit a GitHub issue, comment, or pull
request, and it does not speak SMTP.

```
flaketriage notify --config notify.toml --today 2026-08-27 --now 2026-08-27T12:00:00Z
flaketriage notify --send --sink oncall
flaketriage notify --send --flush
flaketriage notify --send --quarantine quarantine.toml
```

`--send` and `--dry-run` together exit 2. A bad config exits 1 and names
the field. A webhook that returns a non-2xx status exits 1 after the
other sinks have been attempted. Dedup is recorded only for the sinks
that succeeded, so a failed POST is tried again next time.

With no `--config`, the command looks for `notify.toml` in the current
directory and then in the workspace.

## What is sent

The policy is the file named by `policy`. Decisions whose action is in
`select.actions` (default `quarantine`, `release`, `notify`) and whose
severity is at least `select.min_severity` become events. `hold` and,
unless you list it, `ignore` are not messages. A sink's own
`min_severity` filters again.

Release events exist only when `--quarantine FILE` names a list that
contains the signature. Without that file the rate rule simply does not
select a signature that has gone quiet.

More than 500 events in one run is an error. Narrow the policy or the
severity instead of sending a dump of the corpus.

## Sinks

| type | `--send` does | dry run shows |
|---|---|---|
| `slack` | POST a Block Kit payload | the JSON, URL redacted |
| `teams` | POST a MessageCard, or an Adaptive Card when `format = "adaptive"` | the JSON |
| `webhook` | POST `{"version": 1, "source": "flaketriage", "events": [...]}`, or the JSON your `body` template renders | the JSON |
| `github` | write one markdown file of drafts | the markdown |
| `email` | write one `.eml` file per message | the message |

Slack, Teams, and webhook need `url` or `url_env`. Prefer `url_env`. The
value is read only when `--send` runs, and errors show the scheme and
host, not the path. `http://` is rejected except for localhost, unless
`allow_insecure_http = true`. Redirects are not followed. Proxy variables
are ignored. The timeout defaults to 10 seconds and must be greater than
0 and at most 120.

The GitHub file starts with a statement that nothing has been posted.
Signatures sit in a fenced block. The email `to` values are mailboxes.
A CODEOWNERS `@user` is not an address; point `to` at a list such as
`triage@example.com`. `From`, `To`, and `Subject` cannot contain a newline.

Templates use `{{ event.signature }}`, `{% if %}`, `{% for event in events %}`,
and filters `upper`, `lower`, `trim`, `truncate`, `default`, `join`,
`length`, `percent`, `json`, and `first`. A missing name is an error
unless `| default("...")` replaces it. `{{- name -}}` trims the adjacent
whitespace. Slack interpolations escape `&`, `<`, and `>`. A sink with no
`text` uses a built-in body that names the rule, the reason, and the
owners.

## Dedup

`dedup.window` is `30s`, `12m`, `24h`, `7d`, `2w`, or `0s`. `0s` disables
dedup. The key defaults to sink, action, job, and signature. A second
`--send` inside the window prints the key as suppressed and does not POST
it. `renotify_on_change = true` sends again when the fingerprint changes.
The fingerprint defaults to action, rule, count, runs, and clean runs.
The state file is `data/notify-state.json` under the workspace. A file
that is not version 1 is an error and is left in place.

Dry-run reads the state and does not update it.

## Digest

`digest.mode` is `each` (default) or `digest`. `group_by` is `none`,
`owner`, `severity`, `rule`, or `job`. Owner grouping uses the whole
owner list as one key, so an event is not copied to every owner.

`batch_window` of `0s` sends on the same run. A longer window appends the
event to `data/notify-pending.json` and sends the group when the oldest
item is that old, or when the group reaches `max_items` (`0` means no
count limit). `--flush` sends the pending queue immediately. A dry run
reports what it would hold and does not write the queue.

The GitHub sink writes every flushed event into one file, including in
`each` mode. Email, Slack, Teams, and webhook follow the mode: one
message per event, or one message per group.

## Flags

| flag | default |
|---|---|
| `--config FILE` | `notify.toml` |
| `--dry-run` | on, unless `--send` |
| `--send` | off |
| `--flush` | off |
| `--today DATE` | the date of `--now`, or UTC today |
| `--now TIMESTAMP` | UTC now, or midnight UTC on `--today` |
| `--quarantine FILE` | unset |
| `--sink NAME` | every sink; repeatable |

`--today` and `--now` must name the same calendar date. `--now` is the
clock for dedup and for the digest queue, so a test or a rerun can pass
the same instant twice.

## File

`version` must be 1. Unknown keys are errors. `examples/notify.toml` is a
complete file. Webhook URLs in that file are environment variable names,
not URLs.
