# flake-rate statistics

`flaketriage stats` puts a number on what the counts only imply. A signature
that failed five times in a thousand runs and a signature that failed five
times in thirty runs are not the same kind of problem, and a signature that
last did it in May is not the same problem as one that did it this morning.
The command reads the corpus and prints. It does not call GitHub.

The rate throughout is confirmed flakes per workflow run. The corpus does
not record how often a test ran, only how often a confirmed flake carried
this signature, and which workflow runs existed. That is the same
denominator `quarantine` uses. It is not the test's own failure rate. A
test that only runs on one job looks rarer than it is.

One run contributes at most one event per signature, even if two jobs in
that run emitted the signature. The second record is a second occurrence:
it still costs CI minutes, and it is not a second trial. A rate above one
is not a rate. Wilson's interval and a beta posterior both need the count
of events to sit between zero and the number of trials.

A flake is dated on its run's `created` day. Days after `--today` are
outside the window. Pass `--today` whenever the answer must not depend on
the wall clock. The library functions take the date as an argument and do
not read the clock at all.

## intervals

For `k` runs that carried the signature out of `n` workflow runs, the point
rate is `k / n`. The interval is the part that changes a decision.

**Wilson.** With `z` the standard-normal quantile for the two-sided
confidence level (1.95996... at 95%):

```
center = (p + z^2 / (2n)) / (1 + z^2 / n)
half   = z * sqrt(p (1 - p) / n + z^2 / (4 n^2)) / (1 + z^2 / n)
```

`p` is `k / n`. At `k = 0` the lower bound is 0 and the upper bound is
`z^2 / (n + z^2)`. For 0 events in 10 runs that upper bound is 0.2775.
The usual "three over n" rule of thumb says 0.30. Wilson is the version
of that rule with the confidence level written down. Coverage stays close
to the nominal level for every true rate, including the rates near zero
this corpus actually has.

**Beta-binomial.** A Beta prior plus a binomial likelihood is another Beta.
The default prior is Beta(0.10, 9.90): mean 0.01, ten runs of pseudo-data.
That is a weak belief that a signature shows up on about one run in a
hundred. It is strong enough that one flake does not look chronic, and
weak enough that a few dozen runs move the posterior onto the data.

```
posterior = Beta(0.10 + k, 9.90 + n - k)
```

The reported credible interval is equal-tailed: `(1 - confidence) / 2` in
each tail. The highest-density interval is also computed. For a skewed
posterior, which a rare flake rate is, the shortest interval is tighter
than the equal-tailed one and often starts at zero. Jeffreys' Beta(0.5,
0.5) and a uniform Beta(1, 1) are available as `--prior-mean` and
`--prior-strength` (Jeffreys is mean 0.5 and strength 1). They are the
wrong default for a score. A prior with mean one half pulls every new
signature toward "this fails half the time".

Fractional `k` and `n` are allowed. The decay weights below produce them,
and the beta integral does not require integers.

## score

The score is the lower `quantile` of a decay-weighted posterior. The
default quantile is 5%. Rank on the posterior mean and a single recent
flake outranks a modest chronic one. Rank on the lower bound and it does
not: the bound for one flake in one run still reaches down near the prior.

Weights are per day, `0.5 ** (age / half_life)`. The default half-life is
14 days, so a day two weeks ago counts half and a day four weeks ago
counts a quarter. Age is measured back from `--today`. A day of `n` runs
and `k` events contributes `w * k` successes and `w * n` trials, including
days where `k` is zero. Dropping the quiet days would score every
signature that has ever fired as if the runs in between had not happened.

```
k_eff = sum w_i * k_i
n_eff = sum w_i * n_i
score = quantile of Beta(alpha + k_eff, beta + n_eff - k_eff)
```

The Wilson and beta intervals printed next to the score are unweighted, on
the raw window. A signature that flared in May can have a real Wilson
interval and a small score. The interval says what the window showed. The
score says whether it is still showing it.

## change points

Three detectors, because they miss different things. `stats changes` runs
all three and prints a consensus line where at least two agree, same
direction, onsets within three days.

**CUSUM.** A reference rate, and the binomial log likelihood ratio for a
multiplicative shift (default a doubling and a halving). Ordinary days
keep the sum at zero. A sustained move crosses a threshold. The default
threshold is `log(99)`, the sequential-test boundary for a 1% false alarm
and a 1% miss. The reference starts as the rate of a baseline prefix. An
all-zero baseline is floored at half a success over the baseline trials,
and the decrease detector stays off: a stream of zeros is not a fix.
After an alarm the reference becomes the rate of the excursion that just
fired, so "became flaky, then got fixed" is two alarms instead of one
alarm that never resets.

**Bayesian online change points.** Adams and MacKay. A constant hazard
(default 1/60) is the prior chance that a day starts a new regime, and a
gap of `g` days with no runs uses `1 - (1 - hazard) ** g`. The predictive
inside a regime is beta-binomial with a Jeffreys prior. With a constant
hazard, the probability that the change is exactly today is the hazard on
every day; the data cancels out of that one number. What moves is the
most probable run length. A sharp jump collapses it, and the alarm is
that collapse once the new short run carries at least half the posterior.
A slow drift usually
does not collapse it. That is what the CUSUM is for.

**Binary segmentation.** Retrospective. Split the window where two
binomial rates fit better than one, and keep the split only when

```
2 * log likelihood ratio > penalty * log(trials)
```

`penalty` 1 is the BIC cost of one extra rate. Each side needs at least 5
days and 20 trials, so one bad day is not a regime. The search repeats on
each side. The deviance is also printed as a chi-square tail with one
degree of freedom. That tail pretends the split was chosen in advance, so
it is too small. The decision is the penalty, not the tail.

## did a fix work

`stats compare NAME --split YYYY-MM-DD` tests the days before the split
against the days from the split onward. The table is runs with the
signature versus runs without it.

Fisher's exact test is the probability of this table, or one more
extreme, with the same margins. It is valid at any sample size. A week of
CI is often a few dozen runs, which is where a z test starts to pretend.
The worked table `[[8, 2], [1, 5]]` has two-sided p-value `400/11440`
(about 0.0350) and odds ratio 20. The command prints the same fraction in
floating point, the one-sided tails, and which implementation it used
(exact rational while the support is narrow, log-gamma after that).

The two-proportion z test is the large-sample companion, pooled under the
null. Newcombe's hybrid score interval brackets the difference of the two
rates from the two Wilson intervals, and it does not use the pooled
error, so it can disagree with Fisher at small counts. When they
disagree the text says so. The call follows Fisher.

`reduced` means the after rate is lower and Fisher's lower tail is under
`--alpha` (default 0.05). `increased` is the mirror. Anything else,
including a point estimate that moved and a p-value that did not, is
`not-significant`. The text also gives the equal-sample-size normal
approximation for 80% power at the two observed rates, and it warns when
either rate is within 0.05 of 0 or 1, where that approximation is rough.

## wasted minutes

The corpus does not store durations. `--minutes` (default 15) is the cost
of one failed job, and a per-job override is `--job-minutes NAME=MINUTES`.
The passing retry is counted too, unless `--no-retry` is set. A run that
was retried more than once costs more than that. `attempts` belongs to
the whole workflow run, not to this job, so it is not multiplied in.

Rows are ranked by that total by default. `waste_share` is the row's
fraction of the waste among the rows in that list (signatures among
signatures, jobs among jobs). The two lists are two views of the same
flake records. They are not added.

## command

```
flaketriage stats [--today YYYY-MM-DD] [--since DATE] [--until DATE]
                  [--half-life DAYS] [--prior-mean P] [--prior-strength N]
                  [--confidence P] [--quantile P]
                  [--minutes N] [--no-retry] [--job-minutes JOB=N]
                  [--min-events N] [--by waste|score|rate|lower]
                  [--top N] [--with-changes]
                  [--json | --csv] [-o FILE]

flaketriage stats changes [NAME] [--kind signature|job]
                  [--method cusum,bocpd,binseg]
                  [--today DATE] [--since DATE] [--until DATE] [--json]

flaketriage stats compare NAME --split YYYY-MM-DD
                  [--kind signature|job] [--alpha P] [--confidence P]
                  [--today DATE] [--json]
```

Text prints the top 20 rows unless `--top` says otherwise. `--top 0`
prints every row. JSON and CSV print every row unless `--top` is set.
`--json` and `--csv` together are an error. `-o` overwrites a file.
`--with-changes` is text or JSON; CSV is the rate table only.

A bad flag or a corpus that is not the shape the other commands require
exits 2. A missing signature exits 2 and names it. An empty corpus exits
0 and says there are no dated runs.

## the other commands

`report --stats` appends a short rate table to `known-flakes.md` and a
`statistics` object to `known-flakes.json`. Without the flag those files
are unchanged.

`trend --stats` keeps the new / rising / steady / gone-quiet classes and
adds, per listed signature, the Wilson interval in the recent window and
the prior window and a Fisher test of the two rates. A count that doubled
because the week had twice as many runs is not a rise in the rate. The
classes themselves are the ones in docs/trends.md.

`quarantine --stats` writes `rate_low`, `rate_high`, `score`, and
`wasted_minutes` on each row. `quarantine --conservative` keeps a row
only when the Wilson lower bound clears `--min-rate`, not merely the
point rate. Five flakes in a thousand runs is 0.50 per hundred runs and
clears a 0.50 threshold on the point, and the Wilson lower bound does
not. `--rank waste` or `--rank score` reorders the file. The default
order is still the point rate. `quarantine check --stats` prints the
current interval after the audit and does not change the exit code.
