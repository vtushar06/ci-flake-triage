"""CODEOWNERS: last match wins, sections are labels, bad lines name themselves."""

from __future__ import annotations

from pathlib import Path

import pytest
from flaketriage.owners import (
    CodeownersError,
    load_codeowners,
    owner_token_ok,
    parse_codeowners,
    resolve_codeowners_file,
)

SAMPLE = """\
# default
* @global

[Docs]
docs/** @docs-team
docs/secret.md @security

^[Optional]
# a later rule takes the secret away
!docs/secret.md

vendor/my\\ file.txt user@example.com
*.js @acme/web
"""


def test_last_match_wins_and_negation_clears_owners() -> None:
    owners = parse_codeowners(SAMPLE, source="CODEOWNERS")
    readme = owners.lookup("README.md")
    assert readme.owners == ("@global",)
    assert readme.line == 2
    guide = owners.lookup("docs/guide.md")
    assert guide.owners == ("@docs-team",)
    assert guide.section == "Docs"
    assert "docs/**" in (guide.summary or "")
    secret = owners.lookup("docs/secret.md")
    assert secret.owners == ()
    assert secret.negated
    assert secret.section == "Optional"
    assert owners.lookup("src/app.js").owners == ("@acme/web",)
    spaced = owners.lookup("vendor/my file.txt")
    assert spaced.owners == ("user@example.com",)


def test_escaped_comment_is_not_a_comment() -> None:
    text = "docs/\\#hash.md @hash\n"
    owners = parse_codeowners(text, source="CODEOWNERS")
    assert owners.lookup("docs/#hash.md").owners == ("@hash",)


def test_real_repository_codeowners_assigns_the_maintainer() -> None:
    path = Path(__file__).resolve().parents[1] / "CODEOWNERS"
    owners = load_codeowners(path)
    assert owners.lookup("flaketriage/cli.py").owners == ("@vtushar06",)


def test_errors_name_the_line() -> None:
    with pytest.raises(CodeownersError, match="CODEOWNERS:2:"):
        parse_codeowners("# comment\n* not-an-owner\n", source="CODEOWNERS")
    with pytest.raises(CodeownersError, match="no owners"):
        parse_codeowners("docs/**\n", source="CODEOWNERS")
    with pytest.raises(CodeownersError, match="negated pattern does not take"):
        parse_codeowners("!docs/** @nope\n", source="CODEOWNERS")
    with pytest.raises(CodeownersError, match="section header"):
        parse_codeowners("[Docs @missing\n", source="CODEOWNERS")
    with pytest.raises(CodeownersError, match="section name is empty"):
        parse_codeowners("[]\n", source="CODEOWNERS")
    with pytest.raises(CodeownersError, match="trailing escape"):
        parse_codeowners("* @ok\\\n", source="CODEOWNERS")


def test_load_rejects_a_missing_file_and_bad_encoding(tmp_path: Path) -> None:
    missing = tmp_path / "CODEOWNERS"
    with pytest.raises(CodeownersError, match="No such file|not found|CODEOWNERS"):
        load_codeowners(missing)
    bad = tmp_path / "bad"
    bad.write_bytes(b"\xff")
    with pytest.raises(CodeownersError, match="UTF-8"):
        load_codeowners(bad)


def test_owner_tokens_and_resolution(tmp_path: Path) -> None:
    assert owner_token_ok("@vtushar06")
    assert owner_token_ok("@acme/web")
    assert owner_token_ok("triage@example.com")
    assert not owner_token_ok("vtushar06")
    assert not owner_token_ok("@")
    assert not owner_token_ok("not-an-email")
    workspace = tmp_path / "work"
    policy_dir = tmp_path / "policy"
    workspace.mkdir()
    policy_dir.mkdir()
    (policy_dir / "CODEOWNERS").write_text("* @near\n", encoding="utf-8")
    (workspace / "CODEOWNERS").write_text("* @far\n", encoding="utf-8")
    found = resolve_codeowners_file("CODEOWNERS", policy_dir=policy_dir, workspace=workspace)
    assert found == policy_dir / "CODEOWNERS"
    assert resolve_codeowners_file("missing", policy_dir=policy_dir, workspace=workspace) is None
    absolute = workspace / "CODEOWNERS"
    assert (
        resolve_codeowners_file(str(absolute), policy_dir=policy_dir, workspace=workspace)
        == absolute
    )
    assert (
        resolve_codeowners_file("/no/such/CODEOWNERS", policy_dir=policy_dir, workspace=workspace)
        is None
    )


def test_unmatched_path_explains_itself() -> None:
    owners = parse_codeowners("docs/** @docs\n", source="CODEOWNERS")
    miss = owners.lookup("src/main.go")
    assert miss.owners == ()
    assert "matched no pattern" in miss.summary
