"""Read a CODEOWNERS file and resolve one relative path.

GitHub's rule is last match wins, including a later pattern that only
exists to take a path away from an earlier owner. Section headers are
recorded so an explanation can name them. They do not change precedence.

The parser accepts ``@user``, ``@org/team``, and an email address. A
pattern may escape a space or a comment character with a backslash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .globmatch import GlobError, compile_path, normalize_repo_path

_USER = re.compile(r"@[A-Za-z0-9][A-Za-z0-9-]*\Z")
_TEAM = re.compile(r"@[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9-]*\Z")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}\Z")
_SECTION = re.compile(r"\^?\[([^\]\r\n]*)\](?:\[(\d+)\])?\Z")


class CodeownersError(ValueError):
    """The file cannot be used. The message includes the line number."""


@dataclass(frozen=True)
class OwnerRule:
    pattern: str
    owners: tuple[str, ...]
    negated: bool
    section: str | None
    line: int
    regex: re.Pattern[str]


@dataclass(frozen=True)
class OwnerMatch:
    """The winning rule for one path, or the reason nothing matched."""

    path: str
    owners: tuple[str, ...]
    line: int | None
    pattern: str | None
    section: str | None
    negated: bool
    summary: str


@dataclass(frozen=True)
class Codeowners:
    rules: tuple[OwnerRule, ...]
    source: str

    def lookup(self, path: str) -> OwnerMatch:
        """Last matching pattern. A negated winner clears the owners."""
        relative = normalize_repo_path(path)
        winner: OwnerRule | None = None
        for rule in self.rules:
            if rule.regex.fullmatch(relative):
                winner = rule
        if winner is None:
            return OwnerMatch(
                path=relative,
                owners=(),
                line=None,
                pattern=None,
                section=None,
                negated=False,
                summary=f"matched no pattern in {self.source}",
            )
        owners = () if winner.negated else winner.owners
        where = f"line {winner.line} of {self.source}"
        section = f", section {winner.section}" if winner.section else ""
        if winner.negated:
            summary = f"negated by {winner.pattern!r} at {where}{section}"
        else:
            listed = ", ".join(owners)
            summary = f"{listed} via {winner.pattern!r} at {where}{section}"
        return OwnerMatch(
            path=relative,
            owners=owners,
            line=winner.line,
            pattern=winner.pattern,
            section=winner.section,
            negated=winner.negated,
            summary=summary,
        )


def load_codeowners(path: Path) -> Codeowners:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CodeownersError(f"{path}: not valid UTF-8") from exc
    except OSError as exc:
        raise CodeownersError(f"{path}: {exc.strerror}") from exc
    return parse_codeowners(text, source=str(path))


def parse_codeowners(text: str, *, source: str = "CODEOWNERS") -> Codeowners:
    """Parse ``text``. Every structural problem is reported with its line."""
    rules: list[OwnerRule] = []
    section: str | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = _strip_comment(raw).strip()
        if not stripped:
            continue
        header = _SECTION.fullmatch(stripped)
        if header:
            name = header.group(1).strip()
            if not name:
                raise CodeownersError(f"{source}:{number}: section name is empty")
            section = name
            continue
        if stripped.startswith(("[", "^[")):
            raise CodeownersError(
                f"{source}:{number}: a section header must look like [Name], ^[Name], or [Name][N]"
            )
        pattern, owners = _split_rule(stripped, source, number)
        negated = pattern.startswith("!")
        body = pattern[1:] if negated else pattern
        if negated and owners:
            raise CodeownersError(f"{source}:{number}: a negated pattern does not take owners")
        if not negated and not owners:
            raise CodeownersError(f"{source}:{number}: pattern {pattern!r} has no owners")
        if not body or body == "/":
            raise CodeownersError(f"{source}:{number}: pattern is empty")
        try:
            regex = compile_path(body)
        except GlobError as exc:
            raise CodeownersError(f"{source}:{number}: {exc}") from exc
        rules.append(
            OwnerRule(
                pattern=body,
                owners=owners,
                negated=negated,
                section=section,
                line=number,
                regex=regex,
            )
        )
    return Codeowners(rules=tuple(rules), source=source)


def owner_token_ok(token: str) -> bool:
    """True for ``@user``, ``@org/team``, or an email address."""
    return (
        _USER.fullmatch(token) is not None
        or _TEAM.fullmatch(token) is not None
        or (_EMAIL.fullmatch(token) is not None)
    )


def resolve_codeowners_file(
    setting: str,
    *,
    policy_dir: Path,
    workspace: Path,
) -> Path | None:
    """Find ``setting`` next to the policy file, then in the workspace.

    An absolute path is used as given. A relative path is not looked up in
    the process's current directory: tests and ``--data-dir`` would
    otherwise read a checkout's CODEOWNERS by accident.
    """
    candidate = Path(setting).expanduser()
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    for base in (policy_dir, workspace):
        found = base / candidate
        if found.is_file():
            return found
    return None


def _strip_comment(line: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and index + 1 < len(line):
            out.append(line[index : index + 2])
            index += 2
            continue
        if char == "#":
            break
        out.append(char)
        index += 1
    return "".join(out)


def _split_rule(line: str, source: str, number: int) -> tuple[str, tuple[str, ...]]:
    tokens = _tokenize(line, source, number)
    if not tokens:
        raise CodeownersError(f"{source}:{number}: expected a pattern and owners")
    pattern, *owners = tokens
    checked: list[str] = []
    for owner in owners:
        if not owner_token_ok(owner):
            raise CodeownersError(
                f"{source}:{number}: owner {owner!r} is not @user, @org/team, or an email"
            )
        checked.append(owner)
    return pattern, tuple(checked)


def _tokenize(line: str, source: str, number: int) -> list[str]:
    tokens: list[str] = []
    buf: list[str] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\":
            if index + 1 >= len(line):
                raise CodeownersError(f"{source}:{number}: trailing escape")
            nxt = line[index + 1]
            # Space and '#' have to become part of the token. Other
            # escapes stay escaped so a literal '*' is not a wildcard.
            if nxt in " \t#":
                buf.append(nxt)
            else:
                buf.append("\\")
                buf.append(nxt)
            index += 2
            continue
        if char in " \t":
            if buf:
                tokens.append("".join(buf))
                buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    if buf:
        tokens.append("".join(buf))
    return tokens
