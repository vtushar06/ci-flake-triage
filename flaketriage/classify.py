"""Sort signatures into cause buckets with plain rules first.

Every rule here earned its place from a real instance in the corpus, and
the buckets are the ones that changed what a maintainer would do with the
report:

  test      - a test-level failure with a framework marker; the thing most
              people mean by "flake"
  designed  - fails on purpose until a human acts (the tests-included gate
              looked like the number-two flake in the corpus until one log
              was opened: it fails by design when a PR has no tests, then a
              maintainer labels and re-runs)
  infra     - the machine, not the test: runner arch mismatch, mirror
              failures, VM bring-up
  no-log    - conclusion=failure but no log survives; a categoriser must
              count these, not guess
  unknown   - everything else, listed loudest: these are exactly the ones
              a human must open

An optional local-model hook can take a shot at "unknown" blocks, but it
only ever sees a pre-extracted snippet and its answer lands in a separate
field - rules are never overridden by a model guess.

The rules themselves live in the active profile. ``no-log`` and the two
``unknown`` reasons do not: a missing log is counted, not guessed, whichever
profile is selected.
"""

from .profile import active
from .types import Corpus


def classify(sig: str | None, raw: str = "") -> tuple[str, str]:
    if sig is None:
        return "no-log", "no retrievable log"
    text = sig or raw
    if not text:
        return "unknown", "no framework marker matched"
    for rule in active().rules:
        if rule.pattern.search(text):
            return rule.bucket, rule.why
    return "unknown", "no rule matched"


def classify_all(state: Corpus) -> Corpus:
    for flake in state["flakes"]:
        flake["bucket"], flake["why"] = classify(flake.get("sig"), flake.get("raw", ""))
    return state
