"""Measure the model against hand labels.

data/labels.json holds blind hand labels: signature -> cause, written by a
person from the evidence before seeing any model output. score() is the
pure part of that measurement, so the numbers can be pinned without a model
and a prompt tweak can be judged by rerunning the command.

Agreement counts every want==got pair, including an honest unknown matched
to unknown. Coverage and accuracy-given-attempted ignore predictions of
unknown, so an abstention does not look like a wrong cause. Per-class
precision and recall use the ordinary counts: a prediction of unknown is a
false negative for the wanted class and a false positive for unknown.
"""

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import model
from .analyze import build_prompt, causes, select_evidence
from .paths import labels_path
from .store import load_state
from .types import Corpus, Flake

Log = Callable[..., None]


def _pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.0%}"


def score(rows: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """Precision, recall and the abstention split for fixed verdict pairs.

    Each row needs "want" and "got". "sig" and "evidence" are copied through
    so a report can show what was scored. This does not read the corpus and
    does not call a model.
    """
    stored: list[dict[str, Any]] = []
    agree = 0
    attempted = 0
    correct_attempted = 0
    labels: set[str] = set()
    counts: Counter[tuple[str, str]] = Counter()
    for row in rows:
        want = row["want"]
        got = row["got"]
        labels.add(want)
        labels.add(got)
        counts[(want, got)] += 1
        matched = want == got
        agree += int(matched)
        if got != "unknown":
            attempted += 1
            correct_attempted += int(matched)
        stored.append(
            {
                "sig": row.get("sig", ""),
                "want": want,
                "got": got,
                "evidence": row.get("evidence", ""),
                "ok": matched,
            }
        )
    total = len(stored)
    per_class: dict[str, dict[str, Any]] = {}
    for cause in sorted(labels):
        tp = counts[(cause, cause)]
        support = sum(count for (want, _got), count in counts.items() if want == cause)
        predicted = sum(count for (_want, got), count in counts.items() if got == cause)
        per_class[cause] = {
            "precision": (tp / predicted) if predicted else None,
            "recall": (tp / support) if support else None,
            "support": support,
            "tp": tp,
            "fp": predicted - tp,
            "fn": support - tp,
        }
    confusion: list[dict[str, Any]] = [
        {"want": want, "got": got, "n": count}
        for (want, got), count in counts.items()
        if want != got
    ]
    confusion.sort(key=lambda item: (-int(item["n"]), str(item["want"]), str(item["got"])))
    return {
        "total": total,
        "agree": agree,
        "agreement": (agree / total) if total else 0.0,
        "coverage": (attempted / total) if total else 0.0,
        "accuracy_given_attempted": (correct_attempted / attempted) if attempted else 0.0,
        "per_class": per_class,
        "confusion": confusion,
        "rows": stored,
    }


def format_report(result: Mapping[str, Any]) -> str:
    """The text a maintainer reads. One line per row, then the rates."""
    lines: list[str] = []
    for row in result["rows"]:
        flag = "ok " if row["ok"] else "MISS"
        used = row.get("evidence") or "-"
        lines.append(
            f"  {flag} want={row['want']:16s} got={row['got']:16s} "
            f"evidence={used:8s} {str(row['sig'])[:56]}"
        )
    total = int(result["total"])
    if not total:
        lines.append("0 labelled signatures had evidence")
        return "\n".join(lines)
    name = result.get("model") or model.model_name()
    agree = int(result["agree"])
    lines.append("")
    lines.append(f"{name}: {agree}/{total} agree ({100 * agree // total}%)")
    lines.append(
        "  coverage {cov:.0%} (answered), accuracy-given-attempted {aga:.0%}".format(
            cov=float(result["coverage"]),
            aga=float(result["accuracy_given_attempted"]),
        )
    )
    per_class: Mapping[str, Mapping[str, Any]] = result["per_class"]
    for cause in sorted(per_class):
        stats = per_class[cause]
        lines.append(
            f"  {cause} precision {_pct(stats['precision'])} "
            f"recall {_pct(stats['recall'])} (support {stats['support']})"
        )
    for item in result["confusion"]:
        lines.append(f"  confused {item['want']} -> {item['got']} x{item['n']}")
    return "\n".join(lines)


def format_json(result: Mapping[str, Any]) -> str:
    return json.dumps(result, indent=2, sort_keys=True) + "\n"


def _first_with_context(flakes: Sequence[Flake]) -> dict[str, Flake]:
    found: dict[str, Flake] = {}
    for flake in flakes:
        sig = flake.get("sig")
        if sig and flake.get("context") and sig not in found:
            found[sig] = flake
    return found


def _needs_model(flakes: Sequence[Flake], labels: Mapping[str, str], evidence: str) -> bool:
    by_sig = _first_with_context(flakes)
    for sig in labels:
        flake = by_sig.get(sig)
        if flake is None:
            continue
        if evidence == "context" or flake.get("context") or flake.get("job_id"):
            return True
    return False


def collect(
    state: Corpus, labels: Mapping[str, str], *, evidence: str = "context"
) -> list[dict[str, str]]:
    """Ask the model once per labelled signature and record the evidence used."""
    by_sig = _first_with_context(state["flakes"])
    known = causes()
    rows: list[dict[str, str]] = []
    for sig, want in labels.items():
        flake = by_sig.get(sig)
        if flake is None:
            continue
        selected = select_evidence(state, flake, evidence)
        if selected is None:
            continue
        text, kind = selected
        raw = model.chat(build_prompt(text))
        got = model.verify_deciding_line(model.parse_verdict(raw or "", known), text)
        rows.append({"sig": sig, "want": str(want), "got": got["cause"], "evidence": kind})
    return rows


def run(
    log: Log = print,
    *,
    as_json: bool = False,
    evidence: str = "context",
) -> tuple[int, int] | None:
    """Score the current model against data/labels.json.

    Returns (agree, total), or None when there is no label file. The default
    evidence is the stored context block, so this keeps working after the
    job logs have expired. Prints JSON when as_json is set.
    """
    path = labels_path()
    if not path.is_file():
        message = "no data/labels.json yet - label some signatures first"
        log(json.dumps({"error": message}) if as_json else message)
        return None
    with path.open(encoding="utf-8") as handle:
        labels = json.load(handle)["labels"]
    state = load_state()
    if evidence != "context" and _needs_model(state["flakes"], labels, evidence):
        model.ensure_available()
    rows = collect(state, labels, evidence=evidence)
    result = score(rows)
    result["model"] = model.model_name()
    if as_json or result["total"]:
        log(format_json(result) if as_json else format_report(result))
    return int(result["agree"]), int(result["total"])
