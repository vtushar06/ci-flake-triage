"""Query strings for the list endpoints.

Unknown parameters are rejected. A typo should not look like an unfiltered
corpus. Empty values are treated as omitted so an HTML form can submit
``bucket=`` for "any" without the server storing a blank filter.

Dates are real ``YYYY-MM-DD`` calendar days. Integers are canonical
(no leading zero, no sign) so ``limit=01`` and ``limit=+5`` do not both
mean five.
"""

from __future__ import annotations

import datetime as dt
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

from .errors import HttpError

MAX_QUERY = 4096
MAX_FIELDS = 32
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
MAX_OFFSET = 1_000_000
MAX_TEXT = 500

_INT = re.compile(r"0|[1-9][0-9]*\Z")
_FLOAT = re.compile(r"0(?:\.[0-9]+)?|[1-9][0-9]*(?:\.[0-9]+)?\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")

# Shared by every list. Endpoint-specific names are added by the caller.
COMMON = frozenset({"limit", "offset", "sort", "order", "q", "since", "until"})


class QueryError(HttpError):
    """A query string the server will not guess at. Always HTTP 400."""

    def __init__(self, message: str) -> None:
        super().__init__(400, "bad_query", message)


@dataclass(frozen=True, slots=True)
class Listing:
    """One validated list request, plus the parameters needed to rebuild its URL."""

    params: dict[str, str]
    limit: int
    offset: int
    sort: str
    descending: bool
    q: str
    since: str | None
    until: str | None
    exact: dict[str, str]
    flags: dict[str, bool]

    @property
    def active(self) -> bool:
        """True when the page is not the unfiltered corpus."""
        return bool(self.q or self.since or self.until or self.exact or self.flags)

    def query_string(self, **overrides: str | None) -> str:
        """A ``?`` query that keeps every current parameter, then applies overrides.

        ``None`` drops a parameter. Offset ``0`` is omitted so the first page
        has a stable URL.
        """
        data = dict(self.params)
        for key, value in overrides.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        if data.get("offset") in {None, "0"}:
            data.pop("offset", None)
        if not data:
            return ""
        return "?" + urllib.parse.urlencode(data)


def parse_items(raw: str, allowed: frozenset[str]) -> dict[str, str]:
    """Parse ``raw`` (no leading ``?``). Reject unknown and repeated keys."""
    if len(raw) > MAX_QUERY:
        raise QueryError("query string is too long")
    if "\x00" in raw or "\r" in raw or "\n" in raw:
        raise QueryError("query string is not usable")
    try:
        parsed = urllib.parse.parse_qs(
            raw,
            keep_blank_values=True,
            strict_parsing=False,
            encoding="utf-8",
            errors="strict",
            max_num_fields=MAX_FIELDS,
            separator="&",
        )
    except ValueError as exc:
        raise QueryError("query string has too many fields") from exc
    except UnicodeError as exc:
        raise QueryError("query string is not utf-8") from exc
    out: dict[str, str] = {}
    for key, values in parsed.items():
        if key not in allowed:
            raise QueryError(f"unknown query parameter {key}")
        if len(values) != 1:
            raise QueryError(f"{key} was given more than once")
        value = values[0]
        if len(value) > MAX_TEXT:
            raise QueryError(f"{key} is too long")
        if value != "":
            out[key] = value
    return out


def listing_from(
    params: Mapping[str, str],
    *,
    sorts: Mapping[str, bool],
    default: str,
    exact_fields: frozenset[str] = frozenset(),
    exact_choices: Mapping[str, frozenset[str]] | None = None,
    flag_fields: frozenset[str] = frozenset(),
    default_limit: int = DEFAULT_LIMIT,
) -> Listing:
    """Validate the common list parameters and copy the exact/flag filters.

    ``sorts`` maps a field name to the direction used when ``order`` is
    omitted: ``True`` means descending. ``default`` is the field used when
    ``sort`` is omitted, and it must be a key of ``sorts``.
    """
    if default not in sorts:
        raise QueryError(f"unknown sort field {default}")
    limit = _int_param(params.get("limit"), "limit", default=default_limit, upper=MAX_LIMIT)
    if limit < 1:
        raise QueryError("limit must be from 1 to 200")
    offset = _int_param(params.get("offset"), "offset", default=0, upper=MAX_OFFSET)
    sort = params.get("sort", default)
    if sort not in sorts:
        names = ", ".join(sorted(sorts))
        raise QueryError(f"sort must be one of {names}")
    order = params.get("order")
    if order is None:
        descending = sorts[sort]
    elif order == "asc":
        descending = False
    elif order == "desc":
        descending = True
    else:
        raise QueryError("order must be asc or desc")
    since = _date_param(params.get("since"), "since")
    until = _date_param(params.get("until"), "until")
    if since and until and since > until:
        raise QueryError("since is after until")
    q = params.get("q", "")
    choices = exact_choices or {}
    exact: dict[str, str] = {}
    for name in sorted(exact_fields):
        value = params.get(name)
        if value is None:
            continue
        allowed = choices.get(name)
        if allowed is not None and value not in allowed:
            raise QueryError(f"{name} must be one of {', '.join(sorted(allowed))}")
        exact[name] = value
    flags: dict[str, bool] = {}
    for name in sorted(flag_fields):
        value = params.get(name)
        if value is None:
            continue
        flags[name] = _flag(value, name)
    canonical = dict(params)
    canonical["limit"] = str(limit)
    # Only echo sort when the client sent one. Detail pages allow limit and
    # offset alone; injecting sort= would make the next page a 400.
    if "sort" in params or "order" in params:
        canonical["sort"] = sort
        canonical["order"] = "desc" if descending else "asc"
    else:
        canonical.pop("sort", None)
        canonical.pop("order", None)
    if offset:
        canonical["offset"] = str(offset)
    else:
        canonical.pop("offset", None)
    return Listing(
        params=canonical,
        limit=limit,
        offset=offset,
        sort=sort,
        descending=descending,
        q=q,
        since=since,
        until=until,
        exact=exact,
        flags=flags,
    )


def require_int(
    params: Mapping[str, str],
    name: str,
    *,
    default: int,
    lower: int,
    upper: int,
) -> int:
    """An endpoint-specific integer. ``lower`` and ``upper`` are inclusive."""
    value = _int_param(params.get(name), name, default=default, upper=upper)
    if value < lower:
        raise QueryError(f"{name} must be from {lower} to {upper}")
    return value


def require_float(
    params: Mapping[str, str],
    name: str,
    *,
    default: float,
    lower: float,
    upper: float,
) -> float:
    raw = params.get(name)
    if raw is None:
        return default
    if _FLOAT.fullmatch(raw) is None:
        raise QueryError(f"{name} must be a number from {lower:g} to {upper:g}")
    value = float(raw)
    if value < lower or value > upper:
        raise QueryError(f"{name} must be a number from {lower:g} to {upper:g}")
    return value


def require_date(params: Mapping[str, str], name: str) -> dt.date | None:
    """A calendar day, or ``None`` when the parameter was omitted."""
    text = _date_param(params.get(name), name)
    if text is None:
        return None
    return dt.date.fromisoformat(text)


def page_window(total: int, listing: Listing) -> tuple[int, int]:
    """Return ``(start, stop)`` clipped to ``total``. An offset past the end is empty."""
    if listing.offset >= total:
        return total, total
    return listing.offset, min(total, listing.offset + listing.limit)


def link_header(path: str, listing: Listing, total: int) -> str | None:
    """RFC 8288 ``Link`` values for the previous and next page, or ``None``."""
    links: list[str] = []
    if listing.offset > 0:
        prev = max(0, listing.offset - listing.limit)
        links.append(f'<{path}{listing.query_string(offset=str(prev))}>; rel="prev"')
    if listing.offset + listing.limit < total:
        nxt = listing.offset + listing.limit
        links.append(f'<{path}{listing.query_string(offset=str(nxt))}>; rel="next"')
    if not links:
        return None
    return ", ".join(links)


def _int_param(raw: str | None, name: str, *, default: int, upper: int) -> int:
    if raw is None:
        return default
    if _INT.fullmatch(raw) is None:
        raise QueryError(f"{name} must be an integer from 0 to {upper}")
    value = int(raw)
    if value > upper:
        raise QueryError(f"{name} must be an integer from 0 to {upper}")
    return value


def _date_param(raw: str | None, name: str) -> str | None:
    if raw is None:
        return None
    if _DATE.fullmatch(raw) is None:
        raise QueryError(f"{name} must be YYYY-MM-DD")
    try:
        parsed = dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise QueryError(f"{name} must be YYYY-MM-DD") from exc
    return parsed.isoformat()


def _flag(raw: str, name: str) -> bool:
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise QueryError(f"{name} must be true or false")
