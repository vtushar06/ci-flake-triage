"""Quarantine rules loaded from a TOML file.

A policy says when a job's signature should be quarantined, released,
ignored, or only reported. Rules are scoped by job, path, signature, and
bucket. The most specific firing rule wins, and a later rule wins a tie.
That is how a per-job override replaces the baseline, and how a clean-run
rule declared after the rate rule can take a signature back off the list.

The rate is confirmed flakes for that job and signature divided by dated
workflow runs in the rule's window. The corpus does not record how often
the test itself ran. ``clean runs`` are workflow runs dated strictly after
the signature's last occurrence on that job, so a run on the same day as
the last flake is not yet clean.

``explain`` prints every rule that matched the scope, including the ones
that did not fire. ``check`` uses the same text and is the failing command
when a quarantine or a release would change the list.
"""

from __future__ import annotations

import json
import math
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .classify import classify
from .globmatch import (
    GlobError,
    compile_path,
    compile_text,
    match_path,
    match_text,
    normalize_repo_path,
)
from .match import match as match_signatures
from .owners import (
    Codeowners,
    CodeownersError,
    load_codeowners,
    owner_token_ok,
    resolve_codeowners_file,
)
from .paths import data_dir
from .profile import KNOWN_BUCKETS
from .providers.links import issue_url, job_url
from .quarantine import VERSION as QUARANTINE_VERSION
from .quarantine import Audit, Document, Entry, Finding

POLICY_VERSION = 1
SEVERITIES: tuple[str, ...] = ("info", "low", "medium", "high", "critical")
ACTIONS: frozenset[str] = frozenset({"quarantine", "release", "ignore", "notify"})
WHENS: frozenset[str] = frozenset({"rate", "clean", "always"})
ANCHORS: frozenset[str] = frozenset({"horizon", "today"})
_BUCKETS: frozenset[str] = frozenset(KNOWN_BUCKETS)
_WHEN_FOR_ACTION = {
    "quarantine": "rate",
    "release": "clean",
    "ignore": "always",
    "notify": "rate",
}
_ACTION_ORDER = {"quarantine": 0, "release": 1, "notify": 2, "ignore": 3, "hold": 4}
_RATE_KEYS = frozenset({"min_rate", "min_count", "window_runs", "window_days"})
_TOP_KEYS = frozenset({"version", "defaults", "owners", "bindings", "rules"})
_DEFAULT_KEYS = frozenset(
    {
        "min_count",
        "min_rate",
        "window_runs",
        "window_days",
        "ttl_days",
        "clean_runs",
        "quiet_days",
        "severity",
        "buckets",
        "limit",
        "anchor",
    }
)
_OWNER_KEYS = frozenset({"file", "fallback", "required"})
_BINDING_KEYS = frozenset({"signature", "job", "paths"})
_RULE_KEYS = frozenset(
    {
        "name",
        "action",
        "when",
        "jobs",
        "paths",
        "signatures",
        "buckets",
        "min_count",
        "min_rate",
        "window_runs",
        "window_days",
        "clean_runs",
        "severity",
        "ttl_days",
        "note",
    }
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_REPO_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")
_PATH_FIELDS = ("path", "file", "test_path")


class PolicyError(Exception):
    """The policy file or the corpus cannot be evaluated.

    The message is one or more lines. Each line names the file and the
    field, so a broken override does not have to be found by deleting
    rules until the command succeeds.
    """


@dataclass(frozen=True)
class Defaults:
    min_count: int = 5
    min_rate: float = 0.005
    window_runs: int = 0
    window_days: int = 0
    ttl_days: int = 14
    clean_runs: int = 10
    quiet_days: int = 21
    severity: str = "medium"
    buckets: tuple[str, ...] = ("test", "unknown")
    limit: int = 20
    anchor: str = "horizon"


@dataclass(frozen=True)
class OwnersConfig:
    file: str = "CODEOWNERS"
    fallback: tuple[str, ...] = ()
    required: bool = False


@dataclass(frozen=True)
class Binding:
    """Attach literal paths to subjects the corpus does not already path."""

    signature: str | None
    job: str | None
    paths: tuple[str, ...]
    index: int


@dataclass(frozen=True)
class Rule:
    name: str
    action: str
    when: str
    index: int
    jobs: tuple[str, ...]
    paths: tuple[str, ...]
    signatures: tuple[str, ...]
    buckets: tuple[str, ...] | None
    min_count: int | None
    min_rate: float | None
    window_runs: int | None
    window_days: int | None
    clean_runs: int | None
    severity: str | None
    ttl_days: int | None
    note: str


@dataclass(frozen=True)
class Policy:
    version: int
    defaults: Defaults
    owners: OwnersConfig
    bindings: tuple[Binding, ...]
    rules: tuple[Rule, ...]
    source: str
    source_dir: Path


# Display window for a subject no rule fired on. Every threshold is
# inherited from Defaults, so a losing rule's own window cannot leak in.
_INHERITED = Rule(
    name="",
    action="quarantine",
    when="rate",
    index=-1,
    jobs=(),
    paths=(),
    signatures=(),
    buckets=None,
    min_count=None,
    min_rate=None,
    window_runs=None,
    window_days=None,
    clean_runs=None,
    severity=None,
    ttl_days=None,
    note="",
)


@dataclass(frozen=True)
class Tracked:
    """A signature already on a quarantine list, used for release."""

    signature: str
    jobs: tuple[str, ...]
    bucket: str


@dataclass(frozen=True)
class RuleView:
    name: str
    index: int
    action: str
    when: str
    specificity: int
    fired: bool
    why: str


@dataclass(frozen=True)
class Decision:
    job: str
    signature: str
    bucket: str
    action: str
    severity: str
    rule: str | None
    rule_index: int | None
    when: str | None
    specificity: int
    why: str
    owners: tuple[str, ...]
    owner_notes: tuple[str, ...]
    paths: tuple[str, ...]
    count: int
    runs: int
    rate: float
    clean_runs: int
    window_start: date | None
    window_end: date | None
    first_seen: date | None
    last_seen: date | None
    considered: tuple[RuleView, ...]
    outranked: tuple[str, ...]
    note: str
    rerun: int
    corroborated: int
    links: tuple[str, ...]
    ttl_days: int
    repo: str | None
    workflow: str | None


@dataclass(frozen=True)
class Evaluation:
    source: str
    anchor: date | None
    anchor_mode: str
    runs: int
    rule_count: int
    decisions: tuple[Decision, ...]
    notes: tuple[str, ...]

    def summary(self) -> dict[str, int]:
        counts = {name: 0 for name in (*_ACTION_ORDER,)}
        for decision in self.decisions:
            counts[decision.action] = counts.get(decision.action, 0) + 1
        counts["subjects"] = len(self.decisions)
        return counts

    def actionable(self) -> int:
        """Quarantine and release change who is skipped. The others do not."""
        return sum(1 for decision in self.decisions if decision.action in {"quarantine", "release"})


@dataclass(frozen=True)
class _Run:
    run_id: str
    day: date


@dataclass(frozen=True)
class _Occ:
    signature: str
    job: str
    day: date
    run_id: str
    job_id: str
    raw: str
    oracle: str
    paths: tuple[str, ...]
    web_url: str


@dataclass(frozen=True)
class _Series:
    job: str
    signature: str
    bucket: str
    paths: tuple[str, ...]
    occurrences: tuple[_Occ, ...]
    owners: tuple[str, ...]
    owner_notes: tuple[str, ...]
    tracked: bool


@dataclass(frozen=True)
class _Stats:
    count: int
    runs: int
    rate: float
    clean_runs: int
    window_start: date | None
    window_end: date | None
    first_seen: date | None
    last_seen: date | None
    rerun: int
    corroborated: int
    links: tuple[str, ...]


class _Errors:
    def __init__(self, source: str) -> None:
        self.source = source
        self.items: list[str] = []

    def add(self, message: str) -> None:
        self.items.append(f"{self.source}: {message}")

    def raise_if_any(self) -> None:
        if self.items:
            raise PolicyError("\n".join(self.items))


def load_policy(path: Path) -> Policy:
    """Read and validate ``path``. Semantic problems are collected."""
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise PolicyError(f"{source}: not valid UTF-8") from exc
    except OSError as exc:
        raise PolicyError(f"{source}: {exc.strerror or exc}") from exc
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError(f"{source}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyError(f"{source}: the document must be a TOML table")
    errors = _Errors(source)
    policy = _parse_root(raw, errors, source=source, source_dir=path.parent)
    errors.raise_if_any()
    assert policy is not None
    return policy


def overridden(
    policy: Policy,
    *,
    min_count: int | None = None,
    min_rate: float | None = None,
    window_runs: int | None = None,
    window_days: int | None = None,
    ttl_days: int | None = None,
    clean_runs: int | None = None,
    quiet_days: int | None = None,
    severity: str | None = None,
    buckets: frozenset[str] | tuple[str, ...] | None = None,
    limit: int | None = None,
    anchor: str | None = None,
) -> Policy:
    """Replace defaults the caller set. A rule that set its own value keeps it."""
    current = policy.defaults
    next_count = current.min_count
    next_rate = current.min_rate
    next_window_runs = current.window_runs
    next_window_days = current.window_days
    next_ttl = current.ttl_days
    next_clean = current.clean_runs
    next_quiet = current.quiet_days
    next_severity = current.severity
    next_buckets = current.buckets
    next_limit = current.limit
    next_anchor = current.anchor
    if min_count is not None:
        _check_override_int("min_count", min_count, minimum=1)
        next_count = min_count
    if min_rate is not None:
        if isinstance(min_rate, bool) or not isinstance(min_rate, (int, float)):
            raise PolicyError("min_rate must be between 0 and 1")
        if not math.isfinite(float(min_rate)) or not 0 <= float(min_rate) <= 1:
            raise PolicyError("min_rate must be between 0 and 1")
        next_rate = float(min_rate)
    if window_runs is not None:
        _check_override_int("window_runs", window_runs, minimum=0)
        next_window_runs = window_runs
    if window_days is not None:
        _check_override_int("window_days", window_days, minimum=0)
        next_window_days = window_days
    if ttl_days is not None:
        _check_override_int("ttl_days", ttl_days, minimum=1)
        next_ttl = ttl_days
    if clean_runs is not None:
        _check_override_int("clean_runs", clean_runs, minimum=1)
        next_clean = clean_runs
    if quiet_days is not None:
        _check_override_int("quiet_days", quiet_days, minimum=1)
        next_quiet = quiet_days
    if severity is not None:
        if severity not in SEVERITIES:
            raise PolicyError(f"unknown severity {severity!r}")
        next_severity = severity
    if buckets is not None:
        names = tuple(sorted(buckets))
        if not names:
            raise PolicyError("buckets must not be empty")
        unknown = [name for name in names if name not in _BUCKETS]
        if unknown:
            known = ", ".join(sorted(_BUCKETS))
            raise PolicyError(f"unknown bucket {unknown[0]!r}; known buckets: {known}")
        next_buckets = names
    if limit is not None:
        _check_override_int("limit", limit, minimum=0)
        next_limit = limit
    if anchor is not None:
        if anchor not in ANCHORS:
            raise PolicyError("anchor must be 'horizon' or 'today'")
        next_anchor = anchor
    return replace(
        policy,
        defaults=replace(
            current,
            min_count=next_count,
            min_rate=next_rate,
            window_runs=next_window_runs,
            window_days=next_window_days,
            ttl_days=next_ttl,
            clean_runs=next_clean,
            quiet_days=next_quiet,
            severity=next_severity,
            buckets=next_buckets,
            limit=next_limit,
            anchor=next_anchor,
        ),
    )


def evaluate(
    policy: Policy,
    state: Mapping[str, Any],
    *,
    today: date,
    tracked: Sequence[Tracked] | None = None,
) -> Evaluation:
    """Decide one action per job and signature.

    ``tracked`` is the quarantine file already in force. A release rule
    can fire for a signature that is on that list even when the corpus
    no longer contains it. Passing it does not make a rate rule fire.
    """
    today = _as_date(today, "today")
    state = _as_mapping(state)
    runs = _read_runs(state)
    occurrences = _read_occurrences(state)
    repo = _optional_text(state.get("repo"), "corpus repo")
    workflow = _optional_text(state.get("workflow"), "corpus workflow")
    provider = _optional_text(state.get("provider"), "corpus provider") or "github"
    endpoint = _optional_text(state.get("endpoint"), "corpus endpoint")
    horizon = max((item.day for item in occurrences), default=None)
    if policy.defaults.anchor == "horizon":
        anchor: date | None = horizon
    else:
        anchor = today
    visible = tuple(item for item in occurrences if anchor is None or item.day <= anchor)
    codeowners, notes = _load_owners(policy)
    tracked_rows = tuple(tracked or ())
    series = _series(
        policy,
        visible,
        codeowners=codeowners,
        fallback=policy.owners.fallback,
        tracked=tracked_rows,
        anchor=anchor,
    )
    all_ids = frozenset(run.run_id for run in runs)
    up_to_anchor = tuple(run for run in runs if anchor is None or run.day <= anchor)
    decisions: list[Decision] = []
    for subject in series:
        decisions.append(
            _decide(
                policy,
                subject,
                runs=up_to_anchor,
                all_ids=all_ids,
                anchor=anchor,
                repo=repo,
                workflow=workflow,
                provider=provider,
                endpoint=endpoint,
            )
        )
    decisions.sort(key=lambda item: (item.job, _ACTION_ORDER[item.action], item.signature))
    return Evaluation(
        source=policy.source,
        anchor=anchor,
        anchor_mode=policy.defaults.anchor,
        runs=len(up_to_anchor),
        rule_count=len(policy.rules),
        decisions=tuple(decisions),
        notes=tuple(notes),
    )


def format_text(evaluation: Evaluation) -> str:
    """The report ``policy check`` and ``policy explain`` print."""
    counts = evaluation.summary()
    if evaluation.anchor is None:
        anchor = "none (corpus has no extracted signature)"
    else:
        anchor = f"{evaluation.anchor.isoformat()} ({evaluation.anchor_mode})"
    lines = [
        (
            f"{evaluation.source}: {evaluation.rule_count} "
            f"{_noun(evaluation.rule_count, 'rule')}, "
            f"anchor {anchor}, "
            f"{evaluation.runs} {_noun(evaluation.runs, 'run')} on or before the anchor"
        ),
        (
            f"subjects {counts['subjects']}: "
            f"{counts['quarantine']} quarantine, {counts['release']} release, "
            f"{counts['notify']} notify, {counts['ignore']} ignore, {counts['hold']} hold"
        ),
    ]
    for note in evaluation.notes:
        lines.append(f"note: {note}")
    if not evaluation.decisions:
        lines.append("no subject matched the corpus or the quarantine file")
        return "\n".join(lines) + "\n"
    current: str | None = None
    for decision in evaluation.decisions:
        if decision.job != current:
            current = decision.job
            lines.append("")
            lines.append(f"job {_one_line(decision.job) or '(unnamed)'}")
        lines.extend(_decision_lines(decision))
    return "\n".join(lines) + "\n"


def format_json(evaluation: Evaluation) -> str:
    """Machine-readable form of :func:`format_text`. Keys are sorted."""
    jobs: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for decision in evaluation.decisions:
        if current is None or current["job"] != decision.job:
            current = {"job": decision.job, "subjects": []}
            jobs.append(current)
        current["subjects"].append(_decision_json(decision))
    payload = {
        "anchor": evaluation.anchor.isoformat() if evaluation.anchor else None,
        "anchor_mode": evaluation.anchor_mode,
        "jobs": jobs,
        "notes": list(evaluation.notes),
        "rule_count": evaluation.rule_count,
        "runs": evaluation.runs,
        "source": evaluation.source,
        "summary": evaluation.summary(),
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def quarantine_document(
    policy: Policy,
    state: Mapping[str, Any],
    *,
    today: date,
    issues: Sequence[Mapping[str, Any]] | None = None,
) -> Document:
    """Build the quarantine file from rules whose winning action is quarantine.

    One row per signature. Jobs that did not win a quarantine stay off
    that row. The row's ``reason`` names the rule, the numbers, and the
    owners; ``expires`` is ``today`` plus the longest ttl among those jobs.
    """
    today = _as_date(today, "today")
    corpus = _as_mapping(state)
    repo = _optional_text(corpus.get("repo"), "corpus repo")
    workflow = _optional_text(corpus.get("workflow"), "corpus workflow")
    provider = _optional_text(corpus.get("provider"), "corpus provider") or "github"
    endpoint = _optional_text(corpus.get("endpoint"), "corpus endpoint")
    evaluation = evaluate(policy, corpus, today=today)
    runs = _read_runs(corpus)
    anchor = evaluation.anchor
    window = _select_window(
        runs,
        anchor,
        policy.defaults.window_days,
        policy.defaults.window_runs,
    )
    if not window:
        raise PolicyError("no dated runs in the policy window; cannot write a quarantine list")
    grouped: dict[str, list[Decision]] = {}
    for decision in evaluation.decisions:
        if decision.action == "quarantine":
            grouped.setdefault(decision.signature, []).append(decision)
    rows = [_group_entry(signature, items, today) for signature, items in grouped.items()]
    rows.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3].signature))
    limit = policy.defaults.limit
    if limit > 0:
        rows = rows[:limit]
    entries = _with_issues(
        tuple(item[3] for item in rows),
        issues,
        repo,
        provider=provider,
        endpoint=endpoint,
    )
    return Document(
        version=QUARANTINE_VERSION,
        generated=today,
        repo=repo,
        workflow=workflow,
        window_start=window[0].day,
        window_end=window[-1].day,
        runs=len(window),
        min_count=policy.defaults.min_count,
        min_rate=policy.defaults.min_rate,
        ttl_days=policy.defaults.ttl_days,
        quiet_days=policy.defaults.quiet_days,
        limit=policy.defaults.limit,
        buckets=tuple(sorted(policy.defaults.buckets)),
        entries=entries,
    )


def adjust_audit(result: Audit, evaluation: Evaluation) -> Audit:
    """Mark an otherwise-OK row RELEASE or IGNORE when the policy says so.

    Expiry and quiet are left as ``audit`` reported them. A signature that
    is still quarantined on any job stays OK: the list is one row per
    signature, and one job that still trips the rate keeps the skip.
    """
    by_signature: dict[str, list[Decision]] = {}
    for decision in evaluation.decisions:
        by_signature.setdefault(decision.signature, []).append(decision)
    findings: list[Finding] = []
    for finding in result.findings:
        findings.append(_adjust_finding(finding, by_signature.get(finding.signature, ())))
    return Audit(
        findings=tuple(findings),
        horizon=result.horizon,
        quiet_days=result.quiet_days,
        today=result.today,
    )


def tracked_from_document(document: Document) -> tuple[Tracked, ...]:
    """Signatures a quarantine file already lists, for release decisions."""
    rows: list[Tracked] = []
    for entry in document.entries:
        bucket = entry.bucket if entry.bucket in _BUCKETS else ""
        rows.append(Tracked(signature=entry.signature, jobs=entry.jobs, bucket=bucket))
    return tuple(rows)


# --- load ------------------------------------------------------------------


def _parse_root(
    raw: Mapping[str, Any],
    errors: _Errors,
    *,
    source: str,
    source_dir: Path,
) -> Policy | None:
    _unknown(raw, _TOP_KEYS, errors, where="")
    if "rule" in raw:
        errors.add("unknown key 'rule'; declare rules with [[rules]]")
    if "binding" in raw:
        errors.add("unknown key 'binding'; declare bindings with [[bindings]]")
    version = _int_field(raw.get("version"), "version", errors, minimum=1)
    if version is not None and version != POLICY_VERSION:
        errors.add(f"unsupported policy version {version}")
    defaults = _parse_defaults(raw.get("defaults", {}), errors)
    owners = _parse_owners(raw.get("owners", {}), errors)
    bindings = _parse_bindings(raw.get("bindings", []), errors)
    rules = _parse_rules(raw.get("rules", None), errors)
    if defaults is None or owners is None or bindings is None or rules is None:
        return None
    if version != POLICY_VERSION:
        return None
    return Policy(
        version=POLICY_VERSION,
        defaults=defaults,
        owners=owners,
        bindings=bindings,
        rules=rules,
        source=source,
        source_dir=source_dir,
    )


def _parse_defaults(value: object, errors: _Errors) -> Defaults | None:
    if value is None:
        return Defaults()
    if not isinstance(value, dict):
        errors.add("defaults is not a table")
        return None
    _unknown(value, _DEFAULT_KEYS, errors, where="defaults")
    base = Defaults()
    min_count = _int_field(
        value.get("min_count", base.min_count), "defaults.min_count", errors, minimum=1
    )
    min_rate = _rate_field(value.get("min_rate", base.min_rate), "defaults.min_rate", errors)
    window_runs = _int_field(
        value.get("window_runs", base.window_runs),
        "defaults.window_runs",
        errors,
        minimum=0,
    )
    window_days = _int_field(
        value.get("window_days", base.window_days),
        "defaults.window_days",
        errors,
        minimum=0,
    )
    ttl_days = _int_field(
        value.get("ttl_days", base.ttl_days), "defaults.ttl_days", errors, minimum=1
    )
    clean_runs = _int_field(
        value.get("clean_runs", base.clean_runs), "defaults.clean_runs", errors, minimum=1
    )
    quiet_days = _int_field(
        value.get("quiet_days", base.quiet_days), "defaults.quiet_days", errors, minimum=1
    )
    limit = _int_field(value.get("limit", base.limit), "defaults.limit", errors, minimum=0)
    severity = _choice(
        value.get("severity", base.severity), "defaults.severity", errors, SEVERITIES
    )
    anchor = _choice(
        value.get("anchor", base.anchor), "defaults.anchor", errors, ("horizon", "today")
    )
    buckets = _buckets_field(value.get("buckets", list(base.buckets)), "defaults.buckets", errors)
    if None in (
        min_count,
        min_rate,
        window_runs,
        window_days,
        ttl_days,
        clean_runs,
        quiet_days,
        limit,
        severity,
        anchor,
        buckets,
    ):
        return None
    assert min_count is not None and min_rate is not None
    assert window_runs is not None and window_days is not None
    assert ttl_days is not None and clean_runs is not None and quiet_days is not None
    assert limit is not None and severity is not None and anchor is not None
    assert buckets is not None
    return Defaults(
        min_count=min_count,
        min_rate=min_rate,
        window_runs=window_runs,
        window_days=window_days,
        ttl_days=ttl_days,
        clean_runs=clean_runs,
        quiet_days=quiet_days,
        severity=severity,
        buckets=buckets,
        limit=limit,
        anchor=anchor,
    )


def _parse_owners(value: object, errors: _Errors) -> OwnersConfig | None:
    if value is None:
        return OwnersConfig()
    if not isinstance(value, dict):
        errors.add("owners is not a table")
        return None
    _unknown(value, _OWNER_KEYS, errors, where="owners")
    base = OwnersConfig()
    file_name = value.get("file", base.file)
    if not isinstance(file_name, str) or not file_name.strip() or "\n" in file_name:
        errors.add("owners.file must be a path")
        file_name = base.file
    fallback = _owners_field(value.get("fallback", list(base.fallback)), "owners.fallback", errors)
    required = value.get("required", base.required)
    if not isinstance(required, bool):
        errors.add("owners.required is not a boolean")
        required = base.required
    if fallback is None:
        return None
    return OwnersConfig(file=file_name.strip(), fallback=fallback, required=required)


def _parse_bindings(value: object, errors: _Errors) -> tuple[Binding, ...] | None:
    if value is None:
        return ()
    if not isinstance(value, list):
        errors.add("bindings is not an array of tables")
        return None
    rows: list[Binding] = []
    ok = True
    for index, item in enumerate(value):
        where = f"bindings[{index}]"
        if not isinstance(item, dict):
            errors.add(f"{where} is not a table")
            ok = False
            continue
        _unknown(item, _BINDING_KEYS, errors, where=where)
        signature = _optional_glob(item.get("signature"), f"{where}.signature", errors, kind="text")
        job = _optional_glob(item.get("job"), f"{where}.job", errors, kind="text")
        paths = _literal_paths(item.get("paths"), f"{where}.paths", errors)
        if signature is None and "signature" in item:
            ok = False
        if job is None and "job" in item:
            ok = False
        if paths is None:
            ok = False
            continue
        if not paths:
            errors.add(f"{where}.paths must name at least one path")
            ok = False
            continue
        if signature is None and job is None:
            errors.add(
                f"{where} needs a signature or a job, otherwise it would match every subject"
            )
            ok = False
            continue
        rows.append(Binding(signature=signature, job=job, paths=paths, index=index))
    if not ok:
        return None
    return tuple(rows)


def _parse_rules(value: object, errors: _Errors) -> tuple[Rule, ...] | None:
    if value is None:
        errors.add("rules is required; declare at least one [[rules]] table")
        return None
    if not isinstance(value, list):
        errors.add("rules is not an array of tables")
        return None
    if not value:
        errors.add("rules is empty; declare at least one [[rules]] table")
        return None
    rows: list[Rule] = []
    names: dict[str, int] = {}
    ok = True
    for index, item in enumerate(value):
        where = f"rules[{index}]"
        if not isinstance(item, dict):
            errors.add(f"{where} is not a table")
            ok = False
            continue
        rule = _parse_rule(item, index, errors)
        if rule is None:
            ok = False
            continue
        previous = names.get(rule.name)
        if previous is not None:
            errors.add(f"{where} name {rule.name!r} repeats rules[{previous}]")
            ok = False
            continue
        names[rule.name] = index
        rows.append(rule)
    if not ok:
        return None
    return tuple(rows)


def _parse_rule(item: Mapping[str, Any], index: int, errors: _Errors) -> Rule | None:
    where = f"rules[{index}]"
    _unknown(item, _RULE_KEYS, errors, where=where)
    name = item.get("name")
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        errors.add(f"{where}.name must be a short identifier (letters, digits, '.', '_', '-')")
        name = None
    action, when = _action_and_when(item, where, errors)
    if when is not None:
        _reject_unused(item, where, when, errors)
    jobs = (
        _glob_list(item.get("jobs"), f"{where}.jobs", errors, kind="text") if "jobs" in item else ()
    )
    paths = (
        _glob_list(item.get("paths"), f"{where}.paths", errors, kind="path")
        if "paths" in item
        else ()
    )
    signatures = (
        _glob_list(item.get("signatures"), f"{where}.signatures", errors, kind="text")
        if "signatures" in item
        else ()
    )
    buckets: tuple[str, ...] | None
    if "buckets" in item:
        buckets = _buckets_field(item.get("buckets"), f"{where}.buckets", errors)
    else:
        buckets = None
    min_count = (
        _int_field(item.get("min_count"), f"{where}.min_count", errors, minimum=1)
        if "min_count" in item
        else None
    )
    min_rate = (
        _rate_field(item.get("min_rate"), f"{where}.min_rate", errors)
        if "min_rate" in item
        else None
    )
    window_runs = (
        _int_field(item.get("window_runs"), f"{where}.window_runs", errors, minimum=0)
        if "window_runs" in item
        else None
    )
    window_days = (
        _int_field(item.get("window_days"), f"{where}.window_days", errors, minimum=0)
        if "window_days" in item
        else None
    )
    clean_runs = (
        _int_field(item.get("clean_runs"), f"{where}.clean_runs", errors, minimum=1)
        if "clean_runs" in item
        else None
    )
    severity = (
        _choice(item.get("severity"), f"{where}.severity", errors, SEVERITIES)
        if "severity" in item
        else None
    )
    ttl_days = (
        _int_field(item.get("ttl_days"), f"{where}.ttl_days", errors, minimum=1)
        if "ttl_days" in item
        else None
    )
    note = ""
    if "note" in item:
        raw_note = item.get("note")
        if not isinstance(raw_note, str):
            errors.add(f"{where}.note is not a string")
        elif len(raw_note) > 500:
            errors.add(f"{where}.note is longer than 500 characters")
        else:
            note = raw_note
    failed = name is None or action is None or when is None
    for present, parsed in (
        ("jobs", jobs),
        ("paths", paths),
        ("signatures", signatures),
        ("buckets", buckets),
        ("min_count", min_count),
        ("min_rate", min_rate),
        ("window_runs", window_runs),
        ("window_days", window_days),
        ("clean_runs", clean_runs),
        ("severity", severity),
        ("ttl_days", ttl_days),
    ):
        if present in item and parsed is None:
            failed = True
    if failed or name is None or action is None or when is None:
        return None
    assert jobs is not None and paths is not None and signatures is not None
    return Rule(
        name=name,
        action=action,
        when=when,
        index=index,
        jobs=jobs,
        paths=paths,
        signatures=signatures,
        buckets=buckets,
        min_count=min_count,
        min_rate=min_rate,
        window_runs=window_runs,
        window_days=window_days,
        clean_runs=clean_runs,
        severity=severity,
        ttl_days=ttl_days,
        note=note,
    )


def _action_and_when(
    item: Mapping[str, Any], where: str, errors: _Errors
) -> tuple[str | None, str | None]:
    """Missing action or when is filled in from the other.

    A rule that names neither is a rate quarantine, which is the common
    case. ``when = "clean"`` with no action is a release. An explicit
    value that is not in the set is an error and is not guessed over.
    """
    known_actions = tuple(sorted(ACTIONS))
    known_whens = tuple(sorted(WHENS))
    if "action" not in item and "when" not in item:
        return "quarantine", "rate"
    if "action" not in item:
        when = _choice(item.get("when"), f"{where}.when", errors, known_whens)
        if when is None:
            return None, None
        return {"rate": "quarantine", "clean": "release", "always": "ignore"}[when], when
    if "when" not in item:
        action = _choice(item.get("action"), f"{where}.action", errors, known_actions)
        if action is None:
            return None, None
        return action, _WHEN_FOR_ACTION[action]
    action = _choice(item.get("action"), f"{where}.action", errors, known_actions)
    when = _choice(item.get("when"), f"{where}.when", errors, known_whens)
    return action, when


def _reject_unused(item: Mapping[str, Any], where: str, when: str, errors: _Errors) -> None:
    if when == "always":
        extra = sorted((_RATE_KEYS | {"clean_runs"}) & set(item))
    elif when == "rate":
        extra = ["clean_runs"] if "clean_runs" in item else []
    else:
        extra = sorted(_RATE_KEYS & set(item))
    for key in extra:
        errors.add(f"{where}.{key} is not used when when = {when!r}; remove it or change when")


def _unknown(
    value: Mapping[str, Any], allowed: frozenset[str], errors: _Errors, *, where: str
) -> None:
    prefix = f"{where}." if where else ""
    for key in sorted(value):
        if key not in allowed:
            errors.add(f"unknown key '{prefix}{key}'")


def _int_field(
    value: object, what: str, errors: _Errors, *, minimum: int, maximum: int | None = None
) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        errors.add(f"{what} is not an integer")
        return None
    if value < minimum or (maximum is not None and value > maximum):
        upper = "" if maximum is None else f" and <= {maximum}"
        errors.add(f"{what} must be >= {minimum}{upper}")
        return None
    return value


def _rate_field(value: object, what: str, errors: _Errors) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.add(f"{what} is not a number")
        return None
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 1:
        errors.add(f"{what} must be between 0 and 1")
        return None
    return number


def _choice(value: object, what: str, errors: _Errors, allowed: Sequence[str]) -> str | None:
    if not isinstance(value, str) or value not in allowed:
        listed = ", ".join(allowed)
        errors.add(f"{what} must be one of: {listed}; got {value!r}")
        return None
    return value


def _buckets_field(value: object, what: str, errors: _Errors) -> tuple[str, ...] | None:
    names = _string_list(value, what, errors)
    if names is None:
        return None
    if not names:
        errors.add(f"{what} must name at least one bucket")
        return None
    unknown = [name for name in names if name not in _BUCKETS]
    if unknown:
        known = ", ".join(sorted(_BUCKETS))
        errors.add(f"{what} has unknown bucket {unknown[0]!r}; known buckets: {known}")
        return None
    return tuple(sorted(set(names)))


def _owners_field(value: object, what: str, errors: _Errors) -> tuple[str, ...] | None:
    names = _string_list(value, what, errors)
    if names is None:
        return None
    bad = [name for name in names if not owner_token_ok(name)]
    if bad:
        errors.add(f"{what} owner {bad[0]!r} is not @user, @org/team, or an email")
        return None
    return tuple(dict.fromkeys(names))


def _string_list(value: object, what: str, errors: _Errors) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        errors.add(f"{what} is not an array")
        return None
    items: list[str] = []
    failed = False
    for index, item in enumerate(value, start=1):
        if not isinstance(item, str) or not item.strip():
            errors.add(f"{what} item {index} is not a non-empty string")
            failed = True
            continue
        items.append(item.strip())
    if failed:
        return None
    return tuple(items)


def _glob_list(value: object, what: str, errors: _Errors, *, kind: str) -> tuple[str, ...] | None:
    items = _string_list(value, what, errors)
    if items is None:
        return None
    if not items:
        errors.add(f"{what} is empty; remove the key or name a pattern")
        return None
    failed = False
    for item in items:
        try:
            if kind == "path":
                compile_path(item)
            else:
                compile_text(item)
        except GlobError as exc:
            errors.add(f"{what} pattern {item!r}: {exc}")
            failed = True
    if failed:
        return None
    return items


def _optional_glob(value: object, what: str, errors: _Errors, *, kind: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        errors.add(f"{what} is not a non-empty string")
        return None
    text = value.strip()
    try:
        if kind == "path":
            compile_path(text)
        else:
            compile_text(text)
    except GlobError as exc:
        errors.add(f"{what}: {exc}")
        return None
    return text


def _literal_paths(value: object, what: str, errors: _Errors) -> tuple[str, ...] | None:
    items = _string_list(value, what, errors)
    if items is None:
        return None
    paths: list[str] = []
    failed = False
    for item in items:
        try:
            paths.append(normalize_repo_path(item))
        except GlobError as exc:
            errors.add(f"{what}: {exc}")
            failed = True
    if failed:
        return None
    return tuple(dict.fromkeys(paths))


def _check_override_int(what: str, value: object, *, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise PolicyError(f"{what} must be an integer >= {minimum}")


# --- corpus ----------------------------------------------------------------


def _as_mapping(state: object) -> Mapping[str, Any]:
    if not isinstance(state, Mapping):
        raise PolicyError("corpus is not an object")
    return state


def _as_date(value: date, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise PolicyError(f"{what} must be a date")


def _optional_text(value: object, what: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PolicyError(f"{what} is not a string")
    return value or None


def _read_runs(state: Mapping[str, Any]) -> tuple[_Run, ...]:
    raw = state.get("runs", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise PolicyError("corpus runs is not an object")
    runs: list[_Run] = []
    for key, item in raw.items():
        if not isinstance(item, dict):
            raise PolicyError(f"corpus run {key} is not an object")
        created = item.get("created")
        if created is None:
            continue
        if not isinstance(created, str):
            raise PolicyError(f"corpus run {key} has a bad date")
        try:
            day = date.fromisoformat(created)
        except ValueError:
            raise PolicyError(f"corpus run {key} has a bad date {created!r}") from None
        runs.append(_Run(run_id=str(key), day=day))
    runs.sort(key=lambda run: (run.day, _id_key(run.run_id)))
    return tuple(runs)


def _read_occurrences(state: Mapping[str, Any]) -> tuple[_Occ, ...]:
    raw = state.get("flakes", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise PolicyError("corpus flakes is not a list")
    rows: list[_Occ] = []
    for index, flake in enumerate(raw, start=1):
        if not isinstance(flake, dict):
            raise PolicyError(f"corpus flake {index} is not an object")
        signature = flake.get("sig")
        if signature is None or signature == "":
            continue
        if not isinstance(signature, str):
            raise PolicyError(f"corpus flake {index} signature is not a string")
        raw_day = flake.get("date")
        if not isinstance(raw_day, str):
            raise PolicyError(f"corpus flake {index} ({signature}) has no date")
        try:
            day = date.fromisoformat(raw_day)
        except ValueError:
            raise PolicyError(
                f"corpus flake {index} ({signature}) has a bad date {raw_day!r}"
            ) from None
        job = flake.get("job", "")
        if job is None:
            job = ""
        if not isinstance(job, str):
            raise PolicyError(f"corpus flake {index} ({signature}) job is not a string")
        raw_line = flake.get("raw", "")
        if raw_line is None:
            raw_line = ""
        if not isinstance(raw_line, str):
            raise PolicyError(f"corpus flake {index} ({signature}) raw is not a string")
        oracle = flake.get("oracle", "rerun")
        if oracle is None or oracle == "":
            oracle = "rerun"
        if not isinstance(oracle, str):
            raise PolicyError(f"corpus flake {index} ({signature}) oracle is not a string")
        web_url = flake.get("web_url", "")
        if web_url is None:
            web_url = ""
        if not isinstance(web_url, str):
            raise PolicyError(f"corpus flake {index} ({signature}) web_url is not a string")
        rows.append(
            _Occ(
                signature=signature,
                job=job,
                day=day,
                run_id=_identifier(flake.get("run_id"), f"corpus flake {index} run_id"),
                job_id=_identifier(flake.get("job_id"), f"corpus flake {index} job_id"),
                raw=raw_line,
                oracle=oracle,
                paths=_flake_paths(flake, index, signature),
                web_url=web_url,
            )
        )
    rows.sort(key=lambda item: (item.day, _id_key(item.run_id), item.job, item.signature))
    return tuple(rows)


def _identifier(value: object, what: str) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise PolicyError(f"{what} is not a string or integer")
    return str(value)


def _flake_paths(flake: Mapping[str, Any], index: int, signature: str) -> tuple[str, ...]:
    found: list[str] = []
    for key in _PATH_FIELDS:
        if key not in flake or flake.get(key) in (None, ""):
            continue
        value = flake.get(key)
        if not isinstance(value, str):
            raise PolicyError(f"corpus flake {index} ({signature}) {key} is not a string")
        found.append(_corpus_path(value, f"corpus flake {index} ({signature}) {key}"))
    listed = flake.get("paths")
    if listed is not None:
        if not isinstance(listed, list):
            raise PolicyError(f"corpus flake {index} ({signature}) paths is not an array")
        for nth, item in enumerate(listed, start=1):
            if not isinstance(item, str) or not item:
                raise PolicyError(
                    f"corpus flake {index} ({signature}) paths item {nth} is not a string"
                )
            found.append(_corpus_path(item, f"corpus flake {index} ({signature}) paths item {nth}"))
    return tuple(dict.fromkeys(found))


def _corpus_path(value: str, what: str) -> str:
    try:
        return normalize_repo_path(value)
    except GlobError as exc:
        raise PolicyError(f"{what}: {exc}") from exc


def _id_key(value: str) -> tuple[int, int | str]:
    if value.isdigit():
        return (0, int(value))
    return (1, value)


def _load_owners(policy: Policy) -> tuple[Codeowners | None, tuple[str, ...]]:
    found = resolve_codeowners_file(
        policy.owners.file,
        policy_dir=policy.source_dir,
        workspace=data_dir(),
    )
    if found is None:
        message = (
            f"CODEOWNERS file {policy.owners.file!r} was not found next to the policy "
            f"or in {data_dir()}"
        )
        if policy.owners.required:
            raise PolicyError(message)
        return None, (message,)
    try:
        return load_codeowners(found), ()
    except CodeownersError as exc:
        raise PolicyError(str(exc)) from exc


def _series(
    policy: Policy,
    occurrences: Sequence[_Occ],
    *,
    codeowners: Codeowners | None,
    fallback: tuple[str, ...],
    tracked: Sequence[Tracked],
    anchor: date | None,
) -> tuple[_Series, ...]:
    grouped: dict[tuple[str, str], list[_Occ]] = {}
    for item in occurrences:
        grouped.setdefault((item.job, item.signature), []).append(item)
    subjects: list[_Series] = []
    seen: set[tuple[str, str]] = set()
    for (job, signature), rows in grouped.items():
        seen.add((job, signature))
        subjects.append(
            _make_series(
                policy,
                job=job,
                signature=signature,
                rows=tuple(rows),
                bucket=classify(signature, rows[0].raw)[0],
                codeowners=codeowners,
                fallback=fallback,
                tracked=_is_tracked(tracked, signature),
            )
        )
    if anchor is not None or tracked:
        for tracked_row in tracked:
            if any(occ.signature == tracked_row.signature for occ in occurrences):
                continue
            jobs = tracked_row.jobs or ("",)
            bucket = tracked_row.bucket or classify(tracked_row.signature, "")[0]
            for job in jobs:
                key = (job, tracked_row.signature)
                if key in seen:
                    continue
                seen.add(key)
                subjects.append(
                    _make_series(
                        policy,
                        job=job,
                        signature=tracked_row.signature,
                        rows=(),
                        bucket=bucket,
                        codeowners=codeowners,
                        fallback=fallback,
                        tracked=True,
                    )
                )
    subjects.sort(key=lambda item: (item.job, item.signature))
    return tuple(subjects)


def _is_tracked(tracked: Sequence[Tracked], signature: str) -> bool:
    return any(item.signature == signature for item in tracked)


def _make_series(
    policy: Policy,
    *,
    job: str,
    signature: str,
    rows: tuple[_Occ, ...],
    bucket: str,
    codeowners: Codeowners | None,
    fallback: tuple[str, ...],
    tracked: bool,
) -> _Series:
    paths: list[str] = []
    for row in rows:
        for path in row.paths:
            if path not in paths:
                paths.append(path)
    for binding in policy.bindings:
        if binding.signature is not None and not match_text(binding.signature, signature):
            continue
        if binding.job is not None and not match_text(binding.job, job):
            continue
        for path in binding.paths:
            if path not in paths:
                paths.append(path)
    owners, notes = _owners_for(tuple(sorted(paths)), codeowners, fallback)
    return _Series(
        job=job,
        signature=signature,
        bucket=bucket,
        paths=tuple(sorted(paths)),
        occurrences=rows,
        owners=owners,
        owner_notes=notes,
        tracked=tracked,
    )


def _owners_for(
    paths: tuple[str, ...],
    codeowners: Codeowners | None,
    fallback: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not paths:
        if fallback:
            return fallback, ("no path on this subject; using the fallback owners",)
        return (), ("no path on this subject",)
    if codeowners is None:
        if fallback:
            return fallback, tuple(f"{path}: CODEOWNERS file was not found" for path in paths)
        return (), tuple(f"{path}: CODEOWNERS file was not found" for path in paths)
    owners: list[str] = []
    notes: list[str] = []
    for path in paths:
        hit = codeowners.lookup(path)
        notes.append(f"{path}: {hit.summary}")
        chosen = hit.owners
        if not chosen:
            chosen = fallback
            if fallback:
                notes[-1] = f"{path}: {hit.summary}; using the fallback owners"
        for owner in chosen:
            if owner not in owners:
                owners.append(owner)
    return tuple(owners), tuple(notes)


# --- rules -----------------------------------------------------------------


def _decide(
    policy: Policy,
    subject: _Series,
    *,
    runs: Sequence[_Run],
    all_ids: frozenset[str],
    anchor: date | None,
    repo: str | None,
    workflow: str | None,
    provider: str,
    endpoint: str | None,
) -> Decision:
    views: list[RuleView] = []
    for rule in policy.rules:
        if not _scope_matches(rule, subject, policy.defaults):
            continue
        stats = _stats(
            rule, subject, runs, all_ids, anchor, policy.defaults, repo, provider, endpoint
        )
        fired, why = _condition(rule, subject, stats, policy.defaults)
        views.append(
            RuleView(
                name=rule.name,
                index=rule.index,
                action=rule.action,
                when=rule.when,
                specificity=_specificity(rule),
                fired=fired,
                why=why,
            )
        )
    firing = [view for view in views if view.fired]
    firing.sort(key=lambda view: (view.specificity, view.index))
    winner = firing[-1] if firing else None
    outranked = tuple(
        f"{view.name} (rules[{view.index}], specificity {view.specificity})"
        for view in firing
        if winner is not None and view.name != winner.name
    )
    # Numbers on a hold use the inherited defaults. A rule that did not
    # match, or that set its own window and lost, must not change them.
    if winner is not None:
        rule = policy.rules[winner.index]
        shown = _stats(
            rule, subject, runs, all_ids, anchor, policy.defaults, repo, provider, endpoint
        )
        action = winner.action
        severity = rule.severity or policy.defaults.severity
        ttl = rule.ttl_days or policy.defaults.ttl_days
        why = winner.why
        rule_name: str | None = winner.name
        rule_index: int | None = winner.index
        when: str | None = winner.when
        specificity = winner.specificity
        note = rule.note
    else:
        shown = _stats(
            _INHERITED, subject, runs, all_ids, anchor, policy.defaults, repo, provider, endpoint
        )
        action = "hold"
        severity = policy.defaults.severity
        ttl = policy.defaults.ttl_days
        why = _hold_why(views)
        rule_name = None
        rule_index = None
        when = None
        specificity = 0
        note = ""
    return Decision(
        job=subject.job,
        signature=subject.signature,
        bucket=subject.bucket,
        action=action,
        severity=severity,
        rule=rule_name,
        rule_index=rule_index,
        when=when,
        specificity=specificity,
        why=why,
        owners=subject.owners,
        owner_notes=subject.owner_notes,
        paths=subject.paths,
        count=shown.count,
        runs=shown.runs,
        rate=round(shown.rate, 6),
        clean_runs=shown.clean_runs,
        window_start=shown.window_start,
        window_end=shown.window_end,
        first_seen=shown.first_seen,
        last_seen=shown.last_seen,
        considered=tuple(views),
        outranked=outranked,
        note=note,
        rerun=shown.rerun,
        corroborated=shown.corroborated,
        links=shown.links,
        ttl_days=ttl,
        repo=repo,
        workflow=workflow,
    )


def _hold_why(views: Sequence[RuleView]) -> str:
    if not views:
        return "no rule matches this job, path, signature, and bucket"
    return "no rule fired"


def _specificity(rule: Rule) -> int:
    score = 0
    if rule.signatures:
        score += 8
    if rule.paths:
        score += 4
    if rule.jobs:
        score += 2
    if rule.buckets is not None:
        score += 1
    return score


def _scope_matches(rule: Rule, subject: _Series, defaults: Defaults) -> bool:
    buckets = rule.buckets if rule.buckets is not None else defaults.buckets
    if subject.bucket not in buckets:
        return False
    if rule.jobs and not any(match_text(pattern, subject.job) for pattern in rule.jobs):
        return False
    if rule.signatures and not any(
        match_text(pattern, subject.signature) for pattern in rule.signatures
    ):
        return False
    if not rule.paths:
        return True
    return any(match_path(pattern, path) for pattern in rule.paths for path in subject.paths)


def _condition(rule: Rule, subject: _Series, stats: _Stats, defaults: Defaults) -> tuple[bool, str]:
    # Release edits a list that already exists. Without a quarantine file
    # the rate window simply fails to select a signature that has gone
    # clean, and check does not report a release for something never listed.
    if rule.action == "release" and not subject.tracked:
        return False, "the signature is not on the quarantine list, so it is not released"
    if rule.when == "always":
        return True, "the scope matched and the rule always applies"
    if rule.when == "clean":
        needed = rule.clean_runs if rule.clean_runs is not None else defaults.clean_runs
        return _clean_condition(subject, stats, needed)
    min_count = rule.min_count if rule.min_count is not None else defaults.min_count
    min_rate = rule.min_rate if rule.min_rate is not None else defaults.min_rate
    return _rate_condition(stats, min_count, min_rate)


def _rate_condition(stats: _Stats, min_count: int, min_rate: float) -> tuple[bool, str]:
    span = _span(stats.window_start, stats.window_end)
    if stats.runs <= 0:
        return False, "no runs in the window; cannot compute a rate"
    # Strictly greater than min_rate. An exact tie stays off the list:
    # count == min_rate * runs does not fire. The 1e-9 keeps a binary
    # fraction that landed just under an integer from counting as over.
    fired = stats.count >= min_count and stats.count > (min_rate * stats.runs) + 1e-9
    seen = (
        f"{stats.count} {_noun(stats.count, 'flake')} in {stats.runs} "
        f"{_noun(stats.runs, 'run')} {span} "
        f"({_per_hundred(stats.count, stats.runs)} per 100 runs)"
    )
    gate = (
        f"above {_percent(min_rate)} per 100 and at least {min_count} {_noun(min_count, 'flake')}"
    )
    if fired:
        return True, f"{seen}, {gate}"
    return False, f"{seen}; need {gate}"


def _clean_condition(subject: _Series, stats: _Stats, needed: int) -> tuple[bool, str]:
    occurred = bool(subject.occurrences)
    if not occurred and not subject.tracked:
        return False, "no occurrences and the signature is not in the quarantine file"
    if stats.last_seen is None:
        base = (
            f"{stats.clean_runs} clean {_noun(stats.clean_runs, 'run')} "
            "and the signature is not in the corpus"
        )
    else:
        base = (
            f"{stats.clean_runs} clean {_noun(stats.clean_runs, 'run')} "
            f"after {stats.last_seen.isoformat()}"
        )
    if stats.clean_runs >= needed:
        return True, f"{base}; releases after {needed} clean runs"
    return False, f"{base}; releases after {needed} clean runs, not yet"


def _stats(
    rule: Rule,
    subject: _Series,
    runs: Sequence[_Run],
    all_ids: frozenset[str],
    anchor: date | None,
    defaults: Defaults,
    repo: str | None,
    provider: str,
    endpoint: str | None,
) -> _Stats:
    window_days = rule.window_days if rule.window_days is not None else defaults.window_days
    window_runs = rule.window_runs if rule.window_runs is not None else defaults.window_runs
    window = _select_window(runs, anchor, window_days, window_runs)
    ids = {run.run_id for run in window}
    chosen = [item for item in subject.occurrences if _in_window(item, window, ids, all_ids)]
    count = len(chosen)
    total = len(window)
    last_seen = max((item.day for item in subject.occurrences), default=None)
    first_overall = min((item.day for item in subject.occurrences), default=None)
    first_window = min((item.day for item in chosen), default=None)
    clean = sum(1 for run in runs if last_seen is None or run.day > last_seen)
    rerun = sum(1 for item in chosen if item.oracle != "corroborated")
    corroborated = count - rerun
    return _Stats(
        count=count,
        runs=total,
        rate=(count / total) if total else 0.0,
        clean_runs=clean,
        window_start=window[0].day if window else None,
        window_end=window[-1].day if window else None,
        first_seen=first_window or first_overall,
        last_seen=last_seen,
        rerun=rerun,
        corroborated=corroborated,
        links=_links(repo, chosen or subject.occurrences, provider=provider, endpoint=endpoint),
    )


def _select_window(
    runs: Sequence[_Run],
    anchor: date | None,
    window_days: int,
    window_runs: int,
) -> tuple[_Run, ...]:
    selected = [run for run in runs if anchor is None or run.day <= anchor]
    if window_days > 0 and selected:
        end = anchor if anchor is not None else selected[-1].day
        start = end - timedelta(days=window_days)
        selected = [run for run in selected if run.day >= start]
    if window_runs > 0:
        selected = selected[-window_runs:]
    return tuple(selected)


def _in_window(item: _Occ, window: Sequence[_Run], ids: set[str], all_ids: frozenset[str]) -> bool:
    if not window:
        return False
    if item.run_id and item.run_id in ids:
        return True
    if item.run_id and item.run_id in all_ids:
        return False
    return window[0].day <= item.day <= window[-1].day


def _links(
    repo: str | None,
    occurrences: Sequence[_Occ],
    *,
    provider: str,
    endpoint: str | None,
) -> tuple[str, ...]:
    if not repo:
        return ()
    if provider != "gitlab" and _safe_repo(repo) is None:
        return ()
    ordered = sorted(occurrences, key=lambda item: (item.day, _id_key(item.run_id)), reverse=True)
    found: list[str] = []
    for item in ordered:
        if not item.run_id or not item.job_id:
            continue
        url = job_url(
            repo,
            item.run_id,
            item.job_id,
            provider=provider,
            endpoint=endpoint,
            web_url=item.web_url or None,
        )
        if url and url not in found:
            found.append(url)
        if len(found) == 3:
            break
    return tuple(found)


def _safe_repo(repo: str | None) -> str | None:
    if not repo or repo.count("/") != 1:
        return None
    owner, name = repo.split("/", 1)
    if not owner or not name or any(char not in _REPO_CHARS for char in owner + name):
        return None
    return repo


# --- report ----------------------------------------------------------------


def _decision_lines(decision: Decision) -> list[str]:
    label = decision.action.upper()
    lines = [
        f"  {label:<10} {decision.severity:<8} {_one_line(decision.signature)}",
    ]
    if decision.rule is None:
        lines.append("    rule: none")
    else:
        lines.append(
            f"    rule: {decision.rule} "
            f"(rules[{decision.rule_index}], specificity {decision.specificity}, "
            f"when {decision.when})"
        )
    lines.append(f"    why: {decision.why}")
    if decision.outranked:
        lines.append(f"    outranked: {', '.join(decision.outranked)}")
    if decision.note:
        lines.append(f"    note: {decision.note}")
    owners = ", ".join(decision.owners) if decision.owners else "unassigned"
    lines.append(f"    owners: {owners}")
    for note in decision.owner_notes:
        lines.append(f"      {note}")
    if decision.paths:
        lines.append(f"    paths: {', '.join(decision.paths)}")
    lines.append(
        f"    bucket: {decision.bucket}; "
        f"count {decision.count} in {decision.runs} runs; "
        f"clean runs {decision.clean_runs}"
    )
    others = [
        view for view in decision.considered if decision.rule is None or view.name != decision.rule
    ]
    if others:
        lines.append("    also considered:")
        for view in others:
            state = "fired" if view.fired else "did not fire"
            lines.append(
                f"      {view.name} (rules[{view.index}], specificity {view.specificity}) "
                f"{state}: {view.why}"
            )
    return lines


def _decision_json(decision: Decision) -> dict[str, Any]:
    return {
        "action": decision.action,
        "also_considered": [
            {
                "action": view.action,
                "fired": view.fired,
                "index": view.index,
                "name": view.name,
                "specificity": view.specificity,
                "when": view.when,
                "why": view.why,
            }
            for view in decision.considered
            if decision.rule is None or view.name != decision.rule
        ],
        "bucket": decision.bucket,
        "clean_runs": decision.clean_runs,
        "count": decision.count,
        "first_seen": _iso(decision.first_seen),
        "last_seen": _iso(decision.last_seen),
        "links": list(decision.links),
        "note": decision.note,
        "owner_notes": list(decision.owner_notes),
        "owners": list(decision.owners),
        "outranked": list(decision.outranked),
        "paths": list(decision.paths),
        "rate": decision.rate,
        "rule": decision.rule,
        "rule_index": decision.rule_index,
        "runs": decision.runs,
        "severity": decision.severity,
        "signature": decision.signature,
        "specificity": decision.specificity,
        "when": decision.when,
        "why": decision.why,
        "window_end": _iso(decision.window_end),
        "window_start": _iso(decision.window_start),
    }


def _adjust_finding(finding: Finding, rows: Sequence[Decision]) -> Finding:
    if finding.expired or finding.quiet or any(row.action == "quarantine" for row in rows):
        return finding
    release = [row for row in rows if row.action == "release"]
    ignore = [row for row in rows if row.action == "ignore"]
    chosen = release or ignore
    if not chosen:
        return finding
    label = "RELEASE" if release else "IGNORE"
    detail = "; ".join(_adjust_detail(row) for row in chosen)
    return Finding(
        signature=finding.signature,
        expired=False,
        quiet=False,
        policy=True,
        line=f"{label:<7} {_one_line(finding.signature)}  {detail}",
    )


def _adjust_detail(decision: Decision) -> str:
    job = decision.job or "(unnamed)"
    return f"{job}: rule {decision.rule}: {decision.why}"


def _group_entry(
    signature: str, decisions: Sequence[Decision], today: date
) -> tuple[int, float, int, Entry]:
    ordered = sorted(decisions, key=lambda item: item.job)
    count = sum(item.count for item in ordered)
    same_window = len({(item.runs, item.window_start, item.window_end) for item in ordered}) == 1
    runs = ordered[0].runs if same_window else max(item.runs for item in ordered)
    if same_window and runs:
        rate = round(count / runs, 6)
    else:
        rate = round(max(item.rate for item in ordered), 6)
    severity = max(ordered, key=lambda item: _severity_rank(item.severity)).severity
    ttl = max(item.ttl_days for item in ordered)
    first_values = [item.first_seen for item in ordered if item.first_seen is not None]
    last_values = [item.last_seen for item in ordered if item.last_seen is not None]
    first_seen = min(first_values) if first_values else today
    last_seen = max(last_values) if last_values else today
    jobs = tuple(sorted({item.job for item in ordered if item.job}))
    parts: list[str] = []
    for item in ordered:
        job = item.job or "(unnamed)"
        owners = ", ".join(item.owners) if item.owners else "unassigned"
        parts.append(f"{job}: rule {item.rule}: {item.why}; owners {owners}")
    entry = Entry(
        signature=signature,
        expires=today + timedelta(days=ttl),
        reason="; ".join(parts),
        bucket=ordered[0].bucket,
        count=count,
        rate=rate,
        first_seen=first_seen,
        last_seen=last_seen,
        jobs=jobs,
    )
    return (_severity_rank(severity), rate, count, entry)


def _with_issues(
    entries: tuple[Entry, ...],
    issues: Sequence[Mapping[str, Any]] | None,
    repo: str | None,
    *,
    provider: str,
    endpoint: str | None,
) -> tuple[Entry, ...]:
    if not entries or not issues:
        return entries
    counts = {entry.signature: entry.count for entry in entries}
    rows = match_signatures(counts, [dict(issue) for issue in issues])
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise PolicyError("issue match returned an unexpected row")
        signature = row.get("sig")
        number = row.get("issue")
        if not isinstance(signature, str) or signature not in counts or signature in found:
            continue
        if isinstance(number, bool) or not isinstance(number, int):
            continue
        found[signature] = row
    if not found:
        return entries
    linked: list[Entry] = []
    for entry in entries:
        link = found.get(entry.signature)
        if link is None:
            linked.append(entry)
            continue
        number = int(link["issue"])
        title = link.get("title")
        basis = link.get("basis")
        flagged = link.get("needs_human", True)
        linked.append(
            replace(
                entry,
                issue=number,
                issue_url=issue_url(repo, number, provider=provider, endpoint=endpoint),
                issue_title=title if isinstance(title, str) and title else None,
                issue_basis=basis if isinstance(basis, str) and basis else None,
                issue_needs_check=flagged if isinstance(flagged, bool) else True,
            )
        )
    return tuple(linked)


def _one_line(signature: str) -> str:
    return signature.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _span(start: date | None, end: date | None) -> str:
    if start is None or end is None:
        return "in an empty window"
    return f"from {start.isoformat()} to {end.isoformat()}"


def _per_hundred(count: int, runs: int) -> str:
    if runs <= 0:
        return "0.00"
    return f"{(count / runs) * 100:.2f}"


def _percent(rate: float) -> str:
    return f"{rate * 100:.2f}"


def _severity_rank(name: str) -> int:
    try:
        return SEVERITIES.index(name)
    except ValueError:
        return -1


def _noun(count: int, word: str) -> str:
    if count == 1:
        return word
    return word + "s"
