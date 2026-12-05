"""Host check, path normalisation, and the headers every response carries.

The host check is what stops a browser page on another origin from using
this server as a confused deputy. The connection is already on the
address we bound; the header still has to name that server, or a loopback
name when we are bound to loopback. ``evil.example`` pointing at
127.0.0.1 is rejected.

Path segments are decoded once. ``..``, a null, or a backslash is rejected
rather than resolved, including when it arrives percent-encoded. Static
files are a fixed allow-list read from the package (or a same-named file
in the workspace) and a symlink that leaves that directory is not served.
"""

from __future__ import annotations

import os
import stat
import urllib.parse
from pathlib import Path

from .. import paths
from .errors import HttpError

MAX_TARGET = 4096
MAX_RESOURCE = 256 * 1024

# Loopback binds accept the names a browser actually sends. The set is
# names, not a DNS lookup: looking the header up would defeat the check.
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'; "
    "connect-src 'self'"
)

_PACKAGE_RESOURCES = Path(__file__).resolve().parent.parent / "resources"


def security_headers() -> tuple[tuple[str, str], ...]:
    """Headers that do not depend on the body. Safe to send on errors too."""
    return (
        ("Content-Security-Policy", CSP),
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "DENY"),
        ("Referrer-Policy", "no-referrer"),
        ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
        ("Cross-Origin-Resource-Policy", "same-origin"),
        ("X-Robots-Tag", "noindex, nofollow"),
        ("Cache-Control", "private, no-cache"),
    )


def normalize_path(target: str) -> tuple[str, str]:
    """Return ``(path, query)`` for an origin-form request target.

    ``*`` is preserved so ``OPTIONS *`` can be answered. A scheme, an
    authority, or a traversal segment is a 400, not a file lookup.
    """
    if target == "*":
        return "*", ""
    if len(target) > MAX_TARGET:
        raise HttpError(414, "uri_too_long", "request target is too long")
    if any(char in target for char in "\x00\\\r\n"):
        raise HttpError(400, "bad_path", "request target is not usable")
    if "://" in target or target.startswith("//"):
        raise HttpError(400, "bad_path", "request target must be an origin path")
    parts = urllib.parse.urlsplit(target)
    if parts.scheme or parts.netloc:
        raise HttpError(400, "bad_path", "request target must be an origin path")
    try:
        decoded = urllib.parse.unquote(parts.path, errors="strict")
    except UnicodeError as exc:
        raise HttpError(400, "bad_path", "path is not utf-8") from exc
    if "\x00" in decoded or "\\" in decoded:
        raise HttpError(400, "bad_path", "request target is not usable")
    segments: list[str] = []
    for segment in decoded.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise HttpError(400, "bad_path", "path traversal is not allowed")
        segments.append(segment)
    if not segments:
        return "/", parts.query
    return "/" + "/".join(segments), parts.query


def check_host(
    value: str | None,
    *,
    bound_host: str,
    bound_port: int,
    loopback: bool,
) -> None:
    """Reject a Host header that does not name this listener.

    The port, when present, has to be the port we bound. Browsers send it
    for any port other than 80. A missing port is accepted: some clients
    omit it, and the name check is the control that matters.
    """
    if value is None or value.strip() == "":
        raise HttpError(400, "bad_host", "Host header is required")
    if any(char in value for char in "\r\n\x00 @"):
        raise HttpError(400, "bad_host", "Host header is not usable")
    name, port = _split_host(value.strip())
    if port is not None and port != bound_port:
        raise HttpError(400, "bad_host", "Host port does not match this server")
    folded = name.casefold()
    allowed = {bound_host.casefold()}
    if loopback:
        allowed |= LOOPBACK_NAMES
    if folded not in allowed:
        raise HttpError(400, "bad_host", "Host is not this server")


def header_map(items: list[tuple[str, str]]) -> dict[str, str]:
    """Lower-cased headers. A repeated header is rejected, not merged."""
    found: dict[str, list[str]] = {}
    for key, value in items:
        if "\r" in value or "\n" in value or "\x00" in value:
            raise HttpError(400, "bad_header", "header value is not usable")
        found.setdefault(key.lower(), []).append(value.strip())
    out: dict[str, str] = {}
    for key, values in found.items():
        if len(values) != 1:
            raise HttpError(400, "bad_header", f"{key} was given more than once")
        out[key] = values[0]
    return out


def reject_body(headers: dict[str, str]) -> None:
    """GET and HEAD carry no body. A client that sends one is turned away.

    The bytes are not read. ``Connection: close`` drops them with the socket,
    so a large body cannot be stored.
    """
    if "transfer-encoding" in headers:
        raise HttpError(400, "no_body", "this server does not accept a request body")
    raw = headers.get("content-length")
    if raw is None:
        return
    if not raw.isdigit():
        raise HttpError(400, "no_body", "Content-Length is not usable")
    if int(raw) != 0:
        raise HttpError(400, "no_body", "this server does not accept a request body")


def read_resource(name: str) -> bytes:
    """Read one bundled file, or the workspace file of the same name.

    ``name`` is a single path segment chosen by the server, never by the
    request. The workspace copy has to stay inside the data directory after
    resolving symlinks. The same rule applies to the copy in the package.
    """
    if "/" in name or name in {"", ".", ".."} or "\\" in name or "\x00" in name:
        raise HttpError(404, "not_found", "no such resource")
    data_root = paths.data_dir()
    override = data_root / name
    if override.is_symlink() or override.is_file():
        return _read_inside(override, data_root)
    return _read_inside(_PACKAGE_RESOURCES / name, _PACKAGE_RESOURCES)


def _split_host(value: str) -> tuple[str, int | None]:
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            raise HttpError(400, "bad_host", "Host header is not usable")
        name = value[1:end]
        rest = value[end + 1 :]
        if rest == "":
            return _host_name(name), None
        if not rest.startswith(":"):
            raise HttpError(400, "bad_host", "Host header is not usable")
        return _host_name(name), _port(rest[1:])
    if value.count(":") > 1:
        raise HttpError(400, "bad_host", "Host header is not usable")
    if ":" in value:
        name, _, port_text = value.rpartition(":")
        return _host_name(name), _port(port_text)
    return _host_name(value), None


def _host_name(name: str) -> str:
    if name == "" or "%" in name or "/" in name:
        raise HttpError(400, "bad_host", "Host header is not usable")
    return name


def _port(text: str) -> int:
    if not text.isdigit() or len(text) > 5:
        raise HttpError(400, "bad_host", "Host port is not usable")
    port = int(text)
    if port < 1 or port > 65535:
        raise HttpError(400, "bad_host", "Host port is not usable")
    return port


def _read_inside(candidate: Path, root: Path) -> bytes:
    root_resolved = root.resolve()
    if candidate.is_symlink():
        target = candidate.resolve()
        if not _inside(target, root_resolved) or not target.is_file():
            raise HttpError(403, "path", "resource escapes its directory")
        path = target
    else:
        if not candidate.is_file():
            raise HttpError(404, "not_found", "resource is not a file")
        path = candidate.resolve()
        if not _inside(path, root_resolved):
            raise HttpError(403, "path", "resource escapes its directory")
    flags = os.O_RDONLY | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise HttpError(403, "path", "resource could not be read safely") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise HttpError(403, "path", "resource is not a regular file")
        # Size is checked before the read so a huge override cannot be pulled
        # into memory. The read is still capped in case the file grows.
        if info.st_size > MAX_RESOURCE:
            raise HttpError(500, "resource", "resource is larger than 256 KiB")
        data = os.read(fd, MAX_RESOURCE + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_RESOURCE:
        raise HttpError(500, "resource", "resource is larger than 256 KiB")
    return data


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
