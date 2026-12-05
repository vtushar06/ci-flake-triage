"""Errors the local server can explain without a traceback.

``ConfigError`` is a bad invocation (exit 2). ``StartupError`` means the
process should not bind (exit 1): the corpus, the issues file, or the
quarantine file cannot be read. ``HttpError`` is one request. The handler
turns it into a response and keeps serving.
"""

from __future__ import annotations


class ConfigError(Exception):
    """The command line cannot be turned into a server configuration."""


class StartupError(Exception):
    """The server cannot read the files it was pointed at."""


class HttpError(Exception):
    """One request failed in a way the client should see."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers or {}
