- `flaketriage policy explain` and `flaketriage policy check` read a TOML
  rule file and print which rule fired for each job, with the rate or the
  clean-run count, the severity, and the CODEOWNERS owners. `check` exits 1
  when a quarantine or a release fired.
- `flaketriage quarantine --policy FILE` writes the quarantine list from
  those rules. `quarantine check --policy FILE` reports RELEASE or IGNORE
  when the policy says a row should leave the list.
- `flaketriage notify` renders Slack, Teams, generic webhook, GitHub
  comment, and email messages. It deduplicates repeats inside a window and
  can hold them into a digest. The default is a dry run. `--send` is what
  POSTs a webhook. GitHub comments and email stay files, and nothing is
  posted to GitHub.
