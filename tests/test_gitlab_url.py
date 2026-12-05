"""GitLab base URLs, project ids, and the created window."""

from __future__ import annotations

import pytest
from flaketriage.providers.gitlab.url import (
    GitLabURLError,
    parse_base_url,
    project_from_argument,
    quote_project,
    same_origin,
)
from flaketriage.providers.window import WindowError, parse_created


def test_origin_and_api_suffix_are_the_same_instance() -> None:
    plain = parse_base_url("https://gitlab.example.com")
    suffixed = parse_base_url("https://gitlab.example.com/api/v4/")
    assert plain.api_root == "https://gitlab.example.com/api/v4"
    assert suffixed.api_root == plain.api_root
    assert plain.browser_base == "https://gitlab.example.com"
    assert plain.origin == "https://gitlab.example.com"


def test_a_path_prefix_is_kept_on_a_self_hosted_install() -> None:
    instance = parse_base_url("http://example.com/gitlab/")
    assert instance.browser_base == "http://example.com/gitlab"
    assert instance.api_root == "http://example.com/gitlab/api/v4"
    assert instance.api("/projects/1") == "http://example.com/gitlab/api/v4/projects/1"


def test_a_base_url_with_a_secret_or_a_query_is_rejected() -> None:
    for value in (
        "",
        "ftp://gitlab.example.com",
        "https://user:token@gitlab.example.com",
        "https://gitlab.example.com/api?private_token=x",
        "https://gitlab.example.com/api#frag",
        "https://gitlab.example.com/../gitlab",
        "gitlab.example.com",
    ):
        with pytest.raises(GitLabURLError):
            parse_base_url(value)


def test_project_ids_are_encoded_as_one_segment() -> None:
    assert quote_project("9") == "9"
    assert quote_project("acme/widgets") == "acme%2Fwidgets"
    assert quote_project("acme/sub/widgets") == "acme%2Fsub%2Fwidgets"
    for value in ("", "0", "00", "acme//widgets", "acme/../widgets", "https://x/y", "acme widgets"):
        with pytest.raises(GitLabURLError):
            quote_project(value)


def test_a_project_url_must_be_on_this_instance() -> None:
    instance = parse_base_url("https://gitlab.example.com")
    assert project_from_argument("acme/widgets", instance) == "acme/widgets"
    assert (
        project_from_argument("https://gitlab.example.com/acme/widgets/-/pipelines/4", instance)
        == "acme/widgets"
    )
    with pytest.raises(GitLabURLError, match="host"):
        project_from_argument("https://gitlab.com/acme/widgets", instance)


def test_a_project_url_under_a_path_prefix_strips_the_prefix() -> None:
    instance = parse_base_url("https://example.com/gitlab")
    assert (
        project_from_argument("https://example.com/gitlab/acme/widgets/-/jobs/3", instance)
        == "acme/widgets"
    )
    with pytest.raises(GitLabURLError, match="not under"):
        project_from_argument("https://example.com/other/acme/widgets", instance)


def test_redirects_stay_on_the_same_origin() -> None:
    assert same_origin("https://gitlab.example.com/api/v4/x", "https://gitlab.example.com/next")
    assert same_origin("https://gitlab.example.com/a", "https://gitlab.example.com:443/b")
    assert not same_origin("https://gitlab.example.com/a", "http://gitlab.example.com/a")
    assert not same_origin("https://gitlab.example.com/a", "https://evil.example/a")
    assert not same_origin("https://gitlab.example.com/a", "https://gitlab.example.com:8443/a")


def test_created_window_is_inclusive_of_both_days() -> None:
    assert parse_created(None) == (None, None)
    assert parse_created("  ") == (None, None)
    assert parse_created("2026-08-01") == ("2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z")
    assert parse_created("2026-08-01..2026-08-03") == (
        "2026-08-01T00:00:00Z",
        "2026-08-04T00:00:00Z",
    )
    assert parse_created(">=2026-08-01") == ("2026-08-01T00:00:00Z", None)
    assert parse_created("<=2026-08-01") == (None, "2026-08-02T00:00:00Z")
    assert parse_created("2026-08-01..*") == ("2026-08-01T00:00:00Z", None)
    assert parse_created("*..2026-08-01") == (None, "2026-08-02T00:00:00Z")


def test_a_bad_created_window_names_the_form() -> None:
    for value in ("2026-02-31", "20260801", "yesterday", "2026-08-03..2026-08-01", "a..b..c"):
        with pytest.raises(WindowError):
            parse_created(value)
