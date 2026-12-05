"""Route table. One handler serves the HTML page and the JSON document.

The path decides the representation. Filters are the query string, so a
browser form and a script send the same request with a different path
prefix. Unknown parameters are rejected by ``parse_items`` before a handler
reads the corpus.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .. import __version__
from . import htmlview, payloads
from .app import App
from .errors import HttpError
from .openapi import build_openapi
from .payloads import (
    DIFF_SORTS,
    FAMILY_SORTS,
    FLAKE_SORTS,
    JOB_SORTS,
    PROPOSAL_SORTS,
    QUARANTINE_SORTS,
    RUN_SORTS,
    SIGNATURE_SORTS,
    TREND_SORTS,
)
from .query import (
    COMMON,
    Listing,
    link_header,
    listing_from,
    parse_items,
    require_int,
)
from .respond import Request, Response, bytes_response, empty_response, html_response, json_response
from .security import read_resource

Handler = Callable[[App, Request, Mapping[str, str]], Response]

_ASSETS = {
    "serve.css": "text/css; charset=utf-8",
    "serve.js": "text/javascript; charset=utf-8",
}
_BUCKET_CHOICES = frozenset({"test", "designed", "infra", "unknown", "no-log", "pending"})
_ORACLES = frozenset({"rerun", "corroborated"})
_TREND_STATUS = frozenset({"new", "rising", "gone-quiet", "steady"})


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    description: str
    kind: str = "string"
    where: str = "query"


@dataclass(frozen=True, slots=True)
class Route:
    method: str
    path: str
    name: str
    summary: str
    tag: str
    kind: str
    params: tuple[Param, ...]
    handler: Handler


def dispatch(app: App, request: Request) -> Response:
    """Match ``request.path`` and run the handler. Methods other than GET 405."""
    if request.path == "*":
        if request.method == "OPTIONS":
            return empty_response(204, allow="GET, HEAD, OPTIONS")
        raise HttpError(400, "bad_path", "request target must be an origin path")
    matched = _match(request.path)
    if matched is None:
        raise HttpError(404, "not_found", "no such path")
    route, params = matched
    if request.method == "OPTIONS":
        return empty_response(204, allow="GET, HEAD, OPTIONS")
    if request.method != "GET":
        raise HttpError(
            405,
            "method_not_allowed",
            "this server is read-only",
            headers={"Allow": "GET, HEAD, OPTIONS"},
        )
    return route.handler(app, request, params)


def _match(path: str) -> tuple[Route, dict[str, str]] | None:
    parts = [segment for segment in path.split("/") if segment]
    for route in ROUTES:
        expected = [segment for segment in route.path.split("/") if segment]
        if len(parts) != len(expected):
            continue
        params: dict[str, str] = {}
        ok = True
        for got, want in zip(parts, expected, strict=True):
            if want.startswith("{") and want.endswith("}"):
                params[want[1:-1]] = got
            elif got != want:
                ok = False
                break
        if ok:
            return route, params
    return None


def _list(
    request: Request,
    *,
    sorts: Mapping[str, bool],
    default: str,
    allowed: frozenset[str],
    exact: frozenset[str] = frozenset(),
    choices: Mapping[str, frozenset[str]] | None = None,
    flags: frozenset[str] = frozenset(),
) -> tuple[dict[str, str], Listing]:
    params = parse_items(request.query, allowed)
    listing = listing_from(
        params,
        sorts=sorts,
        default=default,
        exact_fields=exact,
        exact_choices=choices,
        flag_fields=flags,
    )
    return params, listing


def _json_or_html(
    request: Request,
    payload: Mapping[str, Any],
    listing: Listing,
    html: str,
) -> Response:
    if request.path.startswith("/api"):
        link = link_header(
            request.path, listing, int(payload.get("total") or payload.get("matched") or 0)
        )
        return json_response(request, payload, link=link)
    return html_response(request, html)


def health(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _reject_query(request)
    return json_response(request, payloads.health_payload(app.library.snapshot()))


def api_index(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _reject_query(request)
    del app
    rows = [
        {"method": "GET", "path": route.path, "summary": route.summary}
        for route in ROUTES
        if route.path.startswith("/api") or route.path == "/openapi.json"
    ]
    return json_response(
        request,
        {"read_only": True, "version": __version__, "routes": rows},
    )


def spec(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _reject_query(request)
    del app
    return json_response(request, build_openapi(ROUTES))


def summary(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _reject_query(request)
    payload = payloads.summary_payload(app.library.snapshot())
    if request.path.startswith("/api"):
        return json_response(request, payload)
    return html_response(request, htmlview.render_home(payload))


def flakes(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(request, sorts=FLAKE_SORTS, default="date", **_FLAKE_QUERY)
    payload = payloads.flake_page(app.library, listing)
    return _json_or_html(request, payload, listing, htmlview.render_flakes(payload, listing))


def flake_one(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _reject_query(request)
    payload = payloads.flake_detail(app.library.snapshot(), job_id=params["job_id"], run_id=None)
    if request.path.startswith("/api"):
        return json_response(request, payload)
    return html_response(request, htmlview.render_flake(payload))


def signatures(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(request, sorts=SIGNATURE_SORTS, default="count", **_FLAKE_QUERY)
    payload = payloads.signature_page(app.library, listing)
    return _json_or_html(request, payload, listing, htmlview.render_signatures(payload, listing))


def signature_one(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(
        request,
        sorts={"date": True},
        default="date",
        allowed=frozenset({"limit", "offset"}),
    )
    payload = payloads.signature_detail(app.library.snapshot(), params["signature_id"], listing)
    if request.path.startswith("/api"):
        link = link_header(request.path, listing, int(payload["occurrence_total"]))
        return json_response(request, payload, link=link)
    return html_response(request, htmlview.render_signature(payload, listing))


def families(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(
        request,
        sorts=FAMILY_SORTS,
        default="flakes",
        allowed=COMMON,
    )
    payload = payloads.family_page(app.library, listing)
    return _json_or_html(request, payload, listing, htmlview.render_families(payload, listing))


def family_one(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _reject_query(request)
    payload = payloads.family_detail(app.library.snapshot(), params["family_id"])
    if request.path.startswith("/api"):
        return json_response(request, payload)
    return html_response(request, htmlview.render_family(payload))


def jobs(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(request, sorts=JOB_SORTS, default="flakes", **_FLAKE_QUERY)
    payload = payloads.job_page(app.library, listing)
    return _json_or_html(request, payload, listing, htmlview.render_jobs(payload, listing))


def runs(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(
        request,
        sorts=RUN_SORTS,
        default="created",
        allowed=COMMON | frozenset({"rerun", "corr"}),
        flags=frozenset({"rerun", "corr"}),
    )
    payload = payloads.run_page(app.library.snapshot(), listing)
    return _json_or_html(request, payload, listing, htmlview.render_runs(payload, listing))


def run_one(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(
        request,
        sorts=FLAKE_SORTS,
        default="date",
        allowed=frozenset({"limit", "offset"}),
    )
    payload = payloads.run_detail(app.library.snapshot(), params["run_id"], listing)
    if request.path.startswith("/api"):
        link = link_header(request.path, listing, int(payload["total"]))
        return json_response(request, payload, link=link)
    return html_response(request, htmlview.render_run(payload, listing))


def run_job(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _reject_query(request)
    payload = payloads.flake_detail(
        app.library.snapshot(),
        job_id=params["job_id"],
        run_id=params["run_id"],
    )
    if request.path.startswith("/api"):
        return json_response(request, payload)
    return html_response(request, htmlview.render_flake(payload))


def trend(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    params, listing = _list(
        request,
        sorts=TREND_SORTS,
        default="status",
        allowed=frozenset(
            {
                "limit",
                "offset",
                "sort",
                "order",
                "q",
                "window",
                "history",
                "new_min",
                "rise_ratio",
                "rise_min",
                "quiet_min",
                "status",
            }
        ),
        exact=frozenset({"status"}),
        choices={"status": _TREND_STATUS},
    )
    payload = payloads.trend_payload(app.library.snapshot(), params, listing)
    if request.path.startswith("/api"):
        link = link_header(request.path, listing, int(payload["matched"]))
        return json_response(request, payload, link=link)
    return html_response(request, htmlview.render_trends(payload, listing))


def quarantine(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    params, listing = _list(
        request,
        sorts=QUARANTINE_SORTS,
        default="rate",
        allowed=COMMON
        | frozenset({"window", "min_count", "min_rate", "ttl", "quiet_days", "max", "buckets"}),
    )
    payload = payloads.quarantine_payload(app.library.snapshot(), app.config, params, listing)
    if request.path.startswith("/api"):
        total = int((payload.get("suggestion") or {}).get("total") or 0)
        return json_response(request, payload, link=link_header(request.path, listing, total))
    return html_response(request, htmlview.render_quarantine(payload, listing))


def diffs(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _params_q, listing = _list(
        request,
        sorts=DIFF_SORTS,
        default="date",
        allowed=_FLAKE_QUERY["allowed"] | frozenset({"available"}),
        exact=_FLAKE_QUERY["exact"],
        choices=_FLAKE_QUERY["choices"],
        flags=frozenset({"no_log", "available"}),
    )
    payload = payloads.diff_page(app.library.snapshot(), app.config, listing)
    return _json_or_html(request, payload, listing, htmlview.render_diffs(payload, listing))


def diff_one(app: App, request: Request, params: Mapping[str, str]) -> Response:
    query = parse_items(request.query, frozenset({"max_lines", "window"}))
    payload = payloads.diff_detail(
        app.library.snapshot(),
        app.config,
        job_id=params["job_id"],
        run_id=None,
        max_lines=require_int(query, "max_lines", default=40, lower=1, upper=200),
        window=require_int(query, "window", default=400, lower=1, upper=5000),
    )
    if request.path.startswith("/api"):
        return json_response(request, payload)
    return html_response(request, htmlview.render_diff(payload))


def proposals(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    params, listing = _list(
        request,
        sorts=PROPOSAL_SORTS,
        default="total",
        allowed=frozenset({"limit", "offset", "sort", "order", "q", "min_count", "needs_check"}),
        flags=frozenset({"needs_check"}),
    )
    payload = payloads.proposal_payload(app.library.snapshot(), params, listing)
    return _json_or_html(request, payload, listing, htmlview.render_proposals(payload, listing))


def static(app: App, request: Request, params: Mapping[str, str]) -> Response:
    _reject_query(request)
    del app
    content_type = _ASSETS.get(params["name"])
    if content_type is None:
        raise HttpError(404, "not_found", "no such resource")
    return bytes_response(request, content_type, read_resource(params["name"]))


def favicon(app: App, request: Request, _params: Mapping[str, str]) -> Response:
    _reject_query(request)
    del app, request
    return empty_response(204)


def _reject_query(request: Request) -> None:
    if request.query:
        raise HttpError(400, "bad_query", "this path does not take a query string")


_PAGE = (
    Param("limit", "Page size, 1 to 200.", "integer"),
    Param("offset", "Number of matches to skip.", "integer"),
    Param("sort", "Field to sort by."),
    Param("order", "asc or desc."),
    Param("q", "Case-insensitive substring."),
    Param("since", "Inclusive YYYY-MM-DD."),
    Param("until", "Inclusive YYYY-MM-DD."),
)
_FLAKE_EXACT = (
    Param("bucket", "test, designed, infra, unknown, no-log, or pending."),
    Param("oracle", "rerun or corroborated."),
    Param("job", "Exact job name."),
    Param("job_id", "Exact job id."),
    Param("run_id", "Exact run id."),
    Param("signature", "Exact signature text."),
    Param("extraction", "pending, no-log, or extracted."),
    Param("no_log", "true or false.", "boolean"),
)
_FLAKE_QUERY: dict[str, Any] = {
    "allowed": COMMON
    | frozenset(
        {"bucket", "oracle", "job", "job_id", "run_id", "signature", "extraction", "no_log"}
    ),
    "exact": frozenset({"bucket", "oracle", "job", "job_id", "run_id", "signature", "extraction"}),
    "choices": {
        "bucket": _BUCKET_CHOICES,
        "oracle": _ORACLES,
        "extraction": frozenset({"pending", "no-log", "extracted"}),
    },
    "flags": frozenset({"no_log"}),
}

_JOB = Param("job_id", "Corpus job id.", where="path")
_RUN = Param("run_id", "Corpus run id.", where="path")
_SIG = Param("signature_id", "SHA-256 hex of the signature UTF-8.", where="path")
_FAM = Param("family_id", "SHA-256 of the family identity.", where="path")


def _routes() -> tuple[Route, ...]:
    """HTML and JSON for each resource. Order does not matter; patterns differ."""
    pairs: list[tuple[str, str, str, str, str, Handler, tuple[Param, ...]]] = [
        ("/api/health", "health", "Process is up and read-only.", "meta", "json", health, ()),
        ("/api", "index", "The JSON routes.", "meta", "json", api_index, ()),
        ("/openapi.json", "openapi", "This document.", "meta", "json", spec, ()),
        ("/", "home", "Overview of the corpus.", "ui", "html", summary, ()),
        (
            "/api/summary",
            "summary",
            "Dashboard numbers, the report header, and the week.",
            "corpus",
            "json",
            summary,
            (),
        ),
        (
            "/flakes",
            "flakes-html",
            "Flake occurrences.",
            "ui",
            "html",
            flakes,
            _PAGE + _FLAKE_EXACT,
        ),
        (
            "/api/flakes",
            "flakes",
            "Flake occurrences.",
            "corpus",
            "json",
            flakes,
            _PAGE + _FLAKE_EXACT,
        ),
        ("/flakes/{job_id}", "flake-html", "One flake.", "ui", "html", flake_one, (_JOB,)),
        ("/api/flakes/{job_id}", "flake", "One flake.", "corpus", "json", flake_one, (_JOB,)),
        (
            "/signatures",
            "signatures-html",
            "Signatures from the known-flakes report.",
            "ui",
            "html",
            signatures,
            _PAGE + _FLAKE_EXACT,
        ),
        (
            "/api/signatures",
            "signatures",
            "Signatures from the known-flakes report.",
            "signatures",
            "json",
            signatures,
            _PAGE + _FLAKE_EXACT,
        ),
        (
            "/signatures/{signature_id}",
            "signature-html",
            "One signature and its occurrences.",
            "ui",
            "html",
            signature_one,
            (_SIG, Param("limit", "Page size.", "integer"), Param("offset", "Skip.", "integer")),
        ),
        (
            "/api/signatures/{signature_id}",
            "signature",
            "One signature and its occurrences.",
            "signatures",
            "json",
            signature_one,
            (_SIG, Param("limit", "Page size.", "integer"), Param("offset", "Skip.", "integer")),
        ),
        (
            "/families",
            "families-html",
            "Suggested families. Not merged.",
            "ui",
            "html",
            families,
            _PAGE,
        ),
        (
            "/api/families",
            "families",
            "Suggested families. Not merged.",
            "signatures",
            "json",
            families,
            _PAGE,
        ),
        ("/families/{family_id}", "family-html", "One family.", "ui", "html", family_one, (_FAM,)),
        (
            "/api/families/{family_id}",
            "family",
            "One family.",
            "signatures",
            "json",
            family_one,
            (_FAM,),
        ),
        (
            "/jobs",
            "jobs-html",
            "Job names and how often they flaked.",
            "ui",
            "html",
            jobs,
            _PAGE + _FLAKE_EXACT,
        ),
        (
            "/api/jobs",
            "jobs",
            "Job names and how often they flaked.",
            "corpus",
            "json",
            jobs,
            _PAGE + _FLAKE_EXACT,
        ),
        (
            "/runs",
            "runs-html",
            "Workflow runs in the corpus.",
            "ui",
            "html",
            runs,
            _PAGE
            + (
                Param("rerun", "true when the run was re-run.", "boolean"),
                Param("corr", "true when the run carries the corroborated flag.", "boolean"),
            ),
        ),
        (
            "/api/runs",
            "runs",
            "Workflow runs in the corpus.",
            "corpus",
            "json",
            runs,
            _PAGE
            + (
                Param("rerun", "true when the run was re-run.", "boolean"),
                Param("corr", "true when the run carries the corroborated flag.", "boolean"),
            ),
        ),
        (
            "/runs/{run_id}",
            "run-html",
            "One run and its flakes.",
            "ui",
            "html",
            run_one,
            (_RUN, Param("limit", "Page size.", "integer"), Param("offset", "Skip.", "integer")),
        ),
        (
            "/api/runs/{run_id}",
            "run",
            "One run and its flakes.",
            "corpus",
            "json",
            run_one,
            (_RUN, Param("limit", "Page size.", "integer"), Param("offset", "Skip.", "integer")),
        ),
        (
            "/runs/{run_id}/jobs/{job_id}",
            "run-job-html",
            "One flake addressed by run and job.",
            "ui",
            "html",
            run_job,
            (_RUN, _JOB),
        ),
        (
            "/api/runs/{run_id}/jobs/{job_id}",
            "run-job",
            "One flake addressed by run and job.",
            "corpus",
            "json",
            run_job,
            (_RUN, _JOB),
        ),
        (
            "/trends",
            "trends-html",
            "New, rising, steady, and gone-quiet signatures.",
            "ui",
            "html",
            trend,
            _trend_params(),
        ),
        (
            "/api/trends",
            "trends",
            "New, rising, steady, and gone-quiet signatures.",
            "trends",
            "json",
            trend,
            _trend_params(),
        ),
        (
            "/quarantine",
            "quarantine-html",
            "Suggested quarantine and the audit of a local file.",
            "ui",
            "html",
            quarantine,
            _quarantine_params(),
        ),
        (
            "/api/quarantine",
            "quarantine",
            "Suggested quarantine and the audit of a local file.",
            "quarantine",
            "json",
            quarantine,
            _quarantine_params(),
        ),
        (
            "/diffs",
            "diffs-html",
            "Which flakes have a local attempt pair.",
            "ui",
            "html",
            diffs,
            _PAGE
            + _FLAKE_EXACT
            + (Param("available", "true when both logs are on disk.", "boolean"),),
        ),
        (
            "/api/diffs",
            "diffs",
            "Which flakes have a local attempt pair.",
            "diffs",
            "json",
            diffs,
            _PAGE
            + _FLAKE_EXACT
            + (Param("available", "true when both logs are on disk.", "boolean"),),
        ),
        (
            "/diffs/{job_id}",
            "diff-html",
            "Lines only in the failing attempt.",
            "ui",
            "html",
            diff_one,
            (
                _JOB,
                Param("max_lines", "Lines to keep, 1 to 200.", "integer"),
                Param("window", "Lines of context around the failure marker.", "integer"),
            ),
        ),
        (
            "/api/diffs/{job_id}",
            "diff",
            "Lines only in the failing attempt.",
            "diffs",
            "json",
            diff_one,
            (
                _JOB,
                Param("max_lines", "Lines to keep, 1 to 200.", "integer"),
                Param("window", "Lines of context around the failure marker.", "integer"),
            ),
        ),
        (
            "/proposals",
            "proposals-html",
            "Draft issue comments from a local issues file.",
            "ui",
            "html",
            proposals,
            _proposal_params(),
        ),
        (
            "/api/proposals",
            "proposals",
            "Draft issue comments from a local issues file.",
            "proposals",
            "json",
            proposals,
            _proposal_params(),
        ),
        (
            "/static/{name}",
            "static",
            "Stylesheet or script shipped with the server.",
            "ui",
            "asset",
            static,
            (Param("name", "serve.css or serve.js.", where="path"),),
        ),
        (
            "/favicon.ico",
            "favicon",
            "Empty icon so browsers stop asking.",
            "ui",
            "empty",
            favicon,
            (),
        ),
    ]
    return tuple(
        Route(
            method="GET",
            path=path,
            name=name,
            summary=summary,
            tag=tag,
            kind=kind,
            handler=handler,
            params=params,
        )
        for path, name, summary, tag, kind, handler, params in pairs
    )


def _trend_params() -> tuple[Param, ...]:
    return (
        Param("limit", "Page size.", "integer"),
        Param("offset", "Skip.", "integer"),
        Param("sort", "status, recent, total, signature, or last_seen."),
        Param("order", "asc or desc."),
        Param("q", "Substring of the signature."),
        Param("status", "new, rising, gone-quiet, or steady."),
        Param("window", "Days in each window.", "integer"),
        Param("history", "How many windows, at least 2.", "integer"),
        Param("new_min", "Minimum latest-window count for new.", "integer"),
        Param("rise_ratio", "Latest window must be at least this times the previous."),
        Param("rise_min", "Minimum latest-window count for rising.", "integer"),
        Param("quiet_min", "Minimum previous-window count for gone-quiet.", "integer"),
    )


def _quarantine_params() -> tuple[Param, ...]:
    return _PAGE + (
        Param("window", "Window length in days. Not with since.", "integer"),
        Param("min_count", "Minimum occurrences.", "integer"),
        Param("min_rate", "Minimum flakes per run."),
        Param("ttl", "Days until a suggestion expires.", "integer"),
        Param("quiet_days", "How long without an occurrence counts as quiet.", "integer"),
        Param("max", "How many suggestions to keep. 0 means all.", "integer"),
        Param("buckets", "Comma-separated bucket names."),
    )


def _proposal_params() -> tuple[Param, ...]:
    return (
        Param("limit", "Page size.", "integer"),
        Param("offset", "Skip.", "integer"),
        Param("sort", "total or issue."),
        Param("order", "asc or desc."),
        Param("q", "Substring of a signature, or an issue number."),
        Param("min_count", "Minimum rerun plus corroborated occurrences.", "integer"),
        Param("needs_check", "true or false.", "boolean"),
    )


ROUTES: tuple[Route, ...] = _routes()
