# flake report, week ending 2026-12-01

Warning: 4 of 7 flakes in this window have no retrievable log. A failed log fetch is recorded the same way as a log that is gone, so this is a data problem until those logs can be read.

7 flakes this week: 6 rerun-confirmed and 1 corroborated, across 2 signatures. No retrievable log: 4.

## 4x  `(no retrievable log)`
4 rerun-confirmed, 0 corroborated
jobs: int local root debian-sid, sys local root debian-sid, windows installer hyperv, windows installer wsl
- https://github.com/example/repo/actions/runs/105/job/9502
- https://github.com/example/repo/actions/runs/107/job/9701
- https://github.com/example/repo/actions/runs/104/job/9404

## 2x  `not ok \|N\| podman healthcheck`
1 rerun-confirmed, 1 corroborated
jobs: macos machine libkrun, sys local root fedora-current
- https://github.com/example/repo/actions/runs/105/job/9501
- https://github.com/example/repo/actions/runs/104/job/9401

## 1x  `not ok \|N\| podman kube play healthcheck`
1 rerun-confirmed, 0 corroborated
jobs: int remote root fedora-current
- https://github.com/example/repo/actions/runs/104/job/9402

