"""Payloads for the five sinks.

Slack, Teams, and the generic webhook are JSON. The GitHub sink is the
markdown a person would paste onto an issue, and it says so in the file:
nothing here calls the GitHub API. Email is an RFC 5322 message written
with the stdlib, not an SMTP session.

Templates are optional. The defaults name the rule, the rate, and the
owners so a sink with no template is still readable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Any

from .send import NotifyError
from .template import TemplateError, render

_COLORS = {
    "info": "5B6770",
    "low": "2EB67D",
    "medium": "ECB22E",
    "high": "E01E5A",
    "critical": "8B0000",
}
_SLACK_ONE = (
    "*[{{ event.severity | upper }}]* {{ event.action }} on {{ event.job }}\n"
    "rule {{ event.rule }}\n"
    "`{{ event.signature }}`\n"
    "{{ event.reason }}\n"
    "owners: {{ event.owners_text }}"
)
_SLACK_MANY = (
    "*[{{ severity | upper }}]* {{ count }} events\n"
    "{% for event in events %}"
    "*{{ loop.index }}.* {{ event.action }} `{{ event.signature }}` ({{ event.job }})\n"
    "{{ event.reason }}\n"
    "{% endfor %}"
)
_TEXT_ONE = (
    "[{{ event.severity }}] {{ event.action }} on {{ event.job }}\n"
    "rule {{ event.rule }}\n"
    "{{ event.signature }}\n"
    "{{ event.reason }}\n"
    "owners: {{ event.owners_text }}"
)
_TEXT_MANY = (
    "[{{ severity }}] {{ count }} events\n"
    "{% for event in events %}"
    "{{ loop.index }}. {{ event.action }} {{ event.signature }} ({{ event.job }})\n"
    "{{ event.reason }}\n"
    "{% endfor %}"
)


@dataclass(frozen=True)
class Built:
    """One message, independent of whether it will be sent."""

    kind: str
    body: str
    content_type: str


def context_for(events: Sequence[Mapping[str, Any]], *, sink: str, now: datetime) -> dict[str, Any]:
    first = dict(events[0])
    owners: list[str] = []
    for event in events:
        for owner in event["owners"]:
            if owner not in owners:
                owners.append(owner)
    highest = max(events, key=lambda item: _rank(str(item["severity"])))
    return {
        "event": first,
        "events": [dict(item) for item in events],
        "count": len(events),
        "sink": sink,
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "owners": owners,
        "owners_text": ", ".join(owners) if owners else "unassigned",
        "severity": highest["severity"],
        "repo": first.get("repo", ""),
        "workflow": first.get("workflow", ""),
    }


def render_slack(
    events: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    title: str | None,
    text: str | None,
    digest_text: str | None,
) -> Built:
    body_template = _choose(text, digest_text, len(events), _SLACK_ONE, _SLACK_MANY)
    try:
        rendered = render(body_template, context, escape=_slack_escape)
        heading = render(title, context) if title else _plain_title(context)
    except TemplateError as exc:
        raise NotifyError(f"slack template: {exc}") from exc
    heading = _one_line(heading)[:150] or "flaketriage"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": heading, "emoji": False}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _clip(rendered, 2900)}},
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": _slack_escape(
                        f"{context['severity']} · {context['count']} events · {context['generated']}"
                    ),
                }
            ],
        },
    ]
    payload = {"text": _clip(_unescape_slack(rendered), 3000), "blocks": blocks}
    return Built(
        "slack", json.dumps(payload, indent=2, ensure_ascii=False) + "\n", "application/json"
    )


def render_teams(
    events: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    title: str | None,
    text: str | None,
    digest_text: str | None,
    card: str,
) -> Built:
    body_template = _choose(text, digest_text, len(events), _TEXT_ONE, _TEXT_MANY)
    try:
        rendered = render(body_template, context)
        heading = render(title, context) if title else _plain_title(context)
    except TemplateError as exc:
        raise NotifyError(f"teams template: {exc}") from exc
    heading = _one_line(heading)[:200] or "flaketriage"
    if card == "adaptive":
        payload = _adaptive(events, heading, rendered, str(context["severity"]))
    else:
        payload = _message_card(events, heading, rendered, str(context["severity"]))
    return Built(
        "teams", json.dumps(payload, indent=2, ensure_ascii=False) + "\n", "application/json"
    )


def render_webhook(
    events: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    body: str | None,
) -> Built:
    if body:
        try:
            rendered = render(body, context)
        except TemplateError as exc:
            raise NotifyError(f"webhook template: {exc}") from exc
        try:
            parsed = json.loads(rendered)
        except json.JSONDecodeError as exc:
            raise NotifyError(f"webhook template is not JSON: {exc}") from exc
        text = json.dumps(parsed, indent=2, ensure_ascii=False) + "\n"
        return Built("webhook", text, "application/json")
    payload = {
        "version": 1,
        "source": "flaketriage",
        "sink": context["sink"],
        "generated": context["generated"],
        "severity": context["severity"],
        "events": [dict(event) for event in events],
    }
    return Built(
        "webhook",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        "application/json",
    )


def render_github(events: Sequence[Mapping[str, Any]], *, today: str) -> Built:
    """Markdown drafts. The header is the promise that nothing was posted."""
    lines = [
        f"# notify drafts - {today}",
        "",
        "Drafts only. Nothing below has been posted. flaketriage does not",
        "create or edit issues, comments, or pull requests. Copy a fenced",
        "block if it should be posted by hand.",
        "",
    ]
    if not events:
        lines.append("No event reached this sink.")
        return Built("github", "\n".join(lines) + "\n", "text/markdown")
    for index, event in enumerate(events, start=1):
        lines.append(f"## draft {index}")
        lines.append(f"job: {event['job'] or '(unnamed)'}")
        lines.append(f"rule: {event['rule'] or '(none)'} ({event['action']}, {event['severity']})")
        lines.append(f"owners: {event['owners_text']}")
        if event["paths"]:
            lines.append("paths: " + ", ".join(event["paths"]))
        lines.append("")
        lines.append("```")
        lines.append(_fence(str(event["reason"])))
        lines.append("")
        lines.append(f"    {_fence(str(event['signature']))}")
        lines.append("")
        for link in event["links"]:
            lines.append(str(link))
        lines.append("```")
        lines.append("")
    return Built("github", "\n".join(lines) + "\n", "text/markdown")


def render_email(
    events: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    sender: str,
    recipients: Sequence[str],
    subject: str | None,
    text: str | None,
    digest_text: str | None,
    now: datetime,
    identity: str,
) -> Built:
    body_template = _choose(text, digest_text, len(events), _TEXT_ONE, _TEXT_MANY)
    subject_template = subject or (
        "[{{ severity }}] flake digest: {{ count }} events"
        if len(events) > 1
        else "[{{ event.severity }}] {{ event.action }}: {{ event.signature }}"
    )
    try:
        rendered = render(body_template, context)
        heading = render(subject_template, context)
    except TemplateError as exc:
        raise NotifyError(f"email template: {exc}") from exc
    heading = _one_line(heading)[:200] or "flaketriage"
    _reject_header(sender, "From")
    if not recipients:
        raise NotifyError("email sink has no To address")
    for recipient in recipients:
        _reject_header(recipient, "To")
        if "@" not in recipient or recipient.startswith("@") or " " in recipient.strip():
            raise NotifyError(
                f"email To {recipient!r} is not a mailbox. "
                'CODEOWNERS @users are not email addresses; set to = ["triage@example.com"]'
            )
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = heading
    message["Date"] = format_datetime(now)
    message["Message-ID"] = f"<flaketriage-{identity}@flaketriage.local>"
    message["X-Flaketriage-Sink"] = str(context["sink"])
    message.set_content(rendered if rendered.endswith("\n") else rendered + "\n")
    return Built("email", message.as_string(), "message/rfc822")


def _choose(
    text: str | None,
    digest: str | None,
    count: int,
    single: str,
    many: str,
) -> str:
    if count > 1 and digest:
        return digest
    if text:
        return text
    return many if count > 1 else single


def _plain_title(context: Mapping[str, Any]) -> str:
    event = context["event"]
    if int(context["count"]) > 1:
        return f"{context['severity']}: {context['count']} flake events"
    return f"{event['severity']}: {event['action']} {event['signature']}"


def _message_card(
    events: Sequence[Mapping[str, Any]],
    title: str,
    text: str,
    severity: str,
) -> dict[str, Any]:
    sections = []
    for event in list(events)[:10]:
        sections.append(
            {
                "activityTitle": _one_line(str(event["signature"]))[:200],
                "text": _clip(str(event["reason"]), 1500),
                "facts": [
                    {"name": "job", "value": str(event["job"] or "(unnamed)")},
                    {"name": "action", "value": str(event["action"])},
                    {"name": "rule", "value": str(event["rule"] or "(none)")},
                    {"name": "owners", "value": str(event["owners_text"])},
                    {"name": "rate", "value": f"{event['rate_percent']} per 100"},
                ],
            }
        )
    if len(events) > 10:
        sections.append({"text": f"{len(events) - 10} more events were omitted from this card"})
    return {
        "@type": "MessageCard",
        "@context": "https://schema.org/extensions",
        "summary": title,
        "title": title,
        "themeColor": _COLORS.get(severity, "5B6770"),
        "text": _clip(text, 2000),
        "sections": sections,
    }


def _adaptive(
    events: Sequence[Mapping[str, Any]],
    title: str,
    text: str,
    severity: str,
) -> dict[str, Any]:
    body: list[dict[str, Any]] = [
        {"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True},
        {"type": "TextBlock", "text": _clip(text, 2000), "wrap": True},
    ]
    for event in list(events)[:10]:
        body.append(
            {
                "type": "FactSet",
                "facts": [
                    {"title": "signature", "value": _one_line(str(event["signature"]))[:180]},
                    {"title": "job", "value": str(event["job"] or "(unnamed)")},
                    {"title": "action", "value": str(event["action"])},
                    {"title": "owners", "value": str(event["owners_text"])},
                ],
            }
        )
    return {
        "type": "message",
        "summary": title,
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": body,
                },
            }
        ],
        "flaketriageSeverity": severity,
    }


def _slack_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unescape_slack(value: str) -> str:
    return value.replace("&gt;", ">").replace("&lt;", "<").replace("&amp;", "&")


def _fence(value: str) -> str:
    return value.replace("```", "'''").replace("\r", " ").replace("\n", " ")


def _one_line(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _clip(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _reject_header(value: str, name: str) -> None:
    if any(char in value for char in "\r\n"):
        raise NotifyError(f"email {name} contains a newline")


def _rank(name: str) -> int:
    order = ("info", "low", "medium", "high", "critical")
    try:
        return order.index(name)
    except ValueError:
        return -1
