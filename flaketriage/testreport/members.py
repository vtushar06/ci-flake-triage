"""Which zip members are test reports.

Member selection for a named file goes through
``artifacts.pick_zip_member``. That helper ignores directory entries and
matches on the basename, which is what an Actions artifact actually
uses: the report is often nested, and the first entry is often not the
report.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from pathlib import Path

from ..artifacts import pick_zip_member

_STRONG = re.compile(
    r"(junit|surefire|test-results|test_results|pytest|ctest|go-?test|jest|test-report|test_report)",
    re.IGNORECASE,
)
_SUFFIX = re.compile(r"\.(xml|json|jsonl)\Z", re.IGNORECASE)


def is_zip_path(path: Path) -> bool:
    """True for ``.zip`` and for files whose magic says zip.

    Explicit report suffixes are never treated as archives. A ``.xml``
    file is parsed as XML even if its first bytes look unusual.
    """
    if path.suffix.lower() == ".zip":
        return True
    if path.suffix.lower() in {".xml", ".json", ".jsonl"}:
        return False
    return zipfile.is_zipfile(path)


def open_zip(path: Path) -> zipfile.ZipFile:
    """Open a zip on disk. Callers close it."""
    return zipfile.ZipFile(path)


def open_zip_bytes(blob: bytes) -> zipfile.ZipFile:
    """Open a zip that is already in memory (an Actions artifact download)."""
    import io

    return zipfile.ZipFile(io.BytesIO(blob))


def files_in(names: Sequence[str]) -> list[str]:
    """Archive entries that are files. Directory entries are not reports."""
    return [name for name in names if name and not name.endswith("/")]


def member_is_strong(name: str) -> bool:
    """True when the file name itself says it is a test report.

    A strong name that does not sniff is an error. A weak name that does
    not sniff is skipped: zip archives carry plenty of unrelated JSON.
    """
    base = name.rsplit("/", 1)[-1]
    if not base or base.startswith("."):
        return False
    if base.startswith("TEST-") and base.lower().endswith(".xml"):
        return True
    return _STRONG.search(base) is not None


def member_is_candidate(name: str) -> bool:
    """A file worth sniffing. Strong names, plus plain XML and JSON."""
    if member_is_strong(name):
        return True
    base = name.rsplit("/", 1)[-1]
    if not base or base.startswith("."):
        return False
    return _SUFFIX.search(base) is not None


def candidate_members(
    names: Sequence[str],
    *,
    wanted: Sequence[str] = (),
    artifact_name: str = "",
) -> list[str]:
    """Report members in archive order.

    ``wanted`` is a list of basenames. Each one is resolved with
    ``pick_zip_member``, so ``dir/junit.xml`` matches a request for
    ``junit.xml`` and ``dir/`` does not. Without ``wanted``, every
    candidate file is returned, and a member whose basename is the
    artifact name is included even when the suffix would not have
    selected it.
    """
    files = files_in(names)
    if wanted:
        chosen: list[str] = []
        for name in wanted:
            found = pick_zip_member(files, [name])
            if found is not None and found not in chosen:
                chosen.append(found)
        return chosen
    chosen = [name for name in files if member_is_candidate(name)]
    if artifact_name:
        preferred = pick_zip_member(files, [artifact_name])
        if preferred is not None and preferred not in chosen and member_is_strong(artifact_name):
            chosen.insert(0, preferred)
    return chosen


def safe_member_name(name: str) -> str:
    """A member name safe to store. Never used as a filesystem path."""
    text = name.replace("\\", "/").replace("\x00", "")
    parts: list[str] = []
    for part in text.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    cleaned = "/".join(parts)
    if len(cleaned) > 200:
        cleaned = cleaned[-200:]
    return cleaned or "member"
