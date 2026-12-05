"""Local failing/passing logs, diffed with ``attemptdiff.diff``.

The diff command fetches both logs from GitHub. This server does not.
``--logs DIR`` is a directory of ``<job-id>.fail.log`` and
``<job-id>.pass.log`` that the operator already has. A job id is only used
as a single file name: it cannot contain a slash, and the opened path has
to stay inside the directory after symlinks are resolved. ``O_NOFOLLOW``
covers the window between that check and the read.

A file larger than 1 MiB contributes its tail. The failure marker in a job
log is at the end; the head is runner setup. ``truncated`` says when that
happened. The response is the diff lines, not the logs. A line that is in
both attempts is noise, and it often includes values that should not be
copied into a browser.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from ..attemptdiff import diff

_JOB_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_CAP = 1_048_576
_LINE = 500

NO_DIRECTORY = "no local log directory was configured"
NOT_RERUN = "only a rerun-confirmed flake has a passing attempt to diff"
BAD_ID = "job id cannot be used as a log file name"
MISSING_FAIL = "failing log is not in the log directory"
MISSING_PASS = "passing log is not in the log directory"
ESCAPES = "log path escapes the log directory"
UNREADABLE = "log file could not be read"
EMPTY = "nothing in the failing attempt was absent from the passing attempt"


@dataclass(frozen=True, slots=True)
class LogText:
    text: str | None
    size: int
    truncated: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class DiffView:
    available: bool
    reason: str | None
    lines: tuple[str, ...]
    line_truncated: bool
    fail_bytes: int
    pass_bytes: int
    truncated: bool


def attempt_diff(
    root: Path | None,
    *,
    job_id: str,
    oracle: str,
    max_lines: int = 40,
    window: int = 400,
    read: bool = True,
) -> DiffView:
    """Diff one job, or only say whether the pair is on disk when ``read`` is false."""
    if oracle != "rerun":
        return _none(NOT_RERUN)
    if root is None:
        return _none(NO_DIRECTORY)
    if _JOB_ID.fullmatch(job_id) is None:
        return _none(BAD_ID)
    failing = _read_log(root, f"{job_id}.fail.log", read=read)
    passing = _read_log(root, f"{job_id}.pass.log", read=read)
    reason = failing.reason or passing.reason
    if failing.text is None or passing.text is None:
        if not read and failing.reason is None and passing.reason is None:
            # Present on disk. The list does not open the bytes.
            return DiffView(
                available=True,
                reason=None,
                lines=(),
                line_truncated=False,
                fail_bytes=failing.size,
                pass_bytes=passing.size,
                truncated=False,
            )
        return DiffView(
            available=False,
            reason=reason or MISSING_FAIL,
            lines=(),
            line_truncated=False,
            fail_bytes=failing.size,
            pass_bytes=passing.size,
            truncated=failing.truncated or passing.truncated,
        )
    lines = diff(failing.text, passing.text, max_lines=max_lines, window=window)
    clipped, cut = _clip_lines(lines)
    view_reason = EMPTY if not clipped else None
    return DiffView(
        available=True,
        reason=view_reason,
        lines=tuple(clipped),
        line_truncated=cut,
        fail_bytes=failing.size,
        pass_bytes=passing.size,
        truncated=failing.truncated or passing.truncated,
    )


def _none(reason: str) -> DiffView:
    return DiffView(
        available=False,
        reason=reason,
        lines=(),
        line_truncated=False,
        fail_bytes=0,
        pass_bytes=0,
        truncated=False,
    )


def _clip_lines(lines: list[str]) -> tuple[list[str], bool]:
    cut = False
    out: list[str] = []
    for line in lines:
        if len(line) > _LINE:
            out.append(line[:_LINE])
            cut = True
        else:
            out.append(line)
    return out, cut


def _read_log(root: Path, name: str, *, read: bool) -> LogText:
    root_resolved = root.resolve()
    candidate = root / name
    try:
        if candidate.is_symlink():
            target = candidate.resolve()
            if not _inside(target, root_resolved):
                return LogText(None, 0, False, ESCAPES)
            path = target
        elif candidate.exists():
            path = candidate.resolve()
            if not _inside(path, root_resolved):
                return LogText(None, 0, False, ESCAPES)
        else:
            reason = MISSING_FAIL if name.endswith(".fail.log") else MISSING_PASS
            return LogText(None, 0, False, reason)
    except OSError:
        return LogText(None, 0, False, UNREADABLE)
    if not path.is_file():
        reason = MISSING_FAIL if name.endswith(".fail.log") else MISSING_PASS
        return LogText(None, 0, False, reason)
    if not read:
        try:
            size = path.stat().st_size
        except OSError:
            return LogText(None, 0, False, UNREADABLE)
        return LogText(None, size, size > _CAP, None)
    return _read_regular(path)


def _read_regular(path: Path) -> LogText:
    flags = os.O_RDONLY | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return LogText(None, 0, False, UNREADABLE)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return LogText(None, 0, False, UNREADABLE)
        size = info.st_size
        truncated = size > _CAP
        if truncated:
            os.lseek(fd, size - _CAP, os.SEEK_SET)
        data = os.read(fd, _CAP)
    except OSError:
        return LogText(None, 0, False, UNREADABLE)
    finally:
        os.close(fd)
    if truncated:
        newline = data.find(b"\n")
        if newline >= 0:
            data = data[newline + 1 :]
    text = data.decode("utf-8", errors="replace")
    return LogText(text, size, truncated, None)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
