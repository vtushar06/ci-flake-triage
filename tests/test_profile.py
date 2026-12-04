"""Profile files: selection, validation, and the workspace override."""

from __future__ import annotations

from pathlib import Path

import pytest
from flaketriage.profile import ProfileError, active, clear_cache, load

MIN = """\
issue_label = "flakes"
stopwords = ["the"]
markers = ['FAIL .*']
infra_lines = []
masks = []
rules = [{ bucket = "test", pattern = '^FAIL ', why = "a failure" }]
"""


def _message(exc: ProfileError) -> str:
    code = exc.code
    return code if isinstance(code, str) else str(exc)


def _select(workspace: Path, name: str, body: str) -> None:
    profiles = workspace / "profiles"
    profiles.mkdir(exist_ok=True)
    (profiles / f"{name}.toml").write_text(body, encoding="utf-8")
    (workspace / "flaketriage.toml").write_text(f'profile = "{name}"\n', encoding="utf-8")
    clear_cache()


def test_missing_config_uses_the_shipped_podman_profile(workspace: Path) -> None:
    clear_cache()
    prof = active()
    assert prof.name == "podman"
    assert prof.issue_label == "flakes"
    assert prof.stopwords == frozenset(
        {"podman", "test", "tests", "the", "and", "with", "for", "not"}
    )
    assert [item.pattern for item in prof.markers] == [
        r"not ok [0-9]+ .*",
        r"#\| FAIL: .*",
        r"\[FAIL\] .*",
        r"make: \*\*\* \[[^\]]*\] Error [0-9]+",
    ]
    assert workspace not in prof.path.parents


def test_workspace_file_selects_generic(workspace: Path) -> None:
    (workspace / "flaketriage.toml").write_text('profile = "generic"\n', encoding="utf-8")
    clear_cache()
    prof = active()
    assert prof.name == "generic"
    assert any(item.pattern.startswith("FAILED ") for item in prof.markers)
    assert prof.infra_lines == ()


def test_workspace_profile_replaces_the_shipped_one(workspace: Path) -> None:
    _select(workspace, "podman", MIN.replace("pattern = '^FAIL '", "pattern = '^NOPE '"))
    prof = active()
    assert prof.path.parent == workspace / "profiles"
    assert prof.rules[0].pattern.pattern == "^NOPE "


def test_rewriting_the_file_is_visible_without_a_restart(workspace: Path) -> None:
    _select(workspace, "custom", MIN)
    assert active().issue_label == "flakes"
    rewritten = MIN.replace('issue_label = "flakes"', 'issue_label = "ci-flake"')
    (workspace / "profiles" / "custom.toml").write_text(rewritten, encoding="utf-8")
    assert active().issue_label == "ci-flake"


def test_packaged_alias_matches_the_profile_bytes() -> None:
    # resources/* is what a wheel ships, so each profile is also linked there.
    root = Path(__file__).resolve().parents[1] / "flaketriage" / "resources"
    for name in ("podman", "generic"):
        assert (root / f"{name}.toml").read_bytes() == (
            root / "profiles" / f"{name}.toml"
        ).read_bytes()


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("nope = 1\n" + MIN, "unknown key 'nope'"),
        (
            "\n".join(line for line in MIN.splitlines() if not line.startswith("issue_label"))
            + "\n",
            "missing key 'issue_label'",
        ),
        (MIN.replace('issue_label = "flakes"', 'issue_label = ""'), "key 'issue_label' is empty"),
        (
            MIN.replace('issue_label = "flakes"', "issue_label = 1"),
            "key 'issue_label' must be a string",
        ),
        (MIN.replace("['FAIL .*']", "['(']"), "key 'markers[0]' is not a valid regex"),
        (MIN.replace("['FAIL .*']", "['']"), "key 'markers[0]' is empty"),
        (
            MIN.replace("markers = ['FAIL .*']", 'markers = "FAIL"'),
            "key 'markers' must be an array",
        ),
        (
            MIN.replace('stopwords = ["the"]', "stopwords = [1]"),
            "key 'stopwords[0]' must be a string",
        ),
        (MIN.replace("masks = []", "masks = ['nope']"), "key 'masks[0]' must be a table"),
        (
            MIN.replace(
                'rules = [{ bucket = "test", pattern = \'^FAIL \', why = "a failure" }]',
                'rules = [{ bucket = "test", pattern = \'^FAIL \', why = "a failure", weight = 1 }]',
            ),
            "unknown key 'rules[0].weight'",
        ),
        (
            MIN.replace('bucket = "test"', 'bucket = "flaky"'),
            "key 'rules[0].bucket' is 'flaky'; known buckets are test, designed, infra, no-log, unknown",
        ),
        (MIN.replace('why = "a failure"', 'why = "  "'), "key 'rules[0].why' is empty"),
        ("issue_label = [\n", "invalid TOML"),
    ],
)
def test_invalid_profile_names_the_file_and_the_key(tmp_path: Path, body: str, needle: str) -> None:
    path = tmp_path / "broken.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ProfileError) as raised:
        load(path)
    message = _message(raised.value)
    assert str(path) in message
    assert needle in message


def test_mask_regex_names_the_key(tmp_path: Path) -> None:
    path = tmp_path / "masks.toml"
    path.write_text(
        """\
issue_label = "flakes"
stopwords = ["the"]
markers = ['FAIL .*']
infra_lines = []
rules = [{ bucket = "test", pattern = '^FAIL ', why = "a failure" }]
[[masks]]
pattern = '('
replace = ''
""",
        encoding="utf-8",
    )
    with pytest.raises(ProfileError) as raised:
        load(path)
    assert "key 'masks[0].pattern' is not a valid regex" in _message(raised.value)


def test_mask_unknown_key_names_the_nested_key(tmp_path: Path) -> None:
    path = tmp_path / "masks.toml"
    path.write_text(
        """\
issue_label = "flakes"
stopwords = ["the"]
markers = ['FAIL .*']
infra_lines = []
rules = [{ bucket = "test", pattern = '^FAIL ', why = "a failure" }]
[[masks]]
pattern = 'x'
replace = ''
extra = 1
""",
        encoding="utf-8",
    )
    with pytest.raises(ProfileError) as raised:
        load(path)
    message = _message(raised.value)
    assert "unknown key 'masks[0].extra'" in message
    assert str(path) in message


def test_bad_utf8_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.toml"
    path.write_bytes(b"\xff")
    with pytest.raises(ProfileError) as raised:
        load(path)
    assert "utf-8" in _message(raised.value)
    assert str(path) in _message(raised.value)


def test_selector_rejects_an_unknown_key(workspace: Path) -> None:
    path = workspace / "flaketriage.toml"
    path.write_text('profile = "podman"\nextra = 1\n', encoding="utf-8")
    clear_cache()
    with pytest.raises(ProfileError) as raised:
        active()
    message = _message(raised.value)
    assert str(path) in message
    assert "unknown key 'extra'" in message


def test_empty_profile_name_is_rejected(workspace: Path) -> None:
    path = workspace / "flaketriage.toml"
    path.write_text('profile = ""\n', encoding="utf-8")
    clear_cache()
    with pytest.raises(ProfileError) as raised:
        active()
    message = _message(raised.value)
    assert str(path) in message
    assert "key 'profile' is empty" in message


def test_selector_requires_a_plain_name(workspace: Path) -> None:
    (workspace / "flaketriage.toml").write_text('profile = "../podman"\n', encoding="utf-8")
    clear_cache()
    with pytest.raises(ProfileError) as raised:
        active()
    assert "key 'profile'" in _message(raised.value)


def test_missing_profile_names_where_it_looked(workspace: Path) -> None:
    selector = workspace / "flaketriage.toml"
    selector.write_text('profile = "no-such"\n', encoding="utf-8")
    clear_cache()
    with pytest.raises(ProfileError) as raised:
        active()
    message = _message(raised.value)
    assert str(selector) in message
    assert "no-such" in message
    assert "profiles/no-such.toml" in message


def test_comments_only_selector_is_an_error(workspace: Path) -> None:
    (workspace / "flaketriage.toml").write_text("# forgot the key\n", encoding="utf-8")
    clear_cache()
    with pytest.raises(ProfileError) as raised:
        active()
    assert "missing key 'profile'" in _message(raised.value)


def test_stopwords_are_lowercased(tmp_path: Path) -> None:
    path = tmp_path / "case.toml"
    path.write_text(MIN.replace('["the"]', '["The", "AND"]'), encoding="utf-8")
    assert load(path).stopwords == frozenset({"the", "and"})
