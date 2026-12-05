"""Decide what to send, then send it only when asked.

Dry-run is the default path: it loads the dedup file and the pending
queue, renders every payload, and writes nothing. ``send=True`` is the
only path that POSTs a webhook or updates those files. A failed POST
does not record dedup, so the next run tries that sink again; sinks
that succeeded are recorded.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..paths import data_dir
from ..policy import Evaluation, Tracked, evaluate
from .config import NotifyConfig, SinkSpec
from .events import at_least, event_from_decision
from .send import NotifyError, Opener, post_json, redact_url
from .sinks import (
    Built,
    context_for,
    render_email,
    render_github,
    render_slack,
    render_teams,
    render_webhook,
)
from .state import DedupBook, PendingBook, PendingItem, _atomic_write, load_dedup, load_pending
from .template import TemplateError, render

MAX_EVENTS = 500


@dataclass(frozen=True)
class Outbound:
    sink: str
    kind: str
    target: str
    status: str
    detail: str
    body: str


@dataclass(frozen=True)
class Report:
    dry_run: bool
    considered: int
    outbound: tuple[Outbound, ...]
    suppressed: tuple[str, ...]
    held: tuple[str, ...]
    failures: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.failures


def run(
    config: NotifyConfig,
    corpus: Mapping[str, Any],
    *,
    today: date,
    now: datetime,
    send: bool,
    flush: bool,
    only_sinks: frozenset[str] | None = None,
    tracked: Sequence[Tracked] | None = None,
    opener: Opener | None = None,
) -> Report:
    """Build the plan. POST and write files only when ``send`` is true."""
    if now.tzinfo is None:
        raise NotifyError("now must be timezone-aware")
    sinks = _selected(config, only_sinks)
    evaluation = evaluate(config.policy, corpus, today=today, tracked=tracked)
    events = _select_events(evaluation, config)
    dedup = load_dedup(config.dedup_path)
    pending = load_pending(config.pending_path)
    suppressed: list[str] = []
    for sink in sinks:
        _prepare_sink(config, sink, events, dedup, pending, now, suppressed)
    flushed = pending.flush(
        now,
        window=config.batch_window,
        max_items=config.max_items,
        group_of=lambda item: _group(item, config.group_by),
        force=flush,
    )
    flushed_ids = {(item.sink, item.key) for item in flushed}
    messages = _messages(config, sinks, flushed, now)
    held = tuple(
        f"{item.sink} {item.event['action']} {item.event['job']} {item.event['signature']}"
        for item in sorted(pending.items.values(), key=lambda row: (row.sink, row.key))
        if (item.sink, item.key) not in flushed_ids
    )
    if not send:
        outbound = tuple(
            Outbound(
                sink=message.sink,
                kind=message.kind,
                target=message.target,
                status="dry-run",
                detail=message.detail,
                body=message.body,
            )
            for message in messages
        )
        return Report(
            dry_run=True,
            considered=len(events),
            outbound=outbound,
            suppressed=tuple(suppressed),
            held=held,
            failures=(),
        )
    outbound_rows: list[Outbound] = []
    failures: list[str] = []
    for message in messages:
        try:
            detail = _deliver(message, opener)
        except NotifyError as exc:
            failures.append(f"{message.sink}: {exc}")
            outbound_rows.append(
                Outbound(
                    message.sink, message.kind, message.target, "failed", str(exc), message.body
                )
            )
            continue
        for item in message.items:
            dedup.remember(item.key, item.sink, item.fingerprint, now)
            pending.remove(item.sink, item.key)
        outbound_rows.append(
            Outbound(message.sink, message.kind, message.target, message.done, detail, message.body)
        )
    dedup.prune(now, config.dedup_window)
    dedup.save()
    pending.save()
    return Report(
        dry_run=False,
        considered=len(events),
        outbound=tuple(outbound_rows),
        suppressed=tuple(suppressed),
        held=tuple(
            f"{item.sink} {item.event['action']} {item.event['job']} {item.event['signature']}"
            for item in sorted(pending.items.values(), key=lambda row: (row.sink, row.key))
        ),
        failures=tuple(failures),
    )


def format_report(report: Report) -> str:
    mode = "dry-run" if report.dry_run else "sent"
    verb_hold = "would hold" if report.dry_run else "held"
    lines = [
        (
            f"notify: {mode}, {report.considered} "
            f"{_noun(report.considered, 'event')} considered, "
            f"{len(report.suppressed)} suppressed, "
            f"{len(report.held)} {verb_hold}, "
            f"{len(report.outbound)} {_noun(len(report.outbound), 'message')}"
        )
    ]
    if report.suppressed:
        lines.append("suppressed:")
        lines.extend(f"  {line}" for line in report.suppressed)
    if report.held:
        lines.append(f"{verb_hold}:")
        lines.extend(f"  {line}" for line in report.held)
    for index, message in enumerate(report.outbound, start=1):
        lines.append(
            f"message {index}: sink {message.sink} kind {message.kind} "
            f"target {message.target} status {message.status}"
        )
        if message.detail and message.status != "dry-run":
            lines.append(f"  {message.detail}")
        if message.body:
            lines.append(message.body.rstrip("\n"))
    if report.failures:
        lines.append("failed:")
        lines.extend(f"  {line}" for line in report.failures)
    return "\n".join(lines) + "\n"


@dataclass
class _Message:
    sink: str
    kind: str
    target: str
    detail: str
    body: str
    done: str
    items: tuple[PendingItem, ...]
    spec: SinkSpec


def _selected(config: NotifyConfig, only: frozenset[str] | None) -> tuple[SinkSpec, ...]:
    if only is None:
        return config.sinks
    known = {sink.name for sink in config.sinks}
    missing = sorted(only - known)
    if missing:
        raise NotifyError(f"unknown sink {missing[0]!r}")
    return tuple(sink for sink in config.sinks if sink.name in only)


def _select_events(evaluation: Evaluation, config: NotifyConfig) -> list[dict[str, Any]]:
    chosen = [
        event_from_decision(decision)
        for decision in evaluation.decisions
        if decision.action in config.actions and at_least(decision.severity, config.min_severity)
    ]
    if len(chosen) > MAX_EVENTS:
        raise NotifyError(
            f"{len(chosen)} events exceed the limit of {MAX_EVENTS}; narrow the policy or the severity"
        )
    return chosen


def _prepare_sink(
    config: NotifyConfig,
    sink: SinkSpec,
    events: Sequence[Mapping[str, Any]],
    dedup: DedupBook,
    pending: PendingBook,
    now: datetime,
    suppressed: list[str],
) -> None:
    for event in events:
        if not at_least(str(event["severity"]), sink.min_severity):
            continue
        context = {"sink": sink.name, "event": event}
        try:
            key = render(config.dedup_key, context)
            fingerprint = render(config.fingerprint, context)
        except TemplateError as exc:
            raise NotifyError(f"dedup template: {exc}") from exc
        if not key.strip():
            raise NotifyError(f"sink {sink.name}: dedup key rendered empty")
        previous = dedup.active(key, now, config.dedup_window)
        if previous is not None and not (
            config.renotify_on_change and previous.fingerprint != fingerprint
        ):
            suppressed.append(
                f"{sink.name} {event['action']} {event['job']} {event['signature']} "
                f"last sent {previous.at.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            )
            continue
        item = PendingItem(
            sink=sink.name,
            key=key,
            queued_at=now,
            event=dict(event),
            fingerprint=fingerprint,
        )
        pending.add(item)


def _messages(
    config: NotifyConfig,
    sinks: Sequence[SinkSpec],
    flushed: Sequence[PendingItem],
    now: datetime,
) -> list[_Message]:
    by_sink: dict[str, list[PendingItem]] = {}
    for item in flushed:
        by_sink.setdefault(item.sink, []).append(item)
    messages: list[_Message] = []
    for spec in sinks:
        items = by_sink.get(spec.name, [])
        if not items:
            continue
        mode = spec.mode or config.mode
        if spec.type == "github":
            messages.append(_github_message(spec, items, now))
            continue
        if mode == "each":
            groups = [[item] for item in items]
        else:
            groups = _digest_groups(items, config.group_by)
        for index, group in enumerate(groups, start=1):
            messages.append(_render_group(spec, group, now, index))
    return messages


def _digest_groups(items: Sequence[PendingItem], group_by: str) -> list[list[PendingItem]]:
    groups: dict[str, list[PendingItem]] = {}
    for item in items:
        groups.setdefault(_group(item, group_by), []).append(item)
    return [groups[key] for key in sorted(groups)]


def _group(item: PendingItem, group_by: str) -> str:
    event = item.event
    if group_by == "owner":
        return str(event["owners_text"])
    if group_by == "severity":
        return str(event["severity"])
    if group_by == "rule":
        return str(event["rule"])
    if group_by == "job":
        return str(event["job"])
    return "all"


def _render_group(
    spec: SinkSpec, items: Sequence[PendingItem], now: datetime, index: int
) -> _Message:
    events = [item.event for item in items]
    context = context_for(events, sink=spec.name, now=now)
    if spec.type == "slack":
        built = render_slack(
            events, context, title=spec.title, text=spec.text, digest_text=spec.digest_text
        )
    elif spec.type == "teams":
        built = render_teams(
            events,
            context,
            title=spec.title,
            text=spec.text,
            digest_text=spec.digest_text,
            card=spec.teams_format,
        )
    elif spec.type == "webhook":
        built = render_webhook(events, context, body=spec.body)
    elif spec.type == "email":
        identity = _identity(spec.name, items, now)
        recipients = _render_recipients(spec, events[0])
        built = render_email(
            events,
            context,
            sender=spec.sender or "",
            recipients=recipients,
            subject=spec.subject,
            text=spec.text,
            digest_text=spec.digest_text,
            now=now,
            identity=identity,
        )
    else:
        raise NotifyError(f"sink {spec.name}: unsupported type {spec.type}")
    target, detail, done = _destination(spec, built, now, index)
    return _Message(spec.name, built.kind, target, detail, built.body, done, tuple(items), spec)


def _github_message(spec: SinkSpec, items: Sequence[PendingItem], now: datetime) -> _Message:
    built = render_github([item.event for item in items], today=now.date().isoformat())
    path = _output_path(spec.output or "reports/notify-comments.md")
    return _Message(
        spec.name,
        "github",
        str(path),
        f"write {path}",
        built.body,
        "wrote",
        tuple(items),
        spec,
    )


def _destination(spec: SinkSpec, built: Built, now: datetime, index: int) -> tuple[str, str, str]:
    if spec.type == "email":
        directory = _output_path(spec.output_dir or "reports/notify-mail")
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"{stamp}-{spec.name}-{index:02d}.eml"
        return str(path), f"write {path}", "wrote"
    if spec.type in {"slack", "teams", "webhook"}:
        url = _preview_url(spec)
        return url, f"POST {url}", "sent"
    raise NotifyError(f"sink {spec.name}: unsupported type {spec.type}")


def _deliver(message: _Message, opener: Opener | None) -> str:
    if message.spec.type == "github":
        _atomic_write(Path(message.target), message.body.encode("utf-8"))
        return f"wrote {message.target}"
    if message.spec.type == "email":
        path = Path(message.target)
        _atomic_write(path, message.body.encode("utf-8"))
        return f"wrote {path}"
    url = _live_url(message.spec)
    status = post_json(
        url,
        message.body.encode("utf-8"),
        timeout=message.spec.timeout,
        opener=opener,
        allow_insecure=message.spec.allow_insecure_http,
    )
    return f"HTTP {status}"


def _preview_url(spec: SinkSpec) -> str:
    if spec.url:
        return redact_url(spec.url)
    if spec.url_env:
        value = os.environ.get(spec.url_env, "")
        if value:
            return redact_url(value)
        return f"${spec.url_env}"
    return "unset"


def _live_url(spec: SinkSpec) -> str:
    if spec.url_env:
        value = os.environ.get(spec.url_env, "")
        if value:
            return value
    if spec.url:
        return spec.url
    if spec.url_env:
        raise NotifyError(f"sink {spec.name}: environment variable {spec.url_env} is unset")
    raise NotifyError(f"sink {spec.name}: no webhook URL")


def _render_recipients(spec: SinkSpec, event: Mapping[str, Any]) -> list[str]:
    context = {"sink": spec.name, "event": event}
    rendered: list[str] = []
    for template in spec.recipients:
        try:
            text = render(template, context)
        except TemplateError as exc:
            raise NotifyError(f"email To: {exc}") from exc
        for part in text.split(","):
            address = part.strip()
            if address:
                rendered.append(address)
    return rendered


def _output_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return data_dir() / path


def _identity(sink: str, items: Sequence[PendingItem], now: datetime) -> str:
    material = (
        sink + "|" + now.strftime("%Y-%m-%dT%H:%M:%SZ") + "|" + "|".join(item.key for item in items)
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _noun(count: int, word: str) -> str:
    if count == 1:
        return word
    return word + "s"
