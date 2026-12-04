"""Run the commands a composite action asks for.

The workflow passes repository, workflow, data directory and the command list
through the environment, so none of those strings are interpolated into the
shell script. Each line is split and executed as an argv. The token stays in
``GH_TOKEN``, which is where ``gh`` reads it, and is never an argument.

``-P`` keeps the caller's working directory off ``sys.path``. The smoke job
runs with this repository as its working directory, and that tree contains
the same package the action just installed.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

ENV_REPO = "FLAKETRIAGE_ACTION_REPO"
ENV_WORKFLOW = "FLAKETRIAGE_ACTION_WORKFLOW"
ENV_DATA_DIR = "FLAKETRIAGE_ACTION_DATA_DIR"
ENV_COMMANDS = "FLAKETRIAGE_ACTION_COMMANDS"
ENV_ACTION_PATH = "FLAKETRIAGE_ACTION_PATH"

# scan's optional flags that take a value. Anything else starting with "-"
# is left as a flag, and a following token is a positional. --limit=10 is
# one token and needs no entry here.
_SCAN_VALUE_FLAGS = frozenset({"--limit", "--created"})

_REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_WORKFLOW_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml$")

Runner = Callable[[Sequence[str]], int]


class ActionUsageError(Exception):
    """The action inputs cannot be turned into a flaketriage command."""


def parse_commands(text: str) -> list[list[str]]:
    """Split a command list. Blank lines and full-line comments are skipped."""
    commands: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parts = shlex.split(line, posix=True)
        except ValueError as exc:
            raise ActionUsageError(f"could not parse command {line!r}: {exc}") from exc
        if parts:
            commands.append(parts)
    if not commands:
        raise ActionUsageError("commands input is empty")
    return commands


def reports_dir(data_dir: str) -> str:
    """Directory ``report``, ``weekly`` and ``propose`` write into."""
    return str(Path(_validate_data_dir(data_dir)) / "reports")


def build_invocations(
    commands: Sequence[Sequence[str]],
    *,
    repo: str,
    workflow: str,
    data_dir: str,
    interpreter: str = sys.executable,
) -> list[list[str]]:
    """Argv for each command, with ``--data-dir`` in front of the subcommand.

    A ``scan`` line with no repository of its own gets ``repo`` and
    ``workflow``. A ``scan`` line that already names both keeps them. Flags
    stay after the two positionals, which is the order the CLI accepts.
    """
    root = _validate_data_dir(data_dir)
    if not commands:
        raise ActionUsageError("commands input is empty")
    prefix = [interpreter, "-P", "-m", "flaketriage", "--data-dir", root]
    invocations: list[list[str]] = []
    for parts in commands:
        owned = list(parts)
        _reject_data_dir_flag(owned)
        if owned[0] == "scan":
            owned = _scan_command(owned, repo.strip(), workflow.strip())
        invocations.append([*prefix, *owned])
    return invocations


def default_runner(argv: Sequence[str]) -> int:
    """Run one invocation. The child inherits the process environment."""
    shown = " ".join(shlex.quote(part) for part in argv)
    print("+ " + shown, flush=True)
    completed = subprocess.run(list(argv), check=False)
    return completed.returncode


def main(
    env: Mapping[str, str] | None = None,
    runner: Runner | None = None,
) -> int:
    """Execute the action. Usage errors exit 2. A command's status is returned as-is."""
    source = os.environ if env is None else env
    run = default_runner if runner is None else runner
    try:
        invocations = build_invocations(
            parse_commands(source.get(ENV_COMMANDS, "")),
            repo=source.get(ENV_REPO, ""),
            workflow=source.get(ENV_WORKFLOW, ""),
            data_dir=source.get(ENV_DATA_DIR, ""),
        )
        _publish_output("reports-dir", reports_dir(source.get(ENV_DATA_DIR, "")), source)
    except ActionUsageError as exc:
        print(f"flaketriage action: {exc}", file=sys.stderr)
        return 2
    for argv in invocations:
        try:
            code = run(argv)
        except FileNotFoundError as exc:
            print(f"flaketriage action: could not run {argv[0]}: {exc}", file=sys.stderr)
            return 1
        if code != 0:
            return code
    return 0


def _validate_data_dir(data_dir: str) -> str:
    root = data_dir.strip()
    if not root:
        raise ActionUsageError("data-dir is empty")
    if any(char in root for char in "\n\r\x00"):
        raise ActionUsageError("data-dir must be a single path")
    if root.startswith("-"):
        raise ActionUsageError("data-dir must be a path, not a flag")
    return root


def _reject_data_dir_flag(parts: Sequence[str]) -> None:
    for token in parts:
        if token == "--data-dir" or token.startswith("--data-dir="):
            raise ActionUsageError(
                "the data-dir input is how --data-dir is set; remove it from the command line"
            )


def _scan_command(parts: list[str], repo: str, workflow: str) -> list[str]:
    positionals, flags = _split_scan(parts)
    if len(positionals) == 0:
        target = [_require_repo(repo), _require_workflow(workflow)]
    elif len(positionals) == 2:
        target = [_require_repo(positionals[0]), _require_workflow(positionals[1])]
    else:
        shown = shlex.join(parts)
        raise ActionUsageError(
            "scan takes a repository and a workflow file, or neither of them "
            "so the repo and workflow inputs are used; "
            f"got {len(positionals)} in {shown!r}. "
            "Value flags on a scan line are --limit and --created."
        )
    return ["scan", *target, *flags]


def _split_scan(parts: Sequence[str]) -> tuple[list[str], list[str]]:
    positionals: list[str] = []
    flags: list[str] = []
    index = 1
    ended = False
    while index < len(parts):
        token = parts[index]
        if ended or token == "-" or not token.startswith("-"):
            positionals.append(token)
            index += 1
            continue
        if token == "--":
            ended = True
            index += 1
            continue
        flags.append(token)
        name = token.split("=", 1)[0]
        if "=" not in token and name in _SCAN_VALUE_FLAGS:
            if index + 1 >= len(parts):
                raise ActionUsageError(f"{name} needs a value in {shlex.join(parts)!r}")
            flags.append(parts[index + 1])
            index += 2
            continue
        index += 1
    return positionals, flags


def _require_repo(repo: str) -> str:
    if ".." in repo or _REPO_NAME.fullmatch(repo) is None:
        raise ActionUsageError(f"repo must look like owner/name, got {repo!r}")
    return repo


def _require_workflow(workflow: str) -> str:
    bad_path = "/" in workflow or "\\" in workflow or ".." in workflow
    if bad_path or _WORKFLOW_NAME.fullmatch(workflow) is None:
        raise ActionUsageError(
            f"workflow must be a file name ending in .yml or .yaml, got {workflow!r}"
        )
    return workflow


def _publish_output(name: str, value: str, env: Mapping[str, str]) -> None:
    path = env.get("GITHUB_OUTPUT")
    if not path:
        return
    marker = f"flaketriage_{uuid.uuid4().hex}"
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(f"{name}<<{marker}\n{value}\n{marker}\n")


if __name__ == "__main__":
    sys.exit(main())
