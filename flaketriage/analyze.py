"""Model verdicts over pre-extracted evidence. Optional, additive, gated.

The model never sees a raw log. It gets the context block from extract, or
the lines unique to the failing attempt when that pair of logs is still
available. The attempt diff is the stronger of the two. The verdict lands
in flake["model"], a separate field that never overrides the rule bucket,
and it records which of the two inputs it was shown.
"""

import json
from collections.abc import Callable
from typing import cast

from . import model
from .attemptdiff import attempt_evidence
from .paths import resource
from .store import load_state, save_state
from .types import Corpus, Flake, ModelVerdict

EVIDENCE_MODES = ("auto", "context", "diff")


def causes() -> dict[str, str]:
    with resource("causes.json").open(encoding="utf-8") as handle:
        found = json.load(handle).get("causes")
    if not isinstance(found, dict):
        raise TypeError("causes.json has no causes object")
    return {str(key): str(value) for key, value in found.items()}


def build_prompt(evidence: str) -> str:
    listing = "\n".join(f"- {key}: {value}" for key, value in causes().items())
    template = resource("classify.txt").read_text(encoding="utf-8")
    return template.replace("{causes}", listing).replace("{evidence}", evidence)


def select_evidence(state: Corpus, flake: Flake, mode: str) -> tuple[str, str] | None:
    """Return (text, kind), or None when this flake has nothing to send.

    auto prefers a non-empty attempt diff and falls back to the context
    block when the logs are gone. diff never falls back. context never
    calls GitHub.
    """
    if mode not in EVIDENCE_MODES:
        raise ValueError(f"evidence must be one of {', '.join(EVIDENCE_MODES)}")
    context = flake.get("context") or ""
    if mode == "context":
        return (context, "context") if context else None
    diff_text = attempt_evidence(state, flake)
    if diff_text:
        return diff_text, "diff"
    if mode == "diff":
        return None
    return (context, "context") if context else None


def _pending(flake: Flake, mode: str) -> bool:
    if "model" in flake:
        return False
    if mode == "context":
        return bool(flake.get("context"))
    return bool(flake.get("context") or flake.get("job_id"))


def _eligible(flakes: list[Flake], min_count: int) -> list[Flake]:
    if min_count <= 1:
        return flakes
    counts: dict[str, int] = {}
    for flake in flakes:
        sig = flake.get("sig")
        if isinstance(sig, str) and sig:
            counts[sig] = counts.get(sig, 0) + 1
    return [flake for flake in flakes if counts.get(flake.get("sig") or "", 0) >= min_count]


def analyze(
    limit: int | None = None,
    min_count: int = 1,
    log: Callable[..., None] = print,
    evidence: str = "auto",
) -> Corpus:
    """Write verdicts onto flakes that do not have one yet.

    Saves after every tenth verdict and again at the end. If a call fails
    after some verdicts were produced, those verdicts are saved before the
    error propagates. A failure before the first verdict does not rewrite
    the corpus. min_count skips a signature seen fewer times than that;
    the default, 1, keeps every signature.
    """
    if evidence not in EVIDENCE_MODES:
        raise ValueError(f"evidence must be one of {', '.join(EVIDENCE_MODES)}")
    if min_count < 1:
        raise ValueError("min_count must be >= 1")
    state = load_state()
    flakes = _eligible(state["flakes"], min_count)
    if not any(_pending(flake, evidence) for flake in flakes):
        log(f"done: 0 flakes analyzed with {model.model_name()}")
        return state

    done = 0
    n_diff = 0
    n_context = 0
    try:
        # A dead endpoint has to fail before any GitHub call. context mode
        # never calls GitHub, so the chat request itself is the check.
        if evidence != "context":
            model.ensure_available()
        for flake in flakes:
            if "model" in flake:
                continue
            if limit and done >= limit:
                break
            selected = select_evidence(state, flake, evidence)
            if selected is None:
                continue
            text, kind = selected
            raw = model.chat(build_prompt(text))
            verdict = model.verify_deciding_line(model.parse_verdict(raw or "", causes()), text)
            verdict["model"] = model.model_name()
            verdict["evidence"] = kind
            flake["model"] = cast(ModelVerdict, verdict)
            done += 1
            if kind == "diff":
                n_diff += 1
            else:
                n_context += 1
            if done % 10 == 0:
                save_state(state)
                log(f"  {done} analyzed")
    except Exception:
        if done:
            save_state(state)
        raise
    if done:
        save_state(state)
    log(
        f"done: {done} flakes analyzed with {model.model_name()} "
        f"({n_diff} from the attempt diff, {n_context} from context)"
    )
    return state
