"""Project profiles: the rules that used to be hard-coded for podman.

A profile is a TOML file. It holds the framework markers, the
infrastructure lines, the normalisation masks, the classify rules, the
issue label and the match stopwords. ``flaketriage.toml`` in the workspace
names the one to use. With no such file the podman profile is used, and
that profile is the behaviour this tool shipped with.

Journal artifact names and the ``Total `` job prefix are not in here.
They stay in the code until a follow-up.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from . import paths

# Fixed taxonomy. A profile picks among these; it does not invent buckets.
# no-log and the two unknown reasons are decided in classify(), because they
# describe missing evidence rather than a matched rule.
KNOWN_BUCKETS = ("test", "designed", "infra", "no-log", "unknown")

DEFAULT_PROFILE = "podman"
CONFIG_NAME = "flaketriage.toml"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

_REQUIRED = ("issue_label", "stopwords", "markers", "infra_lines", "masks", "rules")
_OPTIONAL = ("query_strips",)
_ALLOWED = frozenset(_REQUIRED + _OPTIONAL)
_MASK_KEYS = frozenset({"pattern", "replace"})
_RULE_KEYS = frozenset({"bucket", "pattern", "why"})

# (selector bytes, resolved path, profile bytes) -> compiled profile.
# Keyed on contents, so a test that rewrites the file is visible at once
# and a tight classify loop does not recompile.
_cache: tuple[tuple[bytes, str, bytes], Profile] | None = None


class ProfileError(SystemExit):
    """A profile or flaketriage.toml cannot be used.

    Subclass of SystemExit so the process prints this message and exits 1
    instead of a traceback. It is not an Exception, which keeps it out of
    the API-error handler.
    """


@dataclass(frozen=True)
class Mask:
    pattern: re.Pattern[str]
    replace: str


@dataclass(frozen=True)
class Rule:
    bucket: str
    pattern: re.Pattern[str]
    why: str


@dataclass(frozen=True)
class Profile:
    name: str
    path: Path
    issue_label: str
    stopwords: frozenset[str]
    markers: tuple[re.Pattern[str], ...]
    infra_lines: tuple[re.Pattern[str], ...]
    masks: tuple[Mask, ...]
    rules: tuple[Rule, ...]
    # Applied to a lowercased pasted name and a lowercased signature
    # before check() collapses them to tokens. Podman needs these so
    # "not ok 212 |220| ..." and the stored "not ok |N| ..." compare equal.
    query_strips: tuple[re.Pattern[str], ...]


def clear_cache() -> None:
    global _cache
    _cache = None


def load(path: Path) -> Profile:
    """Compile one profile file. Does not change which profile is active."""
    path = Path(path)
    data = _parse_toml(path)
    _check_keys(path, data, _ALLOWED, "")
    for key in _REQUIRED:
        if key not in data:
            _fail(path, f"missing key {key!r}")

    label = _string(path, "issue_label", data["issue_label"])
    if not label.strip():
        _fail(path, "key 'issue_label' is empty")

    return Profile(
        name=path.stem,
        path=path,
        issue_label=label,
        stopwords=frozenset(w.lower() for w in _string_list(path, "stopwords", data["stopwords"])),
        markers=_patterns(path, "markers", data["markers"]),
        infra_lines=_patterns(path, "infra_lines", data["infra_lines"]),
        masks=tuple(
            _mask(path, i, item) for i, item in enumerate(_tables(path, "masks", data["masks"]))
        ),
        rules=tuple(
            _rule(path, i, item) for i, item in enumerate(_tables(path, "rules", data["rules"]))
        ),
        query_strips=_patterns(path, "query_strips", data.get("query_strips", [])),
    )


def active() -> Profile:
    """The profile named by the workspace file, or podman when it is absent."""
    global _cache
    selector = _selector_path()
    exists = selector.is_file()
    selector_bytes = _read(selector) if exists else b""
    name = _selected_name(selector, selector_bytes, exists)
    path = _resolve(name, selector)
    raw = _read(path)
    key = (selector_bytes, str(path), raw)
    if _cache is not None and _cache[0] == key:
        return _cache[1]
    prof = load(path)
    _cache = (key, prof)
    return prof


def _selector_path() -> Path:
    return Path(paths.data_dir()) / CONFIG_NAME


def _selected_name(path: Path, raw: bytes, exists: bool) -> str:
    # Absent file means podman. A file that is present but empty, or that
    # only has comments, is a mistake and should say so.
    if not exists:
        return DEFAULT_PROFILE
    data = _loads(path, raw)
    _check_keys(path, data, frozenset({"profile"}), "")
    if "profile" not in data:
        _fail(path, "missing key 'profile'")
    name = _string(path, "profile", data["profile"])
    if not name.strip():
        _fail(path, "key 'profile' is empty")
    if not _NAME.fullmatch(name):
        _fail(path, f"key 'profile' is {name!r}; use a name like 'podman' or 'generic'")
    return name


def _resolve(name: str, selector: Path) -> Path:
    """Workspace copy wins, then the copy shipped in the package.

    The workspace file is ``<data-dir>/profiles/<name>.toml``. The package
    copy is ``resources/profiles/<name>.toml``. A wheel only ships files
    directly under ``resources/`` (see the package-data glob), so the same
    bytes are also linked at ``resources/<name>.toml`` and that link is
    the copy an installed wheel actually contains.
    """
    root = Path(__file__).resolve().parent / "resources"
    override = Path(paths.data_dir()) / "profiles" / f"{name}.toml"
    packaged = root / "profiles" / f"{name}.toml"
    linked = root / f"{name}.toml"
    if override.is_file():
        return override
    if packaged.is_file():
        return packaged
    if linked.is_file():
        return linked
    looked = f"{override} and {packaged}"
    if selector.is_file():
        _fail(selector, f"profile {name!r} not found; looked for {looked}")
    _fail(packaged, f"profile {name!r} not found; looked for {looked}")


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        _fail(path, f"could not be read: {exc.strerror or exc}")


def _parse_toml(path: Path) -> dict[str, Any]:
    return _loads(path, _read(path))


def _loads(path: Path, raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        _fail(path, f"is not utf-8: {exc}")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        _fail(path, f"invalid TOML: {exc}")
    if not isinstance(data, dict):
        _fail(path, "the document must be a table")
    return data


def _check_keys(path: Path, data: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    for key in data:
        if key not in allowed:
            shown = f"{where}.{key}" if where else str(key)
            _fail(path, f"unknown key {shown!r}")


def _tables(path: Path, key: str, value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        _fail(path, f"key {key!r} must be an array")
    out: list[Mapping[str, Any]] = []
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            _fail(path, f"key '{key}[{i}]' must be a table")
        out.append(item)
    return out


def _string_list(path: Path, key: str, value: object) -> list[str]:
    if not isinstance(value, list):
        _fail(path, f"key {key!r} must be an array")
    out: list[str] = []
    for i, item in enumerate(value):
        out.append(_string(path, f"{key}[{i}]", item))
    return out


def _patterns(path: Path, key: str, value: object) -> tuple[re.Pattern[str], ...]:
    return tuple(
        _compile(path, f"{key}[{i}]", item) for i, item in enumerate(_string_list(path, key, value))
    )


def _string(path: Path, key: str, value: object) -> str:
    if not isinstance(value, str):
        _fail(path, f"key {key!r} must be a string")
    return value


def _compile(path: Path, key: str, pattern: str) -> re.Pattern[str]:
    if pattern == "":
        _fail(path, f"key {key!r} is empty")
    try:
        return re.compile(pattern)
    except re.error as exc:
        _fail(path, f"key {key!r} is not a valid regex: {exc}")


def _mask(path: Path, index: int, item: Mapping[str, Any]) -> Mask:
    where = f"masks[{index}]"
    _check_keys(path, item, _MASK_KEYS, where)
    for key in ("pattern", "replace"):
        if key not in item:
            _fail(path, f"missing key '{where}.{key}'")
    return Mask(
        _compile(path, f"{where}.pattern", _string(path, f"{where}.pattern", item["pattern"])),
        _string(path, f"{where}.replace", item["replace"]),
    )


def _rule(path: Path, index: int, item: Mapping[str, Any]) -> Rule:
    where = f"rules[{index}]"
    _check_keys(path, item, _RULE_KEYS, where)
    for key in ("bucket", "pattern", "why"):
        if key not in item:
            _fail(path, f"missing key '{where}.{key}'")
    bucket = _string(path, f"{where}.bucket", item["bucket"])
    if bucket not in KNOWN_BUCKETS:
        known = ", ".join(KNOWN_BUCKETS)
        _fail(path, f"key '{where}.bucket' is {bucket!r}; known buckets are {known}")
    why = _string(path, f"{where}.why", item["why"])
    if not why.strip():
        _fail(path, f"key '{where}.why' is empty")
    return Rule(
        bucket,
        _compile(path, f"{where}.pattern", _string(path, f"{where}.pattern", item["pattern"])),
        why,
    )


def _fail(path: Path, message: str) -> NoReturn:
    # One line, exit 1, no traceback. Same shape as the other user-facing
    # failures in this package (a missing workflow, an empty corpus).
    raise ProfileError(f"{path}: {message}")
