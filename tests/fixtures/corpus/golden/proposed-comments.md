# proposed issue comments - 2026-12-01

Drafts only. Nothing below has been posted and this tool has no code path
that can post. Matches marked needs-check failed the verbatim-error test
and must not be used without opening the logs first.
Designed failures and flakes with no retrievable log are omitted.

## draft 1: issue #23871  [needs-check]
match basis: name similarity only

```
this is still firing - 4 rerun-confirmed and 1 corroborated between 2026-11-01 and 2026-11-30:

    3 rerun-confirmed, 1 corroborated
    not ok |N| podman healthcheck

https://github.com/example/repo/actions/runs/105/job/9501
https://github.com/example/repo/actions/runs/104/job/9401
https://github.com/example/repo/actions/runs/101/job/9002

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman kube play healthcheck

https://github.com/example/repo/actions/runs/104/job/9402

```

