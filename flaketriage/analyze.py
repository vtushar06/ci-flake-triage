"""Model verdicts over pre-extracted evidence. Optional, additive, gated.

The model never sees a raw log: it gets the context block from extract, or
the attempt diff when one is available (stronger evidence - lines unique to
the failing run). Its verdict lands in flake["model"], a separate field
that never overrides the rule bucket, and reports label it unverified.
"""

import json
from collections.abc import Callable
from typing import cast

from . import model
from .paths import resource
from .store import load_state, save_state
from .types import Corpus, ModelVerdict


def causes() -> dict[str, str]:
    with resource("causes.json").open(encoding="utf-8") as handle:
        return json.load(handle)["causes"]


def build_prompt(evidence: str) -> str:
    listing = "\n".join(f"- {key}: {value}" for key, value in causes().items())
    template = resource("classify.txt").read_text(encoding="utf-8")
    return template.replace("{causes}", listing).replace("{evidence}", evidence)


def analyze(
    limit: int | None = None,
    min_count: int = 1,
    log: Callable[..., None] = print,
) -> Corpus:
    state = load_state()
    done = 0
    for flake in state["flakes"]:
        if "model" in flake or not flake.get("context"):
            continue
        if limit and done >= limit:
            break
        text = model.chat(build_prompt(flake["context"]))
        verdict = model.parse_verdict(text or "", causes())
        checked = model.verify_deciding_line(verdict, flake["context"])
        checked["model"] = model.MODEL
        flake["model"] = cast(ModelVerdict, checked)
        done += 1
        if done % 10 == 0:
            save_state(state)
            log(f"  {done} analyzed")
    save_state(state)
    log(f"done: {done} flakes analyzed with {model.MODEL}")
    return state
