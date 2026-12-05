"""HTML pages for the same payloads the JSON routes return.

The shell is ``string.Template`` (``resources/serve.html.tmpl``, or a
workspace file of that name). Everything that came from the corpus is
escaped. A ``$`` in a signature is inserted as data: the template does not
scan substituted values for placeholders. The page loads its script and
stylesheet only from this server.
"""

from __future__ import annotations

import html
import string
from collections.abc import Mapping, Sequence
from typing import Any

from .errors import HttpError
from .query import Listing
from .security import read_resource

NAV: tuple[tuple[str, str], ...] = (
    ("/", "Overview"),
    ("/flakes", "Flakes"),
    ("/signatures", "Signatures"),
    ("/families", "Families"),
    ("/jobs", "Jobs"),
    ("/runs", "Runs"),
    ("/trends", "Trends"),
    ("/quarantine", "Quarantine"),
    ("/diffs", "Diffs"),
    ("/proposals", "Proposals"),
)

_BUCKETS = ("test", "designed", "infra", "unknown", "no-log", "pending")
_ORACLES = ("rerun", "corroborated")


class Markup:
    """HTML that is already escaped.

    ``string.Template.substitute`` inserts the value as-is and does not scan
    it for ``$`` placeholders, so a dollar sign in a signature stays a dollar
    sign. Doubling it here would show up as two.
    """

    def __init__(self, text: str) -> None:
        self.text = text


class SafeHTML(str):
    """A fragment this module built. Corpus text is never wrapped in this."""


def render_home(summary: Mapping[str, Any]) -> str:
    repo = str(summary.get("repo") or "") or "No repository yet"
    parts = [
        _stats(summary.get("summary") or []),
        _warning(summary.get("warning")),
        _week(summary.get("week") or {}),
        "<h2>Buckets</h2>",
        _bucket_table(summary.get("buckets") or []),
        (
            '<p class="meta">Designed failures are counted and are not test flakes. '
            "A flake that has not been extracted yet is pending, not a missing log.</p>"
        ),
        "<h2>Flakes per day</h2>",
        _sparkline(summary.get("daily") or []).text,
        f'<p class="meta">{html_text(summary.get("caption") or "")}</p>',
        _json_link("/api/summary", None).text,
    ]
    return render_document(
        title=f"Flakes · {repo}" if summary.get("repo") else "Flake browser",
        heading=repo,
        meta=_meta(summary),
        main=Markup("".join(parts)),
        current="/",
    )


def render_flakes(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Date", "date", True),
        ("Job", "job", False),
        ("Signature", "signature", False),
        ("Bucket", "bucket", False),
        ("Oracle", "oracle", False),
        ("Run", "run_id", False),
    )
    rows = []
    for item in payload["items"]:
        sig = item.get("signature") or _extraction_label(str(item.get("extraction") or ""))
        href = "/flakes/" + _quote(str(item["job_id"]))
        rows.append(
            _row(
                href,
                [
                    _cell(item.get("date"), num=True),
                    _cell(a("/jobs?job=" + _quote(str(item.get("job") or "")), item.get("job"))),
                    _cell(sig),
                    _cell(item.get("bucket")),
                    _cell(item.get("oracle")),
                    _cell(a("/runs/" + _quote(str(item["run_id"])), item.get("run_id"))),
                ],
            )
        )
    main = _list_page(
        "/flakes",
        listing,
        payload,
        head,
        rows,
        form=_flake_form("/flakes", listing),
        empty="No flakes match these filters.",
    )
    return render_document(
        title="Flakes",
        heading="Flakes",
        meta=f"{payload['total']} matching",
        main=Markup(main),
        current="/flakes",
    )


def render_flake(item: Mapping[str, Any]) -> str:
    sig = item.get("signature")
    parts = [
        _copy_block(
            "sig", sig if isinstance(sig, str) else _extraction_label(str(item.get("extraction")))
        ),
        _deflist(
            (
                ("Job", item.get("job")),
                ("Job id", item.get("job_id")),
                ("Run", a("/runs/" + _quote(str(item.get("run_id"))), item.get("run_id"))),
                ("Date", item.get("date")),
                ("Oracle", item.get("oracle")),
                ("Bucket", f"{item.get('bucket')} — {item.get('bucket_title')}"),
                ("Why", item.get("why")),
                ("Extraction", item.get("extraction")),
                ("Attempts", item.get("attempts")),
                ("URL", _url(item.get("url"))),
            )
        ),
    ]
    if item.get("signature_id"):
        parts.append("<p>" + a("/signatures/" + str(item["signature_id"]), "Signature") + "</p>")
    if item.get("oracle") == "rerun":
        parts.append("<p>" + a("/diffs/" + _quote(str(item["job_id"])), "Attempt diff") + "</p>")
    model = item.get("model")
    if isinstance(model, Mapping) and model:
        parts.append("<h2>Model</h2>")
        parts.append(_deflist(tuple((key, model.get(key)) for key in model)))
        parts.append('<p class="meta">A model note does not override the rule bucket.</p>')
    if item.get("context"):
        parts.append("<h2>Context</h2>")
        parts.append(f"<pre>{html_text(item.get('context'))}</pre>")
        if item.get("context_truncated"):
            parts.append('<p class="meta">Context truncated.</p>')
    if item.get("raw"):
        parts.append("<h2>Raw failure line</h2>")
        parts.append(f"<pre>{html_text(item.get('raw'))}</pre>")
    parts.append(_json_link("/api/flakes/" + _quote(str(item["job_id"])), None).text)
    title = str(item.get("job") or item.get("job_id"))
    return render_document(
        title=title,
        heading=title,
        meta=str(item.get("date") or ""),
        main=Markup("".join(parts)),
        current="/flakes",
    )


def render_signatures(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Flakes", "count", True),
        ("Signature", "signature", False),
        ("Bucket", "bucket", False),
        ("First", "first", False),
        ("Last", "last", False),
        ("Issue", "", False),
    )
    rows = []
    for item in payload["items"]:
        ident = item.get("id")
        label = item.get("signature") if item.get("signature") is not None else "(no signature)"
        href = "/signatures/" + ident if ident else ""
        issue = item.get("issue")
        issue_cell = ""
        if isinstance(issue, Mapping):
            flag = " needs-check" if issue.get("needs_check") else ""
            issue_cell = f"#{issue.get('number')}{flag}"
        rows.append(
            _row(
                href,
                [
                    _cell(item.get("count"), num=True),
                    _cell(label),
                    _cell(item.get("bucket")),
                    _cell(item.get("window", {}).get("start")),
                    _cell(item.get("window", {}).get("end")),
                    _cell(issue_cell),
                ],
            )
        )
    main = _list_page(
        "/signatures",
        listing,
        payload,
        head,
        rows,
        form=_search_form(
            "/signatures",
            listing,
            sorts=_signature_sorts(),
            buckets=True,
            oracles=True,
        ),
        empty="No signatures match these filters.",
    )
    return render_document(
        title="Signatures",
        heading="Signatures",
        meta=f"{payload['total']} matching",
        main=Markup(main),
        current="/signatures",
    )


def render_signature(item: Mapping[str, Any], listing: Listing) -> str:
    parts = [
        _copy_block(
            "sig", item.get("signature") if item.get("signature") is not None else "(none)"
        ),
        _deflist(
            (
                ("Bucket", f"{item.get('bucket')} — {item.get('bucket_title')}"),
                ("Flakes", item.get("count")),
                ("Rerun-confirmed", item.get("rerun")),
                ("Corroborated", item.get("corroborated")),
                ("First", item.get("window", {}).get("start")),
                ("Last", item.get("window", {}).get("end")),
                ("Jobs", ", ".join(item.get("jobs") or [])),
            )
        ),
    ]
    issue = item.get("issue")
    if isinstance(issue, Mapping):
        parts.append("<h2>Issue candidate</h2>")
        parts.append(
            _deflist(
                (
                    ("Number", issue.get("number")),
                    ("Title", issue.get("title")),
                    ("Basis", issue.get("basis")),
                    ("Needs check", "yes" if issue.get("needs_check") else "no"),
                )
            )
        )
        parts.append(
            '<p class="meta">A match is a candidate. needs-check failed the verbatim-error test.</p>'
        )
    model = item.get("model")
    if isinstance(model, Mapping):
        parts.append("<h2>Model</h2>")
        parts.append(
            _deflist((("Cause", model.get("cause")), ("Confidence", model.get("confidence"))))
        )
    parts.append("<h2>Occurrences</h2>")
    parts.append(_occurrence_table(item.get("occurrences") or []))
    total = int(item.get("occurrence_total") or len(item.get("occurrences") or []))
    parts.append(_pager("/signatures/" + str(item.get("id") or ""), listing, total).text)
    parts.append(_json_link("/api/signatures/" + str(item.get("id") or ""), listing).text)
    label = item.get("signature") or "(no signature)"
    return render_document(
        title="Signature",
        heading=str(label)[:120],
        meta=f"{item.get('count')} flakes",
        main=Markup("".join(parts)),
        current="/signatures",
    )


def render_families(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Flakes", "flakes", True),
        ("Bucket", "bucket", False),
        ("Signatures", "signatures", True),
        ("Members", "", False),
    )
    rows = []
    for item in payload["items"]:
        members = item.get("signatures") or []
        shown = "; ".join(str(member.get("signature") or "") for member in members[:3])
        if item.get("signatures_truncated") or item.get("size", 0) > len(members):
            shown += " …"
        rows.append(
            _row(
                "/families/" + str(item["id"]),
                [
                    _cell(item.get("flakes"), num=True),
                    _cell(item.get("bucket")),
                    _cell(item.get("size"), num=True),
                    _cell(shown),
                ],
            )
        )
    note = (
        '<p class="meta">Families are suggestions. Similar signatures are not merged; '
        "the counts above them stay separate.</p>"
    )
    main = note + _list_page(
        "/families",
        listing,
        payload,
        head,
        rows,
        form=_search_form("/families", listing, sorts=_family_sorts()),
        empty="No families in this view.",
    )
    return render_document(
        title="Families",
        heading="Families",
        meta=f"{payload['total']} families",
        main=Markup(main),
        current="/families",
    )


def render_family(item: Mapping[str, Any]) -> str:
    rows = []
    for member in item.get("signatures") or []:
        rows.append(
            "<tr>"
            + _cell(a("/signatures/" + str(member.get("id")), member.get("signature")))
            + _cell(member.get("count"), num=True)
            + "</tr>"
        )
    table = (
        '<table><thead><tr><th>Signature</th><th class="num">Flakes</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    main = Markup(
        f'<p class="meta">{html_text(item.get("bucket_title") or "")}. '
        f"{html_text(item.get('flakes'))} flakes across {html_text(item.get('size'))} signatures.</p>"
        + table
        + _json_link("/api/families/" + str(item.get("id")), None).text
    )
    return render_document(
        title="Family",
        heading="Family",
        meta=str(item.get("bucket") or ""),
        main=main,
        current="/families",
    )


def render_jobs(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Flakes", "flakes", True),
        ("Job", "name", False),
        ("Signatures", "", False),
        ("First", "first", False),
        ("Last", "last", False),
    )
    rows = []
    for item in payload["items"]:
        rows.append(
            _row(
                "/flakes?job=" + _quote(str(item.get("name") or "")),
                [
                    _cell(item.get("flakes"), num=True),
                    _cell(item.get("name")),
                    _cell(item.get("signatures"), num=True),
                    _cell(item.get("first_seen")),
                    _cell(item.get("last_seen")),
                ],
            )
        )
    main = _list_page(
        "/jobs",
        listing,
        payload,
        head,
        rows,
        form=_search_form("/jobs", listing, sorts=_job_sorts(), buckets=True),
        empty="No jobs match these filters.",
    )
    return render_document(
        title="Jobs",
        heading="Jobs",
        meta=f"{payload['total']} job names",
        main=Markup(main),
        current="/jobs",
    )


def render_runs(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Created", "created", False),
        ("Run", "run_id", False),
        ("Attempts", "attempts", True),
        ("Flakes", "flakes", True),
    )
    rows = []
    for item in payload["items"]:
        rows.append(
            _row(
                "/runs/" + _quote(str(item["run_id"])),
                [
                    _cell(item.get("created")),
                    _cell(item.get("run_id")),
                    _cell(item.get("attempts"), num=True),
                    _cell(item.get("flakes"), num=True),
                ],
            )
        )
    main = _list_page(
        "/runs",
        listing,
        payload,
        head,
        rows,
        form=_search_form("/runs", listing, sorts=_run_sorts()),
        empty="No runs match these filters.",
    )
    return render_document(
        title="Runs",
        heading="Runs",
        meta=f"{payload['total']} runs",
        main=Markup(main),
        current="/runs",
    )


def render_run(item: Mapping[str, Any], listing: Listing) -> str:
    parts = [
        _deflist(
            (
                ("Run", item.get("run_id")),
                ("Created", item.get("created")),
                ("Attempts", item.get("attempts")),
                ("Re-run", "yes" if item.get("rerun") else "no"),
                ("Corroborated flag", "yes" if item.get("corr") else "no"),
                ("Flakes", item.get("flakes")),
            )
        ),
        "<h2>Flakes</h2>",
        _occurrence_table(
            [
                {
                    "date": flake.get("date"),
                    "job": flake.get("job"),
                    "job_id": flake.get("job_id"),
                    "oracle": flake.get("oracle"),
                    "url": "",
                }
                for flake in item.get("items") or []
            ],
            link_job=True,
        ),
        _pager(
            "/runs/" + _quote(str(item.get("run_id"))), listing, int(item.get("total") or 0)
        ).text,
        _json_link("/api/runs/" + _quote(str(item.get("run_id"))), listing).text,
    ]
    return render_document(
        title=f"Run {item.get('run_id')}",
        heading=f"Run {item.get('run_id')}",
        meta=str(item.get("created") or ""),
        main=Markup("".join(parts)),
        current="/runs",
    )


def render_trends(payload: Mapping[str, Any], listing: Listing) -> str:
    counts = payload.get("counts") or {}
    parts = [
        "<p>"
        + " ".join(
            f'<span class="pill {html_text(name)}">{html_text(name)} {html_text(counts.get(name, 0))}</span>'
            for name in ("new", "rising", "gone-quiet", "steady")
        )
        + "</p>",
        (
            f'<p class="meta">Recent {html_text(_span(payload.get("recent")))}. '
            f"Prior {html_text(_span(payload.get('prior')))}. "
            "Counts are the whole classification; the table is the current filter.</p>"
        ),
        _trend_form(listing),
    ]
    ignored = payload.get("ignored") or {}
    if any(ignored.get(key) for key in ("no_signature", "bad_date", "bad_record")):
        parts.append(
            '<p class="meta">Ignored '
            f"no-signature {html_text(ignored.get('no_signature', 0))}, "
            f"bad-date {html_text(ignored.get('bad_date', 0))}, "
            f"bad-record {html_text(ignored.get('bad_record', 0))}.</p>"
        )
    head = (
        ("Status", "status", False),
        ("Recent", "recent", True),
        ("Prior", "", False),
        ("Total", "total", True),
        ("Signature", "signature", False),
        ("Last", "last_seen", False),
    )
    rows = []
    for item in payload.get("signatures") or []:
        rows.append(
            _row(
                "/signatures?q=" + _quote(str(item.get("signature") or "")),
                [
                    _cell(item.get("status")),
                    _cell(item.get("recent"), num=True),
                    _cell(item.get("prior"), num=True),
                    _cell(item.get("total"), num=True),
                    _cell(item.get("signature")),
                    _cell(item.get("last_seen")),
                ],
            )
        )
    parts.append(_table("/trends", listing, head, rows, empty="No signatures in this window."))
    parts.append(_pager("/trends", listing, int(payload.get("matched") or 0)).text)
    parts.append(_json_link("/api/trends", listing).text)
    recent = payload.get("recent") or {}
    return render_document(
        title="Trends",
        heading="Trends",
        meta=f"as of {payload.get('as_of', '')}, window ending {recent.get('end', '')}",
        main=Markup("".join(parts)),
        current="/trends",
    )


def render_quarantine(payload: Mapping[str, Any], listing: Listing) -> str:
    suggestion = payload.get("suggestion") or {}
    audit = payload.get("audit") or {}
    parts = [
        '<p class="meta">Nothing here edits a workflow. Copy a row by hand, and remove it when the audit says it is stale.</p>',
        _quarantine_form(listing),
        "<h2>Suggestion</h2>",
    ]
    if not suggestion.get("available", False):
        parts.append(f"<p>{html_text(suggestion.get('error') or 'No suggestion.')}</p>")
    else:
        parts.append(
            '<p class="meta">'
            f"{html_text(suggestion.get('runs'))} runs, "
            f"rate at least {html_text(suggestion.get('min_rate'))}, "
            f"window {html_text(_span(suggestion.get('window')))}.</p>"
        )
        parts.append(_entry_table(suggestion.get("entries") or []))
        parts.append(_pager("/quarantine", listing, int(suggestion.get("total") or 0)).text)
    parts.append("<h2>Audit</h2>")
    parts.append(_audit_block(audit))
    parts.append(_json_link("/api/quarantine", listing).text)
    return render_document(
        title="Quarantine",
        heading="Quarantine",
        meta=f"as of {payload.get('today', '')}",
        main=Markup("".join(parts)),
        current="/quarantine",
    )


def render_diffs(payload: Mapping[str, Any], listing: Listing) -> str:
    head = (
        ("Date", "date", False),
        ("Job", "job", False),
        ("Oracle", "", False),
        ("On disk", "", False),
        ("Lines", "", True),
    )
    rows = []
    for item in payload["items"]:
        state = "yes" if item.get("available") else str(item.get("reason") or "no")
        rows.append(
            _row(
                "/diffs/" + _quote(str(item["job_id"])),
                [
                    _cell(item.get("date")),
                    _cell(item.get("job")),
                    _cell(item.get("oracle")),
                    _cell(state),
                    _cell(item.get("line_count"), num=True),
                ],
            )
        )
    main = _list_page(
        "/diffs",
        listing,
        payload,
        head,
        rows,
        form=_search_form("/diffs", listing, sorts=_diff_sorts(), oracles=True),
        empty="No diffs match these filters.",
    )
    return render_document(
        title="Attempt diffs",
        heading="Attempt diffs",
        meta="Local logs only. This server does not call GitHub.",
        main=Markup(main),
        current="/diffs",
    )


def render_diff(item: Mapping[str, Any]) -> str:
    parts = [
        _deflist(
            (
                ("Job", item.get("job")),
                ("Job id", item.get("job_id")),
                ("Run", a("/runs/" + _quote(str(item.get("run_id"))), item.get("run_id"))),
                ("Oracle", item.get("oracle")),
                ("Available", "yes" if item.get("available") else "no"),
                ("Reason", item.get("reason") or ""),
            )
        )
    ]
    lines = item.get("lines") or []
    if lines:
        parts.append("<h2>Lines only in the failing attempt</h2>")
        parts.append("<pre>" + "\n".join(html_text(line) for line in lines) + "</pre>")
    elif item.get("reason"):
        parts.append(f"<p>{html_text(item.get('reason'))}</p>")
    if item.get("truncated"):
        parts.append('<p class="meta">A log was longer than 1 MiB; the diff used its tail.</p>')
    parts.append(_json_link("/api/diffs/" + _quote(str(item.get("job_id"))), None).text)
    return render_document(
        title=f"Diff {item.get('job_id')}",
        heading=f"Diff {item.get('job_id')}",
        meta=str(item.get("job") or ""),
        main=Markup("".join(parts)),
        current="/diffs",
    )


def render_proposals(payload: Mapping[str, Any], listing: Listing) -> str:
    parts = [
        '<p class="meta">Drafts only. Nothing is posted. Designed failures and flakes with no log are omitted.</p>'
    ]
    if not payload.get("issues_loaded"):
        parts.append(f"<p>{html_text(payload.get('reason') or '')}</p>")
    else:
        parts.append(
            f'<p class="meta">Minimum {html_text(payload.get("min_count"))} occurrences.</p>'
        )
        for draft in payload.get("items") or []:
            parts.append(_draft_block(draft))
        if not payload.get("items"):
            parts.append("<p>No drafts match.</p>")
        parts.append(_pager("/proposals", listing, int(payload.get("total") or 0)).text)
    parts.append(_json_link("/api/proposals", listing).text)
    return render_document(
        title="Proposals",
        heading="Proposals",
        meta="Draft issue comments",
        main=Markup("".join(parts)),
        current="/proposals",
    )


def render_error(status: int, message: str) -> str:
    main = Markup(f"<h2>{html_text(status)}</h2><p>{html_text(message)}</p>")
    return render_document(
        title=str(status),
        heading="flaketriage",
        meta="",
        main=main,
        current="",
    )


def render_document(
    *,
    title: str,
    heading: str,
    meta: str,
    main: Markup,
    current: str,
) -> str:
    """Fill the shell. A broken override falls back to a document with no template."""
    try:
        template = read_resource("serve.html.tmpl").decode("utf-8")
        return string.Template(template).substitute(
            title=html_text(title),
            heading=html_text(heading),
            meta=html_text(meta),
            nav=_nav(current).text,
            main=main.text,
            footer=html_text(
                "Read-only. This server does not call GitHub and does not write the corpus."
            ),
        )
    except (HttpError, OSError, UnicodeError, KeyError, ValueError, TypeError):
        return (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>{html_text(title)}</title></head><body>"
            f"<h1>{html_text(heading)}</h1><p>{html_text(meta)}</p>{main.text}</body></html>"
        )


def html_text(value: object) -> str:
    """Escape for HTML text and attributes. Control characters become spaces."""
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        text = format(value, "g")
    else:
        text = str(value)
    cleaned = []
    for char in text:
        if char in "\n\t":
            cleaned.append(char)
        elif ord(char) < 32 or ord(char) == 127:
            cleaned.append(" ")
        else:
            cleaned.append(char)
    return html.escape("".join(cleaned), quote=True)


def _nav(current: str) -> Markup:
    links = []
    for href, label in NAV:
        active = current == href or (href != "/" and current.startswith(href + "/"))
        attr = ' aria-current="page"' if active else ""
        links.append(f'<a href="{html_text(href)}"{attr}>{html_text(label)}</a>')
    return Markup("".join(links))


def _meta(summary: Mapping[str, Any]) -> str:
    workflow = str(summary.get("workflow") or "")
    generated = str(summary.get("generated") or "")
    window = summary.get("window") or {}
    bits = [bit for bit in (workflow, generated) if bit]
    if window.get("start"):
        bits.append(f"{window.get('start')} – {window.get('end')}")
    return " · ".join(bits)


def _stats(items: object) -> str:
    if not isinstance(items, list):
        return ""
    cells = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        cells.append(
            "<div><dt>"
            + html_text(item.get("label"))
            + "</dt><dd>"
            + html_text(item.get("value"))
            + "</dd></div>"
        )
    return f'<dl class="stats">{"".join(cells)}</dl>'


def _warning(value: object) -> str:
    if not value:
        return ""
    return f'<p class="warning">{html_text(value)}</p>'


def _week(week: Mapping[str, Any]) -> str:
    if not week:
        return ""
    warning = _warning(week.get("warning"))
    return (
        "<h2>This week</h2><p>"
        f"{html_text(week.get('flakes'))} flakes "
        f"({html_text(week.get('rerun'))} rerun-confirmed, "
        f"{html_text(week.get('corroborated'))} corroborated) "
        f"across {html_text(week.get('signatures'))} signatures. "
        f"No retrievable log: {html_text(week.get('no_log'))}. "
        f"{html_text(week.get('start'))} – {html_text(week.get('end'))}.</p>" + warning
    )


def _bucket_table(buckets: object) -> str:
    if not isinstance(buckets, list) or not buckets:
        return "<p>No flakes yet.</p>"
    rows = []
    for item in buckets:
        if not isinstance(item, Mapping):
            continue
        share = item.get("share") or 0
        try:
            width = max(0, min(100, float(share)))
        except (TypeError, ValueError):
            width = 0
        key = str(item.get("key") or "")
        # Width is an SVG attribute, not a style, so the page can keep
        # style-src 'self' and still draw the share.
        bar = (
            f'<svg class="bar" viewBox="0 0 100 8" width="120" height="8" aria-hidden="true">'
            f'<rect class="fill {html_text(key)}" width="{width:.2f}" height="8"></rect></svg>'
        )
        rows.append(
            "<tr>"
            + _cell(item.get("label"))
            + _cell(item.get("flakes"), num=True)
            + _cell(item.get("signatures"), num=True)
            + f"<td>{bar} {html_text(share)}%</td>"
            + "</tr>"
        )
    return (
        '<table><thead><tr><th>Bucket</th><th class="num">Flakes</th>'
        '<th class="num">Signatures</th><th>Share</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _sparkline(daily: object) -> Markup:
    if not isinstance(daily, list) or not daily:
        return Markup('<p class="muted">No dated flakes.</p>')
    values: list[int] = []
    for item in daily:
        if isinstance(item, Mapping):
            try:
                values.append(int(item.get("flakes") or 0))
            except (TypeError, ValueError):
                values.append(0)
    if not values:
        return Markup('<p class="muted">No dated flakes.</p>')
    peak = max(values) or 1
    width = 640.0
    height = 72.0
    pad = 8.0
    step = (width - 2 * pad) / max(len(values) - 1, 1)
    coords = []
    for index, value in enumerate(values):
        x = pad + index * step
        y = pad + (height - 2 * pad) * (1 - value / peak)
        coords.append(f"{x:.1f},{y:.1f}")
    hottest = max(range(len(values)), key=lambda index: (values[index], -index))
    hx = pad + hottest * step
    hy = pad + (height - 2 * pad) * (1 - values[hottest] / peak)
    svg = (
        f'<svg viewBox="0 0 {width:.0f} {height:.0f}" width="100%" height="72" '
        'role="img" aria-label="Flakes per day">'
        f'<polyline fill="none" stroke="currentColor" stroke-width="1.5" points="{" ".join(coords)}"/>'
        f'<circle cx="{hx:.1f}" cy="{hy:.1f}" r="2.5" fill="currentColor"/>'
        "</svg>"
    )
    return Markup(svg)


def _list_page(
    path: str,
    listing: Listing,
    payload: Mapping[str, Any],
    head: Sequence[tuple[str, str, bool]],
    rows: Sequence[str],
    *,
    form: str,
    empty: str,
) -> str:
    return (
        form
        + _table(path, listing, head, rows, empty=empty)
        + _pager(path, listing, int(payload.get("total") or 0)).text
        + _json_link("/api" + path, listing).text
    )


def _table(
    path: str,
    listing: Listing,
    head: Sequence[tuple[str, str, bool]],
    rows: Sequence[str],
    *,
    empty: str,
) -> str:
    headers = "".join(
        _sort_header(path, listing, label, field, numeric=numeric) for label, field, numeric in head
    )
    if not rows:
        return f"<p>{html_text(empty)} {_clear(path)}</p>"
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + headers
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _sort_header(path: str, listing: Listing, label: str, field: str, *, numeric: bool) -> str:
    class_attr = ' class="num"' if numeric else ""
    if not field:
        return f"<th{class_attr}>{html_text(label)}</th>"
    if listing.sort == field:
        nxt = "asc" if listing.descending else "desc"
        aria = "descending" if listing.descending else "ascending"
        aria_attr = f' aria-sort="{aria}"'
    else:
        nxt = "desc" if numeric else "asc"
        aria_attr = ""
    href = path + listing.query_string(sort=field, order=nxt, offset=None)
    return f"<th{class_attr}{aria_attr}>{a(href, label)}</th>"


def _row(href: str, cells: Sequence[str]) -> str:
    attr = f' data-href="{html_text(href)}"' if href else ""
    return f"<tr{attr}>{''.join(cells)}</tr>"


def _cell(value: object, *, num: bool = False) -> str:
    class_attr = ' class="num"' if num else ""
    shown = value if isinstance(value, SafeHTML) else html_text(value)
    return f"<td{class_attr}>{shown}</td>"


def _pager(path: str, listing: Listing, total: int) -> Markup:
    if total <= listing.limit and listing.offset == 0:
        return Markup("")
    start = listing.offset + 1 if listing.offset < total else 0
    stop = min(total, listing.offset + listing.limit)
    bits = ['<p class="pager">']
    if listing.offset > 0:
        prev = max(0, listing.offset - listing.limit)
        bits.append(a(path + listing.query_string(offset=str(prev)), "Previous"))
    else:
        bits.append('<span class="muted">Previous</span>')
    bits.append(f"<span>{start}–{stop} of {total}</span>")
    if listing.offset + listing.limit < total:
        nxt = str(listing.offset + listing.limit)
        bits.append(a(path + listing.query_string(offset=nxt), "Next"))
    else:
        bits.append('<span class="muted">Next</span>')
    bits.append("</p>")
    return Markup("".join(bits))


def _json_link(path: str, listing: Listing | None) -> Markup:
    href = path + (listing.query_string() if listing is not None else "")
    return Markup(f'<p class="meta">{a(href, "JSON")}</p>')


def _clear(path: str) -> str:
    return a(path, "Clear filters")


def _flake_form(path: str, listing: Listing) -> str:
    return _search_form(path, listing, sorts=_flake_sorts(), buckets=True, oracles=True)


def _search_form(
    path: str,
    listing: Listing,
    *,
    sorts: Sequence[tuple[str, str]],
    buckets: bool = False,
    oracles: bool = False,
) -> str:
    fields = [
        _input("q", "Search", listing.q),
        _input("since", "Since", listing.since or "", kind="date"),
        _input("until", "Until", listing.until or "", kind="date"),
    ]
    if buckets:
        fields.append(_select("bucket", "Bucket", listing.exact.get("bucket", ""), _BUCKETS))
    if oracles:
        fields.append(_select("oracle", "Oracle", listing.exact.get("oracle", ""), _ORACLES))
    fields.append(
        _select(
            "sort", "Sort", listing.sort, tuple(key for key, _label in sorts), labels=dict(sorts)
        )
    )
    fields.append(
        _select("order", "Order", "desc" if listing.descending else "asc", ("asc", "desc"))
    )
    fields.append(_input("limit", "Limit", str(listing.limit), kind="number"))
    hidden = ""
    if listing.exact.get("job"):
        hidden += f'<input type="hidden" name="job" value="{html_text(listing.exact["job"])}">'
    if listing.exact.get("run_id"):
        hidden += (
            f'<input type="hidden" name="run_id" value="{html_text(listing.exact["run_id"])}">'
        )
    return f'<form class="filters" method="get" action="{html_text(path)}">{hidden}{"".join(fields)}<button type="submit">Apply</button></form>'


def _trend_form(listing: Listing) -> str:
    fields = [
        _input("q", "Search", listing.q),
        _select(
            "status",
            "Status",
            listing.exact.get("status", ""),
            ("new", "rising", "gone-quiet", "steady"),
        ),
        _input("window", "Window", listing.params.get("window", ""), kind="number"),
        _input("history", "History", listing.params.get("history", ""), kind="number"),
        _input("new_min", "New min", listing.params.get("new_min", ""), kind="number"),
        _input("rise_min", "Rise min", listing.params.get("rise_min", ""), kind="number"),
        _input("rise_ratio", "Rise ratio", listing.params.get("rise_ratio", "")),
        _input("quiet_min", "Quiet min", listing.params.get("quiet_min", ""), kind="number"),
    ]
    return f'<form class="filters" method="get" action="/trends">{"".join(fields)}<button type="submit">Apply</button></form>'


def _quarantine_form(listing: Listing) -> str:
    fields = [
        _input("q", "Search", listing.q),
        _input("since", "Since", listing.since or "", kind="date"),
        _input("until", "Until", listing.until or "", kind="date"),
        _input("window", "Window", listing.params.get("window", ""), kind="number"),
        _input("min_count", "Min count", listing.params.get("min_count", ""), kind="number"),
        _input("min_rate", "Min rate", listing.params.get("min_rate", "")),
        _input("ttl", "TTL days", listing.params.get("ttl", ""), kind="number"),
        _input("quiet_days", "Quiet days", listing.params.get("quiet_days", ""), kind="number"),
        _input("max", "Max rows", listing.params.get("max", ""), kind="number"),
        _input("buckets", "Buckets", listing.params.get("buckets", "")),
    ]
    return (
        '<form class="filters" method="get" action="/quarantine">'
        + "".join(fields)
        + '<button type="submit">Apply</button></form>'
    )


def _input(name: str, label: str, value: str, *, kind: str = "search") -> str:
    return (
        f"<label>{html_text(label)} "
        f'<input name="{html_text(name)}" type="{html_text(kind)}" value="{html_text(value)}">'
        "</label>"
    )


def _select(
    name: str,
    label: str,
    current: str,
    options: Sequence[str],
    *,
    labels: Mapping[str, str] | None = None,
) -> str:
    bits = [f'<label>{html_text(label)} <select name="{html_text(name)}">']
    bits.append(
        '<option value="">' + ("any" if name not in {"sort", "order"} else "") + "</option>"
    )
    if name in {"sort", "order"}:
        bits = [f'<label>{html_text(label)} <select name="{html_text(name)}">']
    for option in options:
        selected = " selected" if option == current else ""
        shown = labels.get(option, option) if labels else option
        bits.append(f'<option value="{html_text(option)}"{selected}>{html_text(shown)}</option>')
    bits.append("</select></label>")
    return "".join(bits)


def _deflist(pairs: Sequence[tuple[str, object]]) -> str:
    rows = []
    for label, value in pairs:
        if value is None or value == "":
            continue
        shown = value if isinstance(value, SafeHTML) else html_text(value)
        rows.append(f"<dt>{html_text(label)}</dt><dd>{shown}</dd>")
    return f"<dl>{''.join(rows)}</dl>"


def _copy_block(ident: str, text: object) -> str:
    return (
        f'<pre id="{html_text(ident)}" class="sig">{html_text(text)}</pre>'
        f'<p><button type="button" data-copy-target="{html_text(ident)}">Copy</button></p>'
    )


def _occurrence_table(items: Sequence[Mapping[str, Any]], *, link_job: bool = False) -> str:
    rows = []
    for item in items:
        job = item.get("job")
        job_id = item.get("job_id")
        if link_job and job_id:
            job_cell: object = a("/flakes/" + _quote(str(job_id)), job or job_id)
        else:
            job_cell = job
        rows.append(
            "<tr>"
            + _cell(item.get("date"))
            + _cell(job_cell)
            + _cell(item.get("oracle"))
            + _cell(_url(item.get("url")))
            + "</tr>"
        )
    return (
        "<table><thead><tr><th>Date</th><th>Job</th><th>Oracle</th><th>Link</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _entry_table(entries: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for entry in entries:
        ident = entry.get("signature_id")
        label = entry.get("signature")
        shown: object = a("/signatures/" + str(ident), label) if ident else label
        rows.append(
            "<tr>"
            + _cell(shown)
            + _cell(entry.get("count"), num=True)
            + _cell(entry.get("rate"), num=True)
            + _cell(entry.get("expires"))
            + _cell(entry.get("bucket"))
            + "</tr>"
        )
    if not rows:
        return "<p>No signatures cleared the threshold.</p>"
    return (
        '<table><thead><tr><th>Signature</th><th class="num">Count</th>'
        '<th class="num">Rate</th><th>Expires</th><th>Bucket</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _audit_block(audit: Mapping[str, Any]) -> str:
    if not audit.get("loaded"):
        return f"<p>{html_text(audit.get('reason') or audit.get('error') or 'No audit.')}</p>"
    state = "ok" if audit.get("ok") else f"{audit.get('stale')} stale"
    parts = [
        f"<p>{html_text(audit.get('name'))}: {html_text(audit.get('entries'))} entries, {html_text(state)}.</p>"
    ]
    if audit.get("horizon"):
        parts.append(
            f'<p class="meta">Observation horizon {html_text(audit.get("horizon"))}. '
            f"Today {html_text(audit.get('today'))}.</p>"
        )
    else:
        parts.append(
            '<p class="meta">The corpus has no extracted signatures, so every row is quiet.</p>'
        )
    rows = []
    for finding in audit.get("findings") or []:
        rows.append(
            "<tr>"
            + _cell(finding.get("signature"))
            + _cell("yes" if finding.get("expired") else "no")
            + _cell("yes" if finding.get("quiet") else "no")
            + _cell(finding.get("line"))
            + "</tr>"
        )
    if rows:
        parts.append(
            "<table><thead><tr><th>Signature</th><th>Expired</th><th>Quiet</th><th>Detail</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )
    return "".join(parts)


def _draft_block(draft: Mapping[str, Any]) -> str:
    flag = " needs-check" if draft.get("needs_check") else ""
    parts = [
        f"<h2>Issue #{html_text(draft.get('issue'))}{html_text(flag)}</h2>",
        (
            "<p>"
            f"{html_text(draft.get('rerun'))} rerun-confirmed, "
            f"{html_text(draft.get('corroborated'))} corroborated, "
            f"{html_text(_span(draft.get('window')))}.</p>"
        ),
    ]
    for item in draft.get("signatures") or []:
        mark = " needs-check" if item.get("needs_check") else ""
        parts.append(f'<pre class="sig">{html_text(item.get("signature"))}</pre>')
        parts.append(
            '<p class="meta">'
            f"{html_text(item.get('basis'))}{html_text(mark)}. "
            f"{html_text(item.get('rerun'))} rerun-confirmed, "
            f"{html_text(item.get('corroborated'))} corroborated.</p>"
        )
    return "".join(parts)


def _url(value: object) -> SafeHTML | str:
    if not isinstance(value, str) or not value.startswith("https://github.com/"):
        return ""
    return a(value, "job")


def a(href: str, text: object) -> SafeHTML:
    return SafeHTML(f'<a href="{html_text(href)}">{html_text(text)}</a>')


def _quote(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="")


def _span(window: object) -> str:
    if not isinstance(window, Mapping):
        return ""
    start = window.get("start") or ""
    end = window.get("end") or ""
    if start and end and start != end:
        return f"{start} – {end}"
    return str(start or end)


def _extraction_label(extraction: str) -> str:
    if extraction == "pending":
        return "(not extracted yet)"
    if extraction == "no-log":
        return "(no retrievable log)"
    return "(no signature)"


def _signature_sorts() -> tuple[tuple[str, str], ...]:
    return (
        ("count", "flakes"),
        ("signature", "signature"),
        ("bucket", "bucket"),
        ("first", "first seen"),
        ("last", "last seen"),
    )


def _flake_sorts() -> tuple[tuple[str, str], ...]:
    return (
        ("date", "date"),
        ("job", "job"),
        ("signature", "signature"),
        ("bucket", "bucket"),
        ("oracle", "oracle"),
        ("run_id", "run"),
        ("job_id", "job id"),
    )


def _job_sorts() -> tuple[tuple[str, str], ...]:
    return (("flakes", "flakes"), ("name", "name"), ("first", "first seen"), ("last", "last seen"))


def _run_sorts() -> tuple[tuple[str, str], ...]:
    return (
        ("created", "created"),
        ("run_id", "run"),
        ("attempts", "attempts"),
        ("flakes", "flakes"),
    )


def _family_sorts() -> tuple[tuple[str, str], ...]:
    return (("flakes", "flakes"), ("bucket", "bucket"), ("signatures", "signatures"))


def _diff_sorts() -> tuple[tuple[str, str], ...]:
    return (("date", "date"), ("job_id", "job id"), ("job", "job"))
