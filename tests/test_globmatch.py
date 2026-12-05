"""CODEOWNERS path globs and the job/signature text globs."""

from __future__ import annotations

import pytest
from flaketriage.globmatch import GlobError, match_path, match_text, normalize_repo_path


def test_basename_matches_in_any_directory() -> None:
    assert match_path("*.bats", "health.bats")
    assert match_path("*.bats", "test/system/health.bats")
    assert not match_path("*.bats", "test/system/health.go")
    assert not match_path("*.bats", "health.bats/extra")


def test_slash_anchors_at_the_root() -> None:
    assert match_path("/README.md", "README.md")
    assert match_path("docs/*.md", "docs/guide.md")
    assert not match_path("docs/*.md", "docs/sub/guide.md")
    assert not match_path("/README.md", "docs/README.md")


def test_double_star_crosses_directories() -> None:
    assert match_path("**/healthcheck*", "healthcheck.bats")
    assert match_path("**/healthcheck*", "test/system/healthcheck.bats")
    assert not match_path("**/healthcheck*", "test/system/healthcheck/extra")
    assert match_path("test/e2e/**", "test/e2e/a")
    assert match_path("test/e2e/**", "test/e2e/a/b")
    assert not match_path("test/e2e/**", "test/e2e")
    assert match_path("test/e2e/**/*.bats", "test/e2e/a.bats")
    assert match_path("test/e2e/**/*.bats", "test/e2e/sub/a.bats")
    assert not match_path("test/e2e/**/*.bats", "test/e2e/a.go")
    assert match_path("**", "a/b")


def test_trailing_slash_matches_the_directory_and_its_children() -> None:
    assert match_path("docs/", "docs")
    assert match_path("docs/", "docs/readme.md")
    assert match_path("docs/", "pkg/docs/readme.md")
    assert not match_path("docs/", "docs-old")
    assert match_path("/docs/", "docs/a")
    assert not match_path("/docs/", "pkg/docs/a")


def test_question_mark_and_escapes_are_literals_when_escaped() -> None:
    assert match_path("file?.txt", "file1.txt")
    assert not match_path("file?.txt", "file12.txt")
    assert not match_path("file?.txt", "file/.txt")
    assert match_path(r"docs/\*", "docs/*")
    assert not match_path(r"docs/\*", "docs/a")
    assert match_text(r"a\*b", "a*b")
    assert not match_text(r"a\*b", "axb")


def test_text_star_matches_slashes_and_question_matches_one() -> None:
    assert match_text("linux*", "linux")
    assert match_text("linux*", "linux / arm64")
    assert match_text("*health*", "not ok |N| podman healthcheck")
    assert match_text("a?c", "abc")
    assert not match_text("a?c", "ac")
    assert match_text("*", "")


def test_empty_and_newline_patterns_are_rejected() -> None:
    with pytest.raises(GlobError, match="empty"):
        match_path("", "a")
    with pytest.raises(GlobError, match="newline"):
        match_path("a\nb", "a")
    with pytest.raises(GlobError, match="trailing escape"):
        match_text("foo\\", "foo")
    with pytest.raises(GlobError, match="empty"):
        match_path("/", "a")


def test_normalize_repo_path_rejects_escapes_and_absolutes() -> None:
    assert normalize_repo_path("./test/system/health.bats") == "test/system/health.bats"
    assert normalize_repo_path("test\\system\\health.bats") == "test/system/health.bats"
    with pytest.raises(GlobError, match="absolute"):
        normalize_repo_path("/etc/passwd")
    with pytest.raises(GlobError, match="absolute"):
        normalize_repo_path("C:/temp/a")
    with pytest.raises(GlobError, match="\\.\\."):
        normalize_repo_path("test/../../secret")
    with pytest.raises(GlobError, match="empty"):
        normalize_repo_path("  ")
    with pytest.raises(GlobError, match="not a string"):
        normalize_repo_path(None)  # type: ignore[arg-type]
