"""Where the tool reads and writes.

The data directory is ``--data-dir``, then the ``FLAKETRIAGE_HOME``
environment variable, then the current directory. That directory is the
workspace. The checkout layout hangs off it: ``data/corpus.json``,
``data/labels.json``, ``data/journals/`` and ``reports/``.

Bundled files (the cause list, the classify prompt) ship in the package.
A file of the same name placed directly in the workspace replaces the
bundled copy, so a checkout can tune them without editing the install.
"""

import os
from pathlib import Path


class _Settings:
    def __init__(self) -> None:
        self.data_dir: Path | None = None


_settings = _Settings()


def set_data_dir(path: str | Path | None) -> None:
    """Pin the data directory for this process. ``None`` clears the pin."""
    if path is None or path == "":
        _settings.data_dir = None
        return
    _settings.data_dir = Path(path).expanduser().resolve()


def data_dir() -> Path:
    """Workspace root. See the module docstring for the precedence."""
    if _settings.data_dir is not None:
        return _settings.data_dir
    env = os.environ.get("FLAKETRIAGE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return Path.cwd().resolve()


def corpus_path() -> Path:
    return data_dir() / "data" / "corpus.json"


def reports_dir() -> Path:
    return data_dir() / "reports"


def journals_dir() -> Path:
    return data_dir() / "data" / "journals"


def labels_path() -> Path:
    return data_dir() / "data" / "labels.json"


def resource(name: str) -> Path:
    """Bundled ``name``, or the workspace file of that name when it exists."""
    override = data_dir() / name
    if override.is_file():
        return override
    return Path(__file__).resolve().parent / "resources" / name


def write_error_message(exc: OSError, *dests: Path) -> str:
    """One line for an output file that could not be written.

    ``dests`` are the files the command was writing. A path that is already
    a directory, or one that sits under a plain file, gets a message that
    names it. Anything else falls back to the operating system's reason.
    """
    for dest in dests:
        if dest.is_dir():
            return f"{dest} is a directory"
        for parent in dest.parents:
            if parent.is_file():
                return f"{parent} is not a directory"
    target = dests[0] if dests else exc.filename
    reason = exc.strerror or str(exc)
    return f"cannot write {target}: {reason}"
