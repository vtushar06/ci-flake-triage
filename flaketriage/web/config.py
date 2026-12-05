"""What ``flaketriage serve`` is allowed to bind and read.

The corpus still comes from ``--data-dir`` / ``FLAKETRIAGE_HOME`` / the
current directory, the same precedence as every other command. Paths named
here (a quarantine file, an issues file, a log directory) are the caller's
paths, resolved against the current directory, and they are only read.

Binding every interface is refused. A non-loopback address needs
``--allow-remote`` because the server has no authentication.
"""

from __future__ import annotations

import argparse
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..trend import parse_today
from ..types import Corpus
from .errors import ConfigError

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


@dataclass(frozen=True, slots=True)
class ServeConfig:
    """One process. ``today`` is fixed at startup so a long run does not move."""

    host: str
    port: int
    today: date
    allow_remote: bool
    loopback: bool
    quarantine_path: Path | None
    issues_path: Path | None
    logs_path: Path | None
    load_state: Callable[[], Corpus]


def config_from_args(
    args: argparse.Namespace,
    *,
    load_state: Callable[[], Corpus],
) -> ServeConfig:
    """Build a config from parsed flags. Raises ``ConfigError`` on a bad flag."""
    host, loopback = parse_bind_host(str(getattr(args, "host", DEFAULT_HOST)))
    port = parse_port(getattr(args, "port", DEFAULT_PORT))
    allow_remote = bool(getattr(args, "allow_remote", False))
    if not loopback and not allow_remote:
        raise ConfigError(
            f"refusing to bind {host} without --allow-remote; the server has no authentication"
        )
    try:
        today = parse_today(getattr(args, "today", None))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return ServeConfig(
        host=host,
        port=port,
        today=today,
        allow_remote=allow_remote,
        loopback=loopback,
        quarantine_path=_optional_file(getattr(args, "quarantine", None), "quarantine"),
        issues_path=_optional_file(getattr(args, "issues", None), "issues"),
        logs_path=_optional_dir(getattr(args, "logs", None)),
        load_state=load_state,
    )


def parse_bind_host(value: str) -> tuple[str, bool]:
    """Return ``(address, is_loopback)``.

    ``localhost`` is accepted as a name because that is what a browser puts
    in the URL. Anything else has to be an IP: binding a hostname would ask
    DNS where to listen.
    """
    text = value.strip()
    if text == "":
        raise ConfigError("host is empty")
    if any(char in text for char in " \t\r\n/\\"):
        raise ConfigError("host is not an IP address or localhost")
    if text.casefold() == "localhost":
        return "localhost", True
    literal = text[1:-1] if text.startswith("[") and text.endswith("]") else text
    try:
        parsed = ipaddress.ip_address(literal)
    except ValueError as exc:
        raise ConfigError("host must be an IP address or localhost") from exc
    if parsed.is_unspecified:
        raise ConfigError("refusing to bind every interface; pass 127.0.0.1, ::1, or one address")
    if parsed.is_multicast:
        raise ConfigError("refusing to bind a multicast address")
    rendered = str(parsed)
    return rendered, bool(parsed.is_loopback)


def parse_port(value: object) -> int:
    """``0`` asks the kernel for an ephemeral port. Anything else is 1..65535."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("port must be an integer from 0 to 65535")
    if value < 0 or value > 65535:
        raise ConfigError("port must be an integer from 0 to 65535")
    return value


def display_url(host: str, port: int) -> str:
    """A URL the operator can open. IPv6 literals are bracketed."""
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}/"


def _optional_file(value: object, label: str) -> Path | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{label} path must be a file")
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ConfigError(f"{label} file does not exist: {value}")
    return path


def _optional_dir(value: object) -> Path | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ConfigError("logs path must be a directory")
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ConfigError(f"logs directory does not exist: {value}")
    return path
