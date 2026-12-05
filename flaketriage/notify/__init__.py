"""Notification sinks.

Delivery is a dry run unless the caller passes ``send=True``. Webhook
payloads are built either way. GitHub text is a markdown file in the
shape of a proposed comment, and email is an ``.eml`` file. Neither of
those calls GitHub or an SMTP server.

The public entry points are :func:`load_config` and :func:`run`.
"""

from __future__ import annotations

from .config import NotifyConfig, load_config
from .deliver import Report, format_report, run
from .send import NotifyError
from .state import StateError

__all__ = [
    "NotifyConfig",
    "NotifyError",
    "Report",
    "StateError",
    "format_report",
    "load_config",
    "run",
]
