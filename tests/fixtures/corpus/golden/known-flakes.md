# known flakes - example/repo

Generated 2026-12-01. 6 completed runs (2026-11-01 to 2026-11-30), 4 re-run by hand, 18 flakes - 13 of them in 8 signatures, 1 with no marker, 4 with no retrievable log.

The two oracles are counted separately on purpose, because the evidence behind them is not equally strong:

- **17 rerun-confirmed** - failed on one attempt and passed on a later attempt of the same run, so the commit never changed and there is a passing twin of that exact job to diff against.
- **1 corroborated** - a run nobody re-ran, whose failure signature was already proven flaky by a maintainer's own re-run elsewhere. There is no passing twin here, so this is the weaker of the two. Signatures that fail by design, such as the tests-included gate, are excluded from seeding it.

Issue matches below are candidates, not verdicts - in the study this tool grew out of, 6 of 16 name-based matches moved once the logs were opened (docs/verification.md). Anything marked needs-check requires a human before it is used.

## test failures (9 flakes, 6 signatures)

| n | signature | window | issue candidate |
|---|---|---|---|
| 4 | `not ok \|N\| podman healthcheck` | 2026-11-01 to 2026-11-30 | #23871 needs-check |
| 1 | `#\| FAIL: timed out waiting for the external containers to appear here` | 2026-11-10 | #28868 |
| 1 | `not ok \|N\| podman kube play healthcheck` | 2026-11-28 | #23871 needs-check |
| 1 | `not ok \|N\| podman mount - basic test` | 2026-11-03 |  |
| 1 | `not ok \|N\| podman stop - basic test` | 2026-11-03 |  |
| 1 | `not ok \|N\| use 'curl' \| [x](y)` | 2026-11-03 |  |

model-suggested causes (unverified - a person confirms before these are used anywhere):
- `not ok \|N\| podman healthcheck` -> race (medium)

possible families - similar signatures that MAY share one cause. Kept separate above on purpose: similar names can be different failures, so merging is a human call.
- 2 flakes across 2: `not ok \|N\| podman mount - basic test`; `not ok \|N\| podman stop - basic test`

top signature occurrences:
- https://github.com/example/repo/actions/runs/105/job/9501
- https://github.com/example/repo/actions/runs/104/job/9401
- https://github.com/example/repo/actions/runs/101/job/9002
- https://github.com/example/repo/actions/runs/101/job/9001

## designed failures - not real flakes (3 flakes, 1 signature)

| n | signature | window | issue candidate |
|---|---|---|---|
| 3 | `make: *** [TARGET] Error 1` | 2026-11-01 | #20332 needs-check |

top signature occurrences:
- https://github.com/example/repo/actions/runs/101/job/9103
- https://github.com/example/repo/actions/runs/101/job/9102
- https://github.com/example/repo/actions/runs/101/job/9101

## infrastructure (1 flake, 1 signature)

| n | signature | window | issue candidate |
|---|---|---|---|
| 1 | `retrieved architecture x86_64 does not match target architecture arm64` | 2026-11-03 |  |

top signature occurrences:
- https://github.com/example/repo/actions/runs/102/job/9206

## unmatched - open these by hand (1 flake)

| n | signature | window | issue candidate |
|---|---|---|---|
| 1 | `(none)` | 2026-11-10 |  |

## no retrievable log (4 flakes)

| n | signature | window | issue candidate |
|---|---|---|---|
| 4 | `(none)` | 2026-11-28 to 2026-11-30 |  |
