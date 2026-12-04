"""Checks for the repository files GitHub and pre-commit read.

PyYAML is not a dev dependency, and pyproject.toml is not edited by this
change, so the loader below is the YAML these files actually use: block
maps and lists, quotes, ``|`` and ``|-``, and one-line flow lists.
"""

import re
import tomllib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]

LABELS = {
    "accessibility",
    "bug",
    "documentation",
    "duplicate",
    "enhancement",
    "good first issue",
    "help wanted",
    "invalid",
    "question",
    "wontfix",
}
RUFF_REPO = "https://github.com/astral-sh/ruff-pre-commit"
MYPY_REPO = "https://github.com/pre-commit/mirrors-mypy"
BUCKETS = {"test", "designed", "infra", "no-log", "unknown"}
ADVISORY = "https://github.com/vtushar06/ci-flake-triage/security/advisories/new"


class YamlError(Exception):
    pass


class _Loader:
    def __init__(self, text: str) -> None:
        self.lines = text.splitlines()
        self.i = 0

    def parse(self) -> Any:
        self._skip_empty()
        if self.i >= len(self.lines):
            return None
        return self._parse_block(self._indent(self.lines[self.i]))

    def _parse_block(self, indent: int) -> Any:
        self._skip_empty()
        if self.i >= len(self.lines):
            return None
        body = self._body(self.lines[self.i], indent)
        if body.startswith("-"):
            return self._parse_list(indent)
        return self._parse_map(indent)

    def _parse_list(self, indent: int) -> list[Any]:
        items: list[Any] = []
        while True:
            self._skip_empty()
            if self.i >= len(self.lines) or self._indent(self.lines[self.i]) != indent:
                break
            body = self._body(self.lines[self.i], indent)
            if not body.startswith("-"):
                break
            after = body[1:]
            spaces = len(after) - len(after.lstrip(" "))
            rest = after.lstrip(" ")
            if rest == "":
                self.i += 1
                self._skip_empty()
                if self.i < len(self.lines) and self._indent(self.lines[self.i]) > indent:
                    items.append(self._parse_block(self._indent(self.lines[self.i])))
                else:
                    items.append(None)
                continue
            if _is_key(rest):
                items.append(self._parse_inline_map(indent + 1 + spaces, rest))
            else:
                self.i += 1
                items.append(self._scalar(rest))
        return items

    def _parse_map(self, indent: int) -> dict[str, Any]:
        data: dict[str, Any] = {}
        self._fill_map(indent, data)
        return data

    def _parse_inline_map(self, key_indent: int, first: str) -> dict[str, Any]:
        key, val = self._split_key(first)
        self.i += 1
        data = {key: self._value_after_key(key_indent, val)}
        self._fill_map(key_indent, data)
        return data

    def _fill_map(self, indent: int, data: dict[str, Any]) -> None:
        while True:
            self._skip_empty()
            if self.i >= len(self.lines) or self._indent(self.lines[self.i]) != indent:
                return
            body = self._body(self.lines[self.i], indent)
            if body.startswith("-"):
                return
            key, val = self._split_key(body)
            self.i += 1
            data[key] = self._value_after_key(indent, val)

    def _value_after_key(self, key_indent: int, val: str) -> Any:
        val = val.strip()
        if val in {"|", "|-", "|+", ">", ">-", ">+"}:
            return self._block(key_indent, val)
        if val != "":
            return self._scalar(val)
        self._skip_empty()
        if self.i < len(self.lines) and self._indent(self.lines[self.i]) > key_indent:
            return self._parse_block(self._indent(self.lines[self.i]))
        return None

    def _block(self, parent_indent: int, indicator: str) -> str:
        if indicator.endswith("-"):
            chomp = "strip"
        elif indicator.endswith("+"):
            chomp = "keep"
        else:
            chomp = "clip"
        collected: list[str] = []
        content_indent: int | None = None
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if raw.strip() == "":
                collected.append("")
                self.i += 1
                continue
            ind = self._indent(raw)
            if content_indent is None:
                if ind <= parent_indent:
                    break
                content_indent = ind
            if ind < content_indent:
                break
            collected.append(raw[content_indent:])
            self.i += 1
        text = "\n".join(collected)
        if chomp == "strip":
            return text.rstrip("\n")
        if chomp == "keep":
            if text == "" or text.endswith("\n"):
                return text
            return text + "\n"
        if text.strip("\n") == "":
            return ""
        return text.rstrip("\n") + "\n"

    def _split_key(self, body: str) -> tuple[str, str]:
        sep = body.find(": ")
        if sep != -1:
            return body[:sep], body[sep + 2 :]
        if body.endswith(":"):
            return body[:-1], ""
        raise YamlError(f"line {self.i + 1}: expected a key, got {body!r}")

    def _scalar(self, val: str) -> Any:
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            return _unquote(val)
        if val.startswith("[") and val.endswith("]"):
            return self._flow_list(val)
        if val in {"true", "True", "TRUE"}:
            return True
        if val in {"false", "False", "FALSE"}:
            return False
        if val in {"null", "Null", "NULL", "~"}:
            return None
        if re.fullmatch(r"-?(0|[1-9][0-9]*)", val):
            return int(val)
        return val

    def _flow_list(self, val: str) -> list[Any]:
        inner = val[1:-1].strip()
        if inner == "":
            return []
        return [self._scalar(part) for part in _split_csv(inner)]

    def _body(self, line: str, indent: int) -> str:
        raw = _strip_comment(line).rstrip()
        if self._indent(raw) < indent:
            raise YamlError(f"line {self.i + 1}: short indent")
        return raw[indent:]

    def _skip_empty(self) -> None:
        while self.i < len(self.lines) and _strip_comment(self.lines[self.i]).strip() == "":
            self.i += 1

    def _indent(self, line: str) -> int:
        count = 0
        for char in line:
            if char == " ":
                count += 1
                continue
            if char == "\t":
                raise YamlError(f"line {self.i + 1}: tab indent")
            break
        return count


def _is_key(text: str) -> bool:
    return text.endswith(":") or ": " in text


def _strip_comment(line: str) -> str:
    single = False
    double = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "'" and not double:
            single = not single
        elif char == '"' and not single:
            double = not double
        elif char == "#" and not single and not double:
            return line[:index]
        elif char == "\\" and double:
            index += 1
        index += 1
    return line


def _unquote(val: str) -> str:
    quote = val[0]
    body = val[1:-1]
    if quote == "'":
        return body.replace("''", "'")
    out: list[str] = []
    index = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
    while index < len(body):
        if body[index] == "\\" and index + 1 < len(body):
            out.append(escapes.get(body[index + 1], body[index + 1]))
            index += 2
            continue
        out.append(body[index])
        index += 1
    return "".join(out)


def _split_csv(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    single = False
    double = False
    for char in text:
        if char == "'" and not double:
            single = not single
        elif char == '"' and not single:
            double = not double
        if char == "," and not single and not double:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    parts.append("".join(buf))
    return parts


def load_yaml(text: str) -> Any:
    return _Loader(text).parse()


def _read(relative: str) -> str:
    return (REPO / relative).read_text(encoding="utf-8")


def _project() -> dict[str, Any]:
    return tomllib.loads(_read("pyproject.toml"))


def _pins() -> dict[str, str]:
    pins: dict[str, str] = {}
    for dep in _project()["project"]["optional-dependencies"]["dev"]:
        name, sep, ver = dep.partition("==")
        if sep:
            pins[name.strip()] = ver.strip()
    return pins


def _uses(text: str, action: str) -> list[str]:
    return re.findall(rf"uses:\s*{re.escape(action)}@([^\s#]+)", text)


def _editorconfig() -> tuple[bool, list[tuple[str, dict[str, str]]]]:
    root = False
    sections: list[tuple[str, dict[str, str]]] = []
    name: str | None = None
    props: dict[str, str] = {}
    for raw in _read(".editorconfig").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            if name is not None:
                sections.append((name, props))
            name = line[1:-1]
            props = {}
            continue
        key, sep, val = line.partition("=")
        if not sep:
            raise AssertionError(f"bad editorconfig line: {raw}")
        if key.strip() == "root":
            root = val.strip() == "true"
            continue
        if name is None:
            raise AssertionError(f"property before a section: {raw}")
        props[key.strip()] = val.strip()
    if name is not None:
        sections.append((name, props))
    return root, sections


def _glob(pattern: str, filename: str) -> bool:
    if pattern == "*":
        return True
    if pattern.startswith("*.{") and pattern.endswith("}"):
        return any(filename.endswith("." + ext) for ext in pattern[3:-1].split(","))
    if pattern.startswith("*."):
        return filename.endswith(pattern[1:])
    return False


def _style(filename: str) -> dict[str, str]:
    _root, sections = _editorconfig()
    effective: dict[str, str] = {}
    for pattern, props in sections:
        if _glob(pattern, filename):
            effective.update(props)
    return effective


def _form_items(form: dict[str, Any]) -> list[dict[str, Any]]:
    items = form["body"]
    assert isinstance(items, list)
    return items


def test_yaml_subset_loader() -> None:
    doc = load_yaml(
        """
# comment
on:
  push:
    branches:
      - main
  pull_request:
schedule:
  time: "06:17"
  patterns:
    - "*"
  args: []
  flag: false
note: |
  keep # this
  and a blank

  tail
clipped: |-
  one
  two
"""
    )
    assert doc["on"]["push"]["branches"] == ["main"]
    assert doc["on"]["pull_request"] is None
    assert doc["schedule"]["time"] == "06:17"
    assert doc["schedule"]["patterns"] == ["*"]
    assert doc["schedule"]["args"] == []
    assert doc["schedule"]["flag"] is False
    assert doc["note"] == "keep # this\nand a blank\n\ntail\n"
    assert doc["clipped"] == "one\ntwo"


def test_dependabot_updates_actions_and_the_dev_extra() -> None:
    doc = load_yaml(_read(".github/dependabot.yml"))
    assert doc["version"] == 2
    updates = doc["updates"]
    assert {item["package-ecosystem"] for item in updates} == {"github-actions", "pip"}
    for item in updates:
        assert item["directory"] == "/"
        assert item["schedule"]["interval"] == "weekly"
        assert item["schedule"]["day"] == "monday"
        assert item["schedule"]["timezone"] == "UTC"
        assert item["schedule"]["time"].split(":")[1] != "00"
        assert item["commit-message"]["prefix"] == "deps"
        assert isinstance(item["open-pull-requests-limit"], int)
        assert item["open-pull-requests-limit"] >= 1
        assert "labels" not in item
        patterns: list[str] = []
        for group in item["groups"].values():
            patterns.extend(group["patterns"])
        assert "*" in patterns
    pip = next(item for item in updates if item["package-ecosystem"] == "pip")
    assert pip["commit-message"]["prefix-development"] == "deps"
    dev = _project()["project"]["dependencies"]
    assert dev == []


def test_codeql_analyses_python_only() -> None:
    text = _read(".github/workflows/codeql.yml")
    doc = load_yaml(text)
    trigger = doc["on"]
    assert trigger["push"]["branches"] == ["main"]
    assert "pull_request" in trigger
    minute = trigger["schedule"][0]["cron"].split()[0]
    assert minute not in {"0", "00"}
    job = doc["jobs"]["analyze"]
    assert job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "security-events": "write",
    }
    rows = job["strategy"]["matrix"]["include"]
    assert [(row["language"], row["build-mode"]) for row in rows] == [("python", "none")]
    assert "codeql-action/autobuild" not in text
    assert "github/codeql-action/init@v4" in text
    assert "github/codeql-action/analyze@v4" in text
    analyze = next(
        step for step in job["steps"] if step["uses"].startswith("github/codeql-action/analyze@")
    )
    upload = analyze["with"]["upload"]
    assert "public" in upload and "never" in upload and "always" in upload
    assert re.search(r"\b(javascript|java-kotlin|ruby|csharp|cpp)\b", text) is None
    checkout = _uses(text, "actions/checkout")
    ci_checkout = _uses(_read(".github/workflows/ci.yml"), "actions/checkout")
    assert checkout
    assert set(checkout) == set(ci_checkout)


def test_issue_forms_match_this_tool() -> None:
    bug = load_yaml(_read(".github/ISSUE_TEMPLATE/bug_report.yml"))
    flake = load_yaml(_read(".github/ISSUE_TEMPLATE/flake_signature.yml"))
    _assert_form(bug, labels={"bug"})
    _assert_form(flake, labels=set())
    assert bug["name"] != flake["name"]

    blob = _read(".github/ISSUE_TEMPLATE/bug_report.yml").lower()
    for generic in ("browser", "android", "screenshot", "operating system"):
        assert generic not in blob
    command = next(item for item in _form_items(bug) if item.get("id") == "command")
    assert command["type"] == "input"
    assert "flaketriage" in command["attributes"]["placeholder"]

    by_id = {item["id"]: item for item in _form_items(flake) if "id" in item}
    assert BUCKETS <= set(by_id["bucket"]["attributes"]["options"])
    assert BUCKETS <= set(by_id["expected_bucket"]["attributes"]["options"])
    assert "not classified" in by_id["bucket"]["attributes"]["options"]
    assert "should not be a flake" in by_id["expected_bucket"]["attributes"]["options"]
    scan = re.search(
        r"flaketriage scan (\S+) (\S+)",
        _read(".github/workflows/triage.yml"),
    )
    assert scan is not None
    flake_text = _read(".github/ISSUE_TEMPLATE/flake_signature.yml")
    assert scan.group(1) in flake_text
    assert scan.group(2) in flake_text
    for text in (blob, flake_text.lower()):
        assert "token" in text
        assert "job log" in text


def _assert_form(form: dict[str, Any], *, labels: set[str]) -> None:
    assert isinstance(form["name"], str) and form["name"].strip()
    assert isinstance(form["description"], str) and form["description"].strip()
    assert len(form["description"]) <= 200
    assert set(form.get("labels", [])) == labels
    assert form.get("assignees") == ["vtushar06"]
    ids: list[str] = []
    for item in _form_items(form):
        kind = item["type"]
        assert kind in {"markdown", "input", "textarea", "dropdown", "checkboxes"}
        attrs = item["attributes"]
        if kind == "markdown":
            assert "id" not in item
            assert "validations" not in item
            assert str(attrs["value"]).strip()
            continue
        assert re.fullmatch(r"[A-Za-z0-9_-]+", item["id"])
        ids.append(item["id"])
        assert str(attrs["label"]).strip()
        if kind == "dropdown":
            options = attrs["options"]
            assert options and len(options) == len(set(options))
        if kind == "checkboxes":
            assert any(opt.get("required") is True for opt in attrs["options"])
        else:
            assert isinstance(item["validations"]["required"], bool)
    assert len(ids) == len(set(ids))
    assert set(form.get("labels", [])) <= LABELS


def test_issue_config_links_security_and_leaves_room_for_other_reports() -> None:
    doc = load_yaml(_read(".github/ISSUE_TEMPLATE/config.yml"))
    assert doc["blank_issues_enabled"] is True
    link = doc["contact_links"][0]
    assert link["url"] == ADVISORY
    assert "SECURITY.md" in link["about"]
    assert len(doc["contact_links"]) == 1


def test_pull_request_template_lists_the_contributing_checks() -> None:
    contributing = _read("CONTRIBUTING.md")
    fenced = re.search(r"Four checks.*?\n```\n(.*?)```", contributing, re.DOTALL)
    assert fenced is not None
    template = _read(".github/pull_request_template.md")
    commands = [line.strip() for line in fenced.group(1).splitlines() if line.strip()]
    assert commands
    for command in commands:
        assert command in template
    assert "changelog.d/" in template
    assert "CHANGELOG.md" in template
    assert "gh" in template
    for other in ("npm test", "cargo test", "go test"):
        assert other not in template


def test_editorconfig_follows_the_formatter_and_the_corpus_writer() -> None:
    root, _sections = _editorconfig()
    assert root is True
    py = _style("module.py")
    assert py["charset"] == "utf-8"
    assert py["end_of_line"] == "lf"
    assert py["insert_final_newline"] == "true"
    assert py["trim_trailing_whitespace"] == "true"
    assert py["indent_style"] == "space"
    assert py["indent_size"] == "4"
    line_length = _project()["tool"]["ruff"]["line-length"]
    assert py["max_line_length"] == str(line_length)
    assert _style("workflow.yml")["indent_size"] == "2"
    assert _style("note.md")["max_line_length"] == "off"
    assert _style("note.md")["indent_size"] == "2"
    written = re.search(
        r"json\.dumps\(migrate\(state\), indent=(\d+)",
        _read("flaketriage/store.py"),
    )
    assert written is not None
    assert _style("corpus.json")["indent_size"] == written.group(1)


def test_pre_commit_hooks_match_the_pyproject_pins() -> None:
    pins = _pins()
    doc = load_yaml(_read(".pre-commit-config.yaml"))
    repos = {item["repo"]: item for item in doc["repos"]}
    assert set(repos) == {RUFF_REPO, MYPY_REPO}
    assert repos[RUFF_REPO]["rev"] == "v" + pins["ruff"]
    assert repos[MYPY_REPO]["rev"] == "v" + pins["mypy"]
    assert [hook["id"] for hook in repos[RUFF_REPO]["hooks"]] == ["ruff", "ruff-format"]
    for hook in repos[RUFF_REPO]["hooks"]:
        assert "args" not in hook
    mypy = repos[MYPY_REPO]["hooks"]
    assert [hook["id"] for hook in mypy] == ["mypy"]
    assert mypy[0]["args"] == []
    assert mypy[0]["pass_filenames"] is False


def test_codeowners_is_the_maintainer() -> None:
    assert not (REPO / ".github" / "CODEOWNERS").exists()
    assert not (REPO / "docs" / "CODEOWNERS").exists()
    rows: list[tuple[str, list[str]]] = []
    for raw in _read("CODEOWNERS").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        pattern, *owners = line.split()
        rows.append((pattern, owners))
    assert rows == [("*", ["@vtushar06"])]
    for _pattern, owners in rows:
        for owner in owners:
            assert re.fullmatch(r"@[A-Za-z0-9][A-Za-z0-9-]*", owner)


def test_security_policy_matches_the_tool() -> None:
    policy = _read("SECURITY.md")
    project = _project()
    assert project["project"]["authors"][0]["email"] in policy
    assert ADVISORY in policy
    assert "`main`" in policy or "main" in policy
    for classifier in project["project"]["classifiers"]:
        match = re.search(r"Python :: (\d+\.\d+)$", classifier)
        if match:
            assert match.group(1) in policy
    requirement = project["project"]["requires-python"]
    numbers = re.findall(r"\d+\.\d+", requirement)
    assert numbers and all(number in policy for number in numbers)
    model = _read("flaketriage/model.py")
    if "FLAKETRIAGE_MODEL_KEY" in model:
        assert "FLAKETRIAGE_MODEL_KEY" in policy
    if "http://localhost:11434/v1" in model:
        assert "http://localhost:11434/v1" in policy
    triage = _read(".github/workflows/triage.yml")
    if "PODMAN_READ_TOKEN" in triage:
        assert "PODMAN_READ_TOKEN" in policy
    assert "GITHUB_TOKEN" in policy
    assert "proposed-comments.md" in policy
    assert "data/journals" in policy
    assert "read-only" in policy
    lowered = policy.lower()
    for absent in ("bounty", "hall of fame", "pgp", "slack", "discord", "hackerone"):
        assert absent not in lowered


def test_changelog_0_2_0_folds_the_merged_work() -> None:
    text = _read("CHANGELOG.md")
    assert "\n## 0.2.0\n" in text
    for needle in (
        "known-flakes.json",
        "flaketriage trend",
        "flaketriage export",
        "PODMAN_READ_TOKEN",
        "model unavailable",
        "flaketriage.toml",
        "flaketriage quarantine",
        "action.yml",
        "flaketriage dashboard",
        "SECURITY.md",
        "Dependabot",
    ):
        assert needle in text
    folded = (
        "packaging.md",
        "reports.md",
        "signature-trends.md",
        "export-formats.md",
        "acquisition.md",
        "model.md",
        "profiles.md",
        "quarantine-list.md",
        "reusable-action.md",
        "html-dashboard.md",
        "repo-hygiene.md",
    )
    for name in folded:
        assert not (REPO / "changelog.d" / name).exists()
    project = _project()
    assert project["project"]["version"] == "0.2.0"
    assert project["tool"]["coverage"]["report"]["fail_under"] == 85
    assert "--cov-fail-under=85" in project["tool"]["pytest"]["ini_options"]["addopts"]


def test_readme_ends_with_the_security_note() -> None:
    readme = _read("README.md")
    heading = "\n## security and updates\n"
    assert heading in readme
    assert readme.rstrip().endswith("pinned in `pyproject.toml`.")
    assert readme.rfind(heading) > readme.rfind("\n## files\n")
    assert "SECURITY.md" in readme[readme.rfind(heading) :]
