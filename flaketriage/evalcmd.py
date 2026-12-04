"""Measure the model against hand labels. One command, per-class breakdown.

data/labels.json holds blind hand labels: signature -> cause, written by a
person from the evidence before seeing any model output. The number this
prints is the only honest answer to "is a small local model good enough" -
and if a prompt tweak helps or hurts, this is how a maintainer finds out.
"""

import collections
import json
from collections.abc import Callable

from . import model
from .analyze import build_prompt, causes
from .paths import labels_path
from .store import load_state


def run(log: Callable[..., None] = print) -> tuple[int, int] | None:
    path = labels_path()
    if not path.is_file():
        log("no data/labels.json yet - label some signatures first")
        return None
    with path.open(encoding="utf-8") as handle:
        labels = json.load(handle)["labels"]
    state = load_state()
    by_sig = {}
    for flake in state["flakes"]:
        sig = flake.get("sig")
        if sig and flake.get("context") and sig not in by_sig:
            by_sig[sig] = flake
    cause_list = causes()
    total = agree = 0
    pairs: collections.Counter[tuple[str, str]] = collections.Counter()
    for sig, want in labels.items():
        labelled = by_sig.get(sig)
        if not labelled:
            continue
        text = model.chat(build_prompt(labelled["context"]))
        got = model.parse_verdict(text or "", cause_list)["cause"]
        total += 1
        agree += got == want
        pairs[(want, got)] += 1
        mark = "ok " if got == want else "MISS"
        log(f"  {mark} want={want:16s} got={got:16s} {sig[:56]}")
    if total:
        # abstention-aware, the SimpleQA shape: an honest unknown is neither
        # right nor wrong, so report coverage and accuracy-given-attempted
        # separately instead of letting unknowns pollute either number
        attempted = sum(count for (_want, got), count in pairs.items() if got != "unknown")
        correct = sum(
            count for (want, got), count in pairs.items() if want == got and got != "unknown"
        )
        coverage = attempted / total
        accuracy = correct / attempted if attempted else 0.0
        log(f"\n{model.MODEL}: {agree}/{total} agree ({100 * agree // total}%)")
        log(f"  coverage {coverage:.0%} (answered), accuracy-given-attempted {accuracy:.0%}")
        misses = [(want, got, count) for (want, got), count in pairs.items() if want != got]
        for want, got, count in sorted(misses, key=lambda item: -item[2]):
            log(f"  confused {want} -> {got} x{count}")
    return agree, total
