"""Render notifications. The default is a dry run.

``--send`` is what POSTs a webhook. The GitHub sink writes markdown and
the email sink writes an ``.eml`` file on that same flag; neither talks
to GitHub or to an SMTP server. ``--dry-run`` is accepted and is the
default when ``--send`` is absent.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

from .. import store
from ..notify import NotifyError, StateError, format_report, load_config, run
from ..policy import PolicyError, tracked_from_document
from ..quarantine import QuarantineError, parse_toml


def register(subparsers: Any) -> None:
    command = subparsers.add_parser(
        "notify",
        help="render flake notifications; dry-run unless --send",
        description=(
            "Render Slack, Teams, webhook, GitHub, and email notifications "
            "from the policy file. The default is a dry run and writes nothing. "
            "--send POSTs webhook payloads and writes the GitHub and email files. "
            "Nothing is posted to GitHub."
        ),
    )
    command.add_argument("--config", metavar="FILE", help="notify TOML (default: notify.toml)")
    command.add_argument(
        "--dry-run",
        action="store_true",
        help="render only (this is the default)",
    )
    command.add_argument(
        "--send",
        action="store_true",
        help="POST webhooks and write GitHub and email files",
    )
    command.add_argument(
        "--flush",
        action="store_true",
        help="send the pending digest now, ignoring its batch window",
    )
    command.add_argument("--today", type=_date_arg, help="UTC date for the policy (YYYY-MM-DD)")
    command.add_argument(
        "--now",
        type=_time_arg,
        help="UTC timestamp for dedup and digests (YYYY-MM-DDTHH:MM:SSZ)",
    )
    command.add_argument(
        "--quarantine",
        metavar="FILE",
        help="quarantine list; release rules apply to signatures in this file",
    )
    command.add_argument(
        "--sink",
        action="append",
        default=None,
        help="limit delivery to this sink (repeatable)",
    )
    command.set_defaults(func=_notify)


def _notify(args: argparse.Namespace) -> int:
    if args.send and args.dry_run:
        print("pass either --send or --dry-run, not both", file=sys.stderr)
        return 2
    try:
        config = load_config(_config_path(args.config))
        today, now = _clock(args)
        tracked = None
        if args.quarantine:
            path = Path(args.quarantine)
            if not path.is_file():
                raise QuarantineError(f"{path}: no such file")
            tracked = tracked_from_document(parse_toml(path.read_text(encoding="utf-8")))
        report = run(
            config,
            store.load_state(),
            today=today,
            now=now,
            send=bool(args.send),
            flush=bool(args.flush),
            only_sinks=frozenset(args.sink) if args.sink else None,
            tracked=tracked,
        )
    except (
        NotifyError,
        PolicyError,
        StateError,
        QuarantineError,
        OSError,
        UnicodeDecodeError,
    ) as exc:
        print(exc, file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"corpus or notify state is not valid JSON: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(format_report(report))
    return 0 if report.ok else 1


def _config_path(value: str | None) -> Path:
    if value:
        return Path(value)
    direct = Path("notify.toml")
    if direct.is_file():
        return direct
    from ..paths import data_dir

    found = data_dir() / "notify.toml"
    if found.is_file():
        return found
    raise NotifyError(f"pass --config; looked for {direct.resolve()} and {found}")


def _clock(args: argparse.Namespace) -> tuple[date, datetime]:
    today = cast(date | None, args.today)
    now = cast(datetime | None, args.now)
    if today is not None and now is not None and now.date() != today:
        raise NotifyError(
            f"--today {today.isoformat()} and --now {now.strftime('%Y-%m-%dT%H:%M:%SZ')} "
            "are different dates"
        )
    if now is None and today is None:
        now = datetime.now(UTC)
        return now.date(), now
    if now is None:
        assert today is not None
        return today, datetime(today.year, today.month, today.day, tzinfo=UTC)
    return now.date(), now


def _date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date: {value}") from None


def _time_arg(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"not a timestamp: {value} (use YYYY-MM-DDTHH:MM:SSZ)"
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
