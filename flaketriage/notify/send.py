"""POST one JSON body to a webhook.

Redirects are refused and proxy variables are ignored, so the payload
goes only to the host in the URL. The path and query are not included
in errors: an incoming-webhook URL is a credential.

Tests pass ``opener``. The default opener is what the suite's network
guard refuses.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from .. import __version__

DEFAULT_TIMEOUT = 10.0
_LOCAL = frozenset({"localhost", "127.0.0.1", "::1"})


class NotifyError(Exception):
    """A notification cannot be built or delivered."""


Opener = Callable[..., Any]


def redact_url(url: str) -> str:
    """Scheme and host only. The path of a webhook URL is the secret."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parts.port:
        host = f"{host}:{parts.port}"
    scheme = parts.scheme or "https"
    if not host:
        return f"{scheme}://…"
    return f"{scheme}://{host}/…"


def check_url(url: str, *, allow_insecure: bool) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"https", "http"} or not parts.netloc:
        raise NotifyError(f"webhook URL {redact_url(url)} is not an http(s) URL")
    if parts.username or parts.password:
        raise NotifyError(f"webhook URL {redact_url(url)} must not carry a username or password")
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme == "http" and host not in _LOCAL and not allow_insecure:
        raise NotifyError(
            f"webhook URL {redact_url(url)} must be https "
            "(http is allowed for localhost, or with allow_insecure_http)"
        )


def post_json(
    url: str,
    payload: bytes,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    opener: Opener | None = None,
    allow_insecure: bool = False,
) -> int:
    """POST ``payload`` and return the status code. 2xx only."""
    check_url(url, allow_insecure=allow_insecure)
    if timeout <= 0:
        raise NotifyError("timeout must be greater than 0")
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/plain;q=0.9",
            "User-Agent": f"flaketriage/{__version__}",
        },
    )
    open_request = opener if opener is not None else _open
    try:
        with open_request(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0) or response.getcode())
            # Drain a bounded prefix so the connection can be reused, and
            # so a chatty error page is not kept.
            response.read(2048)
    except NotifyError:
        raise
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        raise NotifyError(f"{redact_url(url)}: {_safe(url, exc)}") from exc
    if status < 200 or status >= 300:
        raise NotifyError(f"{redact_url(url)}: HTTP {status}")
    return status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise NotifyError(f"webhook redirected ({code}); redirects are not followed")


def _open(request: urllib.request.Request, timeout: float = DEFAULT_TIMEOUT) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


def _safe(url: str, exc: BaseException) -> str:
    text = str(exc) or exc.__class__.__name__
    if url and url in text:
        text = text.replace(url, redact_url(url))
    parts = urllib.parse.urlsplit(url)
    if parts.path and parts.path != "/" and parts.path in text:
        text = text.replace(parts.path, "/…")
    if parts.query and parts.query in text:
        text = text.replace(parts.query, "…")
    return text[:300]
