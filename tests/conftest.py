"""Fixtures shared by the suite.

``workspace`` points the tool at a temporary directory so a test cannot write
the real corpus. The guard fails a test that shells out to ``gh`` or opens a
network connection. A test that needs a GitHub response installs ``fakegh``.
A test that needs a GitLab response installs ``fakegitlab``.
"""

import socket
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from flaketriage import paths
from flaketriage.providers.select import reset as reset_provider

_CI_ENV = (
    "GITLAB_URL",
    "GITLAB_HOST",
    "GITLAB_TOKEN",
    "GITLAB_PRIVATE_TOKEN",
    "GITLAB_TOKEN_TYPE",
    "CI_JOB_TOKEN",
    "GITLAB_HTTP_TIMEOUT",
    "GITLAB_TRACE_MAX_BYTES",
    "GITLAB_CA_BUNDLE",
)

_REAL_RUN = subprocess.run


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    paths.set_data_dir(None)
    reset_provider()
    for name in _CI_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FLAKETRIAGE_HOME", str(tmp_path))
    yield tmp_path
    paths.set_data_dir(None)
    reset_provider()


@pytest.fixture(autouse=True)
def _block_gh_and_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse_run(args: object, *pos: object, **kwargs: object) -> object:
        argv = list(args) if isinstance(args, (list, tuple)) else [args]
        command = str(argv[0]) if argv else ""
        if command == "gh" or command.endswith("/gh"):
            raise AssertionError(f"test tried to run gh: {args!r}")
        return _REAL_RUN(args, *pos, **kwargs)  # type: ignore[arg-type]

    def refuse_urlopen(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"test tried to open a network url: {args[:1]!r}")

    def refuse_connect(address: object, *args: object, **kwargs: object) -> object:
        raise AssertionError(f"test tried to open a network connection: {address!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)
    monkeypatch.setattr(urllib.request, "urlopen", refuse_urlopen)
    monkeypatch.setattr(socket, "create_connection", refuse_connect)
