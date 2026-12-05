"""Helpers for the local server tests. No sockets unless a test asks."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from flaketriage.store import load_state, migrate, save_state
from flaketriage.types import Corpus
from flaketriage.web.app import App
from flaketriage.web.config import ServeConfig
from flaketriage.web.respond import Response

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 4)


def mini_state() -> Corpus:
    raw = json.loads((ROOT / "tests" / "fixtures" / "corpus" / "mini.json").read_text())
    return migrate(raw)


def install_mini() -> Corpus:
    state = mini_state()
    save_state(state)
    return state


def make_app(**overrides: Any) -> App:
    config = ServeConfig(
        host=overrides.get("host", "127.0.0.1"),
        port=overrides.get("port", 8765),
        today=overrides.get("today", TODAY),
        allow_remote=overrides.get("allow_remote", False),
        loopback=overrides.get("loopback", True),
        quarantine_path=overrides.get("quarantine_path"),
        issues_path=overrides.get("issues_path"),
        logs_path=overrides.get("logs_path"),
        load_state=overrides.get("load_state", load_state),
    )
    return App(config)


def call(
    app: App,
    target: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> Response:
    merged = {"host": f"{host}:{port}"}
    if headers:
        merged.update({key.lower(): value for key, value in headers.items()})
    return app.handle(
        method=method,
        target=target,
        headers=merged,
        bound_host=host,
        bound_port=port,
    )


def json_body(response: Response) -> Any:
    return json.loads(response.body.decode("utf-8"))
