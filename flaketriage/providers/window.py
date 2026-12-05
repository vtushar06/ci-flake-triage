"""The ``--created`` window, as inclusive UTC days.

GitHub accepts the window as a query string. GitLab wants two timestamps.
Both forms describe the same days: a pipeline created on the last day is
inside the window, and one created on the next midnight is not.

``created_before`` is the midnight that ends the window, so a server that
compares with ``<`` and a server that compares with ``<=`` both keep the
whole last day. The single extra instant a ``<=`` comparison would add is
the following midnight.
"""

from __future__ import annotations

import datetime as dt

_DAY = "%Y-%m-%d"


class WindowError(SystemExit):
    """The window text is not a form this tool accepts."""


def parse_created(value: str | None) -> tuple[str | None, str | None]:
    """Return ``(created_after, created_before)`` as UTC timestamps.

    ``None`` or ``""`` means no bound. Accepted forms, matching the
    Actions runs listing:

    - ``YYYY-MM-DD``
    - ``YYYY-MM-DD..YYYY-MM-DD``
    - ``YYYY-MM-DD..*`` and ``*..YYYY-MM-DD``
    - ``>=YYYY-MM-DD`` and ``<=YYYY-MM-DD``
    """
    if value is None:
        return None, None
    text = value.strip()
    if text == "":
        return None, None
    if ".." in text:
        left, right = text.split("..", 1)
        if ".." in right:
            raise WindowError(_help(text))
        after = None if left in ("", "*") else _start(left)
        before = None if right in ("", "*") else _end(right)
        if after is not None and before is not None and after >= before:
            raise WindowError(f"created window {text!r} ends before it starts")
        return after, before
    if text.startswith(">="):
        return _start(text[2:]), None
    if text.startswith("<="):
        return None, _end(text[2:])
    if len(text) == 10:
        return _start(text), _end(text)
    raise WindowError(_help(text))


def _start(text: str) -> str:
    return f"{_day(text).isoformat()}T00:00:00Z"


def _end(text: str) -> str:
    day = _day(text) + dt.timedelta(days=1)
    return f"{day.isoformat()}T00:00:00Z"


def _day(text: str) -> dt.date:
    raw = text.strip()
    try:
        parsed = dt.date.fromisoformat(raw)
    except ValueError:
        raise WindowError(f"created window has a bad date {raw!r}") from None
    # fromisoformat accepts YYYY-MM-DD and also YYYYMMDD on some versions.
    # The window syntax uses dashes, so a bare 8-digit day is a typo.
    if parsed.isoformat() != raw:
        raise WindowError(f"created window has a bad date {raw!r}")
    return parsed


def _help(text: str) -> str:
    return (
        f"created window {text!r} is not YYYY-MM-DD, "
        "YYYY-MM-DD..YYYY-MM-DD, >=YYYY-MM-DD, or <=YYYY-MM-DD"
    )
