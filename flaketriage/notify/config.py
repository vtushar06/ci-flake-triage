"""The notify TOML file.

The policy path is loaded here, so a broken rule file fails before any
payload is built. Webhook URLs may be named by environment variable;
the value is read only when a send actually happens.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..paths import data_dir
from ..policy import SEVERITIES, Policy, PolicyError, load_policy
from .send import DEFAULT_TIMEOUT, NotifyError
from .state import StateError, parse_duration
from .template import TemplateError, compile_template

_ACTIONS = frozenset({"quarantine", "release", "notify", "ignore"})
_TYPES = frozenset({"slack", "teams", "webhook", "github", "email"})
_MODES = frozenset({"each", "digest"})
_GROUPS = frozenset({"none", "owner", "severity", "rule", "job"})
_CARDS = frozenset({"messagecard", "adaptive"})
_TOP = frozenset({"version", "policy", "select", "dedup", "digest", "sinks"})
_SELECT = frozenset({"actions", "min_severity"})
_DEDUP = frozenset({"window", "state", "key", "fingerprint", "renotify_on_change"})
_DIGEST = frozenset({"mode", "group_by", "max_items", "batch_window", "pending"})
_COMMON = frozenset({"name", "type", "min_severity", "mode", "title", "text", "digest_text"})
_WEB = frozenset({"url", "url_env", "allow_insecure_http", "timeout"})
_BY_TYPE = {
    "slack": _COMMON | _WEB,
    "teams": _COMMON | _WEB | {"format"},
    "webhook": _COMMON | _WEB | {"body"},
    "github": _COMMON | {"output"},
    "email": _COMMON | {"from", "to", "subject", "output_dir"},
}
_DEFAULT_KEY = "{{ sink }}|{{ event.action }}|{{ event.job }}|{{ event.signature }}"
_DEFAULT_FINGERPRINT = (
    "{{ event.action }}|{{ event.rule }}|{{ event.count }}|{{ event.runs }}|{{ event.clean_runs }}"
)


@dataclass(frozen=True)
class SinkSpec:
    name: str
    type: str
    min_severity: str
    mode: str | None
    title: str | None
    text: str | None
    digest_text: str | None
    url: str | None
    url_env: str | None
    allow_insecure_http: bool
    timeout: float
    teams_format: str
    body: str | None
    output: str | None
    output_dir: str | None
    sender: str | None
    recipients: tuple[str, ...]
    subject: str | None


@dataclass(frozen=True)
class NotifyConfig:
    source: str
    policy: Policy
    actions: frozenset[str]
    min_severity: str
    dedup_window: timedelta
    dedup_path: Path
    dedup_key: str
    fingerprint: str
    renotify_on_change: bool
    mode: str
    group_by: str
    max_items: int
    batch_window: timedelta
    pending_path: Path
    sinks: tuple[SinkSpec, ...]


def load_config(path: Path) -> NotifyConfig:
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise NotifyError(f"{source}: not valid UTF-8") from exc
    except OSError as exc:
        raise NotifyError(f"{source}: {exc.strerror or exc}") from exc
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise NotifyError(f"{source}: {exc}") from exc
    if not isinstance(raw, dict):
        raise NotifyError(f"{source}: the document must be a TOML table")
    errors = _Errors(source)
    config = _parse(raw, errors, path)
    errors.raise_if_any()
    assert config is not None
    return config


class _Errors:
    def __init__(self, source: str) -> None:
        self.source = source
        self.items: list[str] = []

    def add(self, message: str) -> None:
        self.items.append(f"{self.source}: {message}")

    def raise_if_any(self) -> None:
        if self.items:
            raise NotifyError("\n".join(self.items))


def _parse(raw: Mapping[str, Any], errors: _Errors, path: Path) -> NotifyConfig | None:
    _unknown(raw, _TOP, errors, "")
    version = raw.get("version")
    if isinstance(version, bool) or version != 1:
        errors.add(f"unsupported notify version {version!r}; expected 1")
    policy_name = raw.get("policy")
    if not isinstance(policy_name, str) or not policy_name.strip():
        errors.add("policy must be the path of a policy file")
        policy_name = ""
    select = _table(raw.get("select", {}), "select", _SELECT, errors)
    dedup = _table(raw.get("dedup", {}), "dedup", _DEDUP, errors)
    digest = _table(raw.get("digest", {}), "digest", _DIGEST, errors)
    sinks = _sinks(raw.get("sinks"), errors)
    if select is None or dedup is None or digest is None or sinks is None or not policy_name:
        return None
    actions = _actions(select.get("actions", ["quarantine", "release", "notify"]), errors)
    minimum = _choice(select.get("min_severity", "info"), "select.min_severity", SEVERITIES, errors)
    window = _duration(dedup.get("window", "24h"), "dedup.window", errors)
    key = _template(dedup.get("key", _DEFAULT_KEY), "dedup.key", errors)
    fingerprint = _template(
        dedup.get("fingerprint", _DEFAULT_FINGERPRINT), "dedup.fingerprint", errors
    )
    renotify = dedup.get("renotify_on_change", False)
    if not isinstance(renotify, bool):
        errors.add("dedup.renotify_on_change is not a boolean")
        renotify = False
    mode = _choice(digest.get("mode", "each"), "digest.mode", tuple(sorted(_MODES)), errors)
    group_by = _choice(
        digest.get("group_by", "none"), "digest.group_by", tuple(sorted(_GROUPS)), errors
    )
    max_items = _int(digest.get("max_items", 20), "digest.max_items", errors, minimum=0)
    batch = _duration(digest.get("batch_window", "0s"), "digest.batch_window", errors)
    if None in (actions, minimum, window, key, fingerprint, mode, group_by, max_items, batch):
        return None
    assert actions is not None and minimum is not None and window is not None
    assert key is not None and fingerprint is not None and mode is not None
    assert group_by is not None and max_items is not None and batch is not None
    try:
        policy = load_policy(_resolve_existing(policy_name, path.parent))
    except PolicyError as exc:
        raise NotifyError(str(exc)) from exc
    except OSError as exc:
        raise NotifyError(f"policy {policy_name}: {exc.strerror or exc}") from exc
    return NotifyConfig(
        source=str(path),
        policy=policy,
        actions=actions,
        min_severity=minimum,
        dedup_window=window,
        dedup_path=_place(str(dedup.get("state", "data/notify-state.json")), path.parent),
        dedup_key=key,
        fingerprint=fingerprint,
        renotify_on_change=renotify,
        mode=mode,
        group_by=group_by,
        max_items=max_items,
        batch_window=batch,
        pending_path=_place(str(digest.get("pending", "data/notify-pending.json")), path.parent),
        sinks=sinks,
    )


def _sinks(value: object, errors: _Errors) -> tuple[SinkSpec, ...] | None:
    if not isinstance(value, list) or not value:
        errors.add("sinks must be an array of one or more [[sinks]] tables")
        return None
    rows: list[SinkSpec] = []
    names: dict[str, int] = {}
    ok = True
    for index, item in enumerate(value):
        where = f"sinks[{index}]"
        if not isinstance(item, dict):
            errors.add(f"{where} is not a table")
            ok = False
            continue
        spec = _sink(item, where, errors)
        if spec is None:
            ok = False
            continue
        previous = names.get(spec.name)
        if previous is not None:
            errors.add(f"{where}.name {spec.name!r} repeats sinks[{previous}]")
            ok = False
            continue
        names[spec.name] = index
        rows.append(spec)
    if not ok:
        return None
    return tuple(rows)


def _sink(item: Mapping[str, Any], where: str, errors: _Errors) -> SinkSpec | None:
    kind = item.get("type")
    if not isinstance(kind, str) or kind not in _TYPES:
        listed = ", ".join(sorted(_TYPES))
        errors.add(f"{where}.type must be one of: {listed}; got {kind!r}")
        return None
    _unknown(item, _BY_TYPE[kind], errors, where)
    sink_name = item.get("name")
    if not isinstance(sink_name, str) or not _sink_name(sink_name):
        errors.add(f"{where}.name must be a short identifier")
        return None
    minimum = _choice(item.get("min_severity", "info"), f"{where}.min_severity", SEVERITIES, errors)
    mode = None
    if "mode" in item:
        mode = _choice(item.get("mode"), f"{where}.mode", tuple(sorted(_MODES)), errors)
    title = _optional_template(item.get("title"), f"{where}.title", errors)
    text = _optional_template(item.get("text"), f"{where}.text", errors)
    digest = _optional_template(item.get("digest_text"), f"{where}.digest_text", errors)
    url = item.get("url") if "url" in item else None
    url_env = item.get("url_env") if "url_env" in item else None
    if url is not None and not isinstance(url, str):
        errors.add(f"{where}.url is not a string")
        url = None
    if url_env is not None and (not isinstance(url_env, str) or not url_env.isidentifier()):
        errors.add(f"{where}.url_env must be an environment variable name")
        url_env = None
    insecure = item.get("allow_insecure_http", False)
    if not isinstance(insecure, bool):
        errors.add(f"{where}.allow_insecure_http is not a boolean")
        insecure = False
    timeout = _number(item.get("timeout", DEFAULT_TIMEOUT), f"{where}.timeout", errors)
    teams_format = "messagecard"
    if kind == "teams" and "format" in item:
        chosen = _choice(item.get("format"), f"{where}.format", tuple(sorted(_CARDS)), errors)
        teams_format = chosen or "messagecard"
    body = (
        _optional_template(item.get("body"), f"{where}.body", errors) if kind == "webhook" else None
    )
    output = _optional_path(item.get("output"), f"{where}.output", errors)
    output_dir = _optional_path(item.get("output_dir"), f"{where}.output_dir", errors)
    sender = item.get("from") if kind == "email" else None
    recipients: tuple[str, ...] = ()
    subject = (
        _optional_template(item.get("subject"), f"{where}.subject", errors)
        if kind == "email"
        else None
    )
    if kind == "email":
        if not isinstance(sender, str) or "@" not in sender or "\n" in sender:
            errors.add(f"{where}.from must be an email address")
            sender = None
        recipients = _addresses(item.get("to"), f"{where}.to", errors)
    if kind in {"slack", "teams", "webhook"} and not url and not url_env:
        errors.add(f"{where} needs url or url_env")
    if kind == "github" and not output:
        errors.add(f"{where}.output is required")
    if kind == "email" and not output_dir:
        errors.add(f"{where}.output_dir is required")
    if minimum is None or timeout is None or ("mode" in item and mode is None):
        return None
    if kind == "email" and (sender is None or not recipients):
        return None
    return SinkSpec(
        name=sink_name,
        type=kind,
        min_severity=minimum,
        mode=mode,
        title=title,
        text=text,
        digest_text=digest,
        url=url,
        url_env=url_env,
        allow_insecure_http=insecure,
        timeout=float(timeout),
        teams_format=teams_format,
        body=body,
        output=output,
        output_dir=output_dir,
        sender=sender if isinstance(sender, str) else None,
        recipients=recipients,
        subject=subject,
    )


def _sink_name(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not value or len(value) > 64:
        return False
    first = value[0]
    if not (first.isascii() and (first.isalpha() or first == "_")):
        return False
    return all(char.isascii() and (char.isalnum() or char in "._-") for char in value[1:])


def _actions(value: object, errors: _Errors) -> frozenset[str] | None:
    if not isinstance(value, list) or not value:
        errors.add("select.actions must name at least one action")
        return None
    names: list[str] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, str) or item not in _ACTIONS:
            listed = ", ".join(sorted(_ACTIONS))
            errors.add(f"select.actions item {index} must be one of: {listed}")
            return None
        names.append(item)
    return frozenset(names)


def _table(
    value: object, what: str, allowed: frozenset[str], errors: _Errors
) -> dict[str, Any] | None:
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.add(f"{what} is not a table")
        return None
    _unknown(value, allowed, errors, what)
    return value


def _unknown(
    value: Mapping[str, Any], allowed: frozenset[str], errors: _Errors, where: str
) -> None:
    prefix = f"{where}." if where else ""
    for key in sorted(value):
        if key not in allowed:
            errors.add(f"unknown key '{prefix}{key}'")


def _choice(value: object, what: str, allowed: tuple[str, ...], errors: _Errors) -> str | None:
    if not isinstance(value, str) or value not in allowed:
        listed = ", ".join(allowed)
        errors.add(f"{what} must be one of: {listed}; got {value!r}")
        return None
    return value


def _int(value: object, what: str, errors: _Errors, *, minimum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        errors.add(f"{what} must be an integer >= {minimum}")
        return None
    return value


def _number(value: object, what: str, errors: _Errors) -> float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < float(value) <= 120
    ):
        errors.add(f"{what} must be a number of seconds from 0 to 120, excluding 0")
        return None
    return float(value)


def _duration(value: object, what: str, errors: _Errors) -> timedelta | None:
    if not isinstance(value, str):
        errors.add(f"{what} is not a duration")
        return None
    try:
        return parse_duration(value, what=what)
    except StateError as exc:
        errors.add(str(exc))
        return None


def _template(value: object, what: str, errors: _Errors) -> str | None:
    if not isinstance(value, str):
        errors.add(f"{what} is not a string")
        return None
    try:
        compile_template(value)
    except TemplateError as exc:
        errors.add(f"{what}: {exc}")
        return None
    return value


def _optional_template(value: object, what: str, errors: _Errors) -> str | None:
    if value is None:
        return None
    return _template(value, what, errors)


def _optional_path(value: object, what: str, errors: _Errors) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\n" in value:
        errors.add(f"{what} is not a path")
        return None
    return value.strip()


def _addresses(value: object, what: str, errors: _Errors) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        errors.add(f"{what} must be an array of templates or addresses")
        return ()
    rows: list[str] = []
    for index, item in enumerate(value, start=1):
        parsed = _template(item, f"{what} item {index}", errors)
        if parsed:
            rows.append(parsed)
    return tuple(rows)


def _resolve_existing(setting: str, config_dir: Path) -> Path:
    candidate = Path(setting).expanduser()
    if candidate.is_absolute():
        if not candidate.is_file():
            raise NotifyError(f"policy file {candidate} does not exist")
        return candidate
    for base in (config_dir, data_dir()):
        found = base / candidate
        if found.is_file():
            return found
    raise NotifyError(
        f"policy file {setting!r} was not found next to the notify config or in {data_dir()}"
    )


def _place(setting: str, config_dir: Path) -> Path:
    candidate = Path(setting).expanduser()
    if candidate.is_absolute():
        return candidate
    # State lives in the workspace, not beside a config that was passed
    # from another directory, so --data-dir keeps the queue with the corpus.
    del config_dir
    return data_dir() / candidate
