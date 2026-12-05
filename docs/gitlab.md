# GitLab CI

`flaketriage` reads GitLab the same way it reads GitHub Actions: a job that
failed, and then passed on a later attempt of the same pipeline, is a
confirmed flake. The commit did not change. Someone retried the job.

GitLab does not keep an attempt number on the pipeline. Retrying a job
creates a new job id and marks the old one `retried`. Those older jobs are
hidden unless the request asks for them. The scan sends
`include_retried=true` (GitLab 13.1 or newer) and groups jobs by name. Two
stages that reuse a name stay separate chains. The flake is stored against
the latest failing job id, because that is the log worth reading. The
passing job is the twin `diff` compares it with.

A pipeline that is still running is not recorded. Recording it would hide
the retry that finishes later. `updated_at` is stored on the run, and a
later scan does not fetch jobs again while that timestamp is unchanged.

The commands are the same ones as for GitHub. Nothing in this client sends
anything but GET. It cannot retry a pipeline, post a note, or open an issue.

## token

The token is read from the environment, never from a flag:

| variable | when | header |
| --- | --- | --- |
| `GITLAB_TOKEN` | first choice | `PRIVATE-TOKEN` |
| `GITLAB_PRIVATE_TOKEN` | if `GITLAB_TOKEN` is unset | `PRIVATE-TOKEN` |
| `CI_JOB_TOKEN` | if both are unset | `JOB-TOKEN` |

A personal, project, or group access token needs the `read_api` scope.
`GITLAB_TOKEN_TYPE=bearer` sends `Authorization: Bearer` for an OAuth token.
`GITLAB_TOKEN_TYPE=job` forces the job-token header.

A 401 or a 403 is an authentication failure. It is not stored as a missing
log, and it is not retried. A 429 and a 5xx are retried. `Retry-After` and
`RateLimit-Reset` are honored up to two minutes; a longer reset stops the
command so the runs already saved are not held open.

## which project

```
flaketriage --provider gitlab scan acme/widgets .gitlab-ci.yml
```

`acme/widgets` is `path_with_namespace`. A numeric project id is accepted and
stored as that path. A project URL on the same instance is accepted too.
The workflow argument is the CI config file name. A project whose
`ci_config_path` is null uses `.gitlab-ci.yml`. `ci.yml` matches
`.gitlab/ci.yml` and does not match `notci.yml`.

```
flaketriage --provider gitlab \
  --gitlab-url https://gitlab.example.com \
  --gitlab-source push \
  --gitlab-ref main \
  scan acme/widgets .gitlab-ci.yml
```

`--gitlab-url` defaults to `GITLAB_URL`, then `GITLAB_HOST`, then
`https://gitlab.com`. A self-hosted install under a path
(`https://example.com/gitlab`) is kept; `/api/v4` is added once, not twice.
`http://` is allowed for a lab instance. A URL with a user, a query, or a
fragment is rejected so a token cannot ride in the base URL.

`--gitlab-source` and `--gitlab-ref` are optional filters (`push`,
`schedule`, `merge_request_event`, a branch name). They are stored on the
corpus. A later scan that asks for a different value is refused until the
corpus is deleted, same as pointing a GitHub corpus at another repository.

The same keys live in `flaketriage.toml`. The flag wins.

```toml
profile = "gitlab"
provider = "gitlab"
gitlab_url = "https://gitlab.example.com"
gitlab_source = "push"
```

`profile = "gitlab"` is the generic test markers plus runner failures
(`Job failed (system failure)`, preparation failed, image pull failed).
Those are infrastructure, and only when no test marker matched. The token
does not go in this file.

Flags may be written before the command or after it.

## logs

`extract` downloads `GET /projects/:id/jobs/:job_id/trace`. ANSI color, the
runner's `section_start` / `section_end` markers, and a timestamp prefix of
the form `2026-08-01T03:05:00Z 01O` are removed before the failure line is
taken. A GitHub log is not rewritten.

A trace larger than `GITLAB_TRACE_MAX_BYTES` (default 8 MiB, minimum 1024)
keeps its head and its tail, with a `[flaketriage: trace truncated]` line
between them. The tail is the part that usually holds the test summary.

`journal` downloads that job's artifact archive and picks the journal
member by the same names the GitHub command uses. The archive is the
failing job's, not the passing retry's.

`diff` loads the retried jobs again and compares the failing trace with the
successful latest job of the same name.

## window

`--created` is the same text as for GitHub: `YYYY-MM-DD`,
`YYYY-MM-DD..YYYY-MM-DD`, `>=YYYY-MM-DD`, `<=YYYY-MM-DD`. Both end days are
included. The client stops after 500 pages (50,000 pipelines) and says so,
instead of silently dropping the rest. Narrow the window and run again; runs
already saved stay saved.

## corpus

A GitLab corpus stores `provider`, `endpoint`, and, when set, `source` and
`ref`. Reports, exports, the dashboard, and quarantine links use
`{endpoint}/{group}/{project}/-/jobs/{id}` and `/-/issues/{iid}`. A stored
job URL is used only when it is that URL on that host. Anything else is
rebuilt, or dropped.

A corpus written before providers existed is GitHub. `--provider gitlab`
against it exits until the file is deleted. Job ids from the two APIs are
not the same kind of id.

## TLS

`GITLAB_CA_BUNDLE` is a PEM file for a private CA. Unset, the default trust
store is used. `GITLAB_HTTP_TIMEOUT` is seconds, greater than 0 and at most
300, default 30.
