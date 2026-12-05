"""Read-only local HTTP server for a flake corpus.

``flaketriage serve`` binds it. The handlers are importable without starting
a socket, which is how the tests call them.
"""

from __future__ import annotations

from .app import App
from .config import ServeConfig
from .server import FlakeServer, make_server, serve_until_signal

__all__ = [
    "App",
    "FlakeServer",
    "ServeConfig",
    "make_server",
    "serve_until_signal",
]
