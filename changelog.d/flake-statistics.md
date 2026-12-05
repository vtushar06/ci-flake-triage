- `flaketriage stats` estimates a flake rate per signature and per job,
  with a Wilson interval and a beta-binomial credible interval, a
  recency-weighted flakiness score, change-point detection, and a ranking
  by estimated wasted CI minutes. Text, JSON, and CSV. See
  docs/statistics.md.
- `stats changes` flags when a rate shifted (CUSUM, a Bayesian online
  filter, binary segmentation) and where those agree. `stats compare`
  tests whether a split actually reduced the rate, with Fisher's exact
  test and a two-proportion z test.
- `report --stats`, `trend --stats`, and `quarantine --stats` add those
  intervals to the existing commands. `quarantine --conservative` keeps a
  signature only when the Wilson lower bound clears the rate threshold.
