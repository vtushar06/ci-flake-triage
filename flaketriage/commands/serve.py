"""``serve`` command: a local read-only browser and JSON API.

The corpus is the one every other command reads. ``--today`` is the date
the report, the week, and the trend windows are computed against, the same
way ``trend`` and ``quarantine`` take a date. The default is the current
UTC day, read once at startup.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..store import load_state
from ..web.config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, config_from_args, display_url
from ..web.errors import StartupError
from ..web.server import make_server, serve_until_signal

_DESCRIPTION = """\
Serve the corpus already on disk.

  http://127.0.0.1:8765/            HTML overview
  http://127.0.0.1:8765/openapi.json  API description

The process does not call GitHub and it does not write the corpus, a
quarantine file, or a report. Logs for attempt diffs are read from --logs
when that directory is passed. Issue drafts are built from --issues, a
local JSON file, and never from the network.

Bind address defaults to 127.0.0.1. --allow-remote is required for any
other address, and there is still no authentication.
"""


def register(subparsers: Any) -> None:
    """Add the ``serve`` subcommand. One call from the top-level parser."""
    parser = subparsers.add_parser(
        "serve",
        help="serve a read-only local browser and JSON API",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help="address to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="port to bind, or 0 for an ephemeral port (default: %(default)s)",
    )
    parser.add_argument(
        "--today",
        metavar="YYYY-MM-DD",
        help="UTC day reports and trends are computed against (default: today)",
    )
    parser.add_argument(
        "--quarantine",
        metavar="FILE",
        help="quarantine TOML to audit; the file is not modified",
    )
    parser.add_argument(
        "--issues",
        metavar="FILE",
        help="local JSON list of issues for matches and draft comments",
    )
    parser.add_argument(
        "--logs",
        metavar="DIR",
        help="directory of <job-id>.fail.log and <job-id>.pass.log files",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="permit a non-loopback bind address; the server still has no authentication",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    try:
        config = config_from_args(args, load_state=load_state)
    except ConfigError as exc:
        print(f"serve: {exc}", file=sys.stderr)
        return 2
    try:
        server = make_server(config)
    except StartupError as exc:
        print(f"serve: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        detail = exc.strerror or str(exc)
        print(f"serve: could not bind {config.host}:{config.port}: {detail}", file=sys.stderr)
        return 1
    raw_host, raw_port = server.server_address[:2]
    host = raw_host.decode("ascii") if isinstance(raw_host, bytes) else str(raw_host)
    port = int(raw_port)
    if not config.loopback:
        print(
            f"serve: {host} is not loopback and this server has no authentication",
            file=sys.stderr,
        )
    print(f"serving {display_url(host, port)}", flush=True)
    try:
        serve_until_signal(server)
    except KeyboardInterrupt:
        return 0
    return 0
