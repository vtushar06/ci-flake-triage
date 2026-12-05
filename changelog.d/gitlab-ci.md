- `flaketriage` reads GitLab CI as well as GitHub Actions. `--provider gitlab`
  scans a project's pipelines for jobs that failed and then passed on a later
  attempt of the same pipeline. The token is `GITLAB_TOKEN` (or
  `GITLAB_PRIVATE_TOKEN`, or `CI_JOB_TOKEN` when those are unset). It is not
  a flag.
- `--gitlab-url` points at a self-hosted instance. `flaketriage.toml` can set
  `provider`, `gitlab_url`, `gitlab_source`, and `gitlab_ref`. A corpus
  records which provider and instance it was scanned from.
- Job traces are read from the GitLab API. Runner section markers and ANSI
  framing are removed before the failure line is taken, and a trace over the
  size cap keeps its head and its tail. The client is read-only: it only
  sends GET.
- The `gitlab` profile adds runner system failures on top of the generic
  test markers. `docs/gitlab.md` is the walkthrough.
