"""Which CI provider a command talks to.

The flag wins, then ``flaketriage.toml``, then the provider already
written on the corpus. A corpus that predates this choice has no
provider field and is GitHub. An explicit GitLab selection against that
corpus is refused, because the job ids are not interchangeable.

The GitLab URL follows the same order, except the URL saved on the
corpus beats the environment. A shell that happens to export
``GITLAB_URL`` must not retarget a checkout that was scanned against a
different instance.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass

from ..paths import corpus_path
from ..profile import WorkspaceConfig, workspace_config
from ..types import Corpus
from .github import GitHubProvider
from .gitlab.client import GitLabClient
from .gitlab.provider import GitLabProvider, check_ref, check_source
from .gitlab.url import DEFAULT_BASE, GitLabURLError, parse_base_url

_PROVIDERS = ("github", "gitlab")
_client: GitLabClient | None = None
_selection: Selection | None = None


@dataclass(frozen=True)
class Selection:
    """The choice in force for this process, before the corpus is consulted."""

    provider: str
    provider_explicit: bool
    gitlab_url: str | None
    gitlab_url_explicit: bool
    gitlab_source: str | None
    gitlab_source_explicit: bool
    gitlab_ref: str | None
    gitlab_ref_explicit: bool
    token: str | None = None
    token_header: str | None = None


def reset() -> None:
    """Drop the process-wide choice and any GitLab client a test installed."""
    global _selection, _client
    _selection = None
    _client = None


def set_client(client: GitLabClient | None) -> None:
    """Pin the GitLab client. Tests install a fake opener this way."""
    global _client
    _client = client


def configure(
    *,
    provider: str | None = None,
    gitlab_url: str | None = None,
    gitlab_source: str | None = None,
    gitlab_ref: str | None = None,
    token: str | None = None,
    token_header: str | None = None,
) -> Selection:
    """Apply command-line choices on top of the workspace file.

    ``None`` means the flag was absent, not that the value is empty.
    """
    global _selection
    file = workspace_config()
    chosen = _from_sources(
        file=file,
        provider=provider,
        gitlab_url=gitlab_url,
        gitlab_source=gitlab_source,
        gitlab_ref=gitlab_ref,
        token=token,
        token_header=token_header,
    )
    _check_choice(chosen)
    _selection = chosen
    return chosen


def current() -> Selection:
    """The pinned choice, or the workspace file when nothing has pinned one."""
    global _selection
    if _selection is None:
        chosen = _from_sources(file=workspace_config())
        _check_choice(chosen)
        _selection = chosen
    return _selection


def _check_choice(chosen: Selection) -> None:
    if chosen.provider == "github":
        _reject_gitlab_options(chosen)


def provider_for(state: Corpus) -> GitHubProvider | GitLabProvider:
    """The provider that may read ``state``.

    A mismatch between an explicit choice and the corpus exits before any
    request, so a GitLab token is not sent at a GitHub corpus and the
    reverse.
    """
    chosen = current()
    name = _provider_name(state, chosen)
    if name == "github":
        _reject_gitlab_options(chosen)
        return GitHubProvider()
    endpoint = _endpoint(state, chosen)
    source = _filter(
        state,
        "source",
        chosen.gitlab_source,
        chosen.gitlab_source_explicit,
        "gitlab source",
        check_source,
    )
    ref = _filter(
        state,
        "ref",
        chosen.gitlab_ref,
        chosen.gitlab_ref_explicit,
        "gitlab ref",
        check_ref,
    )
    return GitLabProvider(_gitlab_client(endpoint, chosen), source=source, ref=ref)


def _from_sources(
    *,
    file: WorkspaceConfig,
    provider: str | None = None,
    gitlab_url: str | None = None,
    gitlab_source: str | None = None,
    gitlab_ref: str | None = None,
    token: str | None = None,
    token_header: str | None = None,
) -> Selection:
    if provider is not None:
        name = provider
        explicit = True
    elif file.provider is not None:
        name = file.provider
        explicit = True
    else:
        name = "github"
        explicit = False
    if name not in _PROVIDERS:
        raise SystemExit(f"provider {name!r} is not github or gitlab")
    url, url_explicit = _url_from(file, gitlab_url)
    source, source_explicit = _text_from(file.gitlab_source, gitlab_source)
    ref, ref_explicit = _text_from(file.gitlab_ref, gitlab_ref)
    return Selection(
        provider=name,
        provider_explicit=explicit,
        gitlab_url=url,
        gitlab_url_explicit=url_explicit,
        gitlab_source=source,
        gitlab_source_explicit=source_explicit,
        gitlab_ref=ref,
        gitlab_ref_explicit=ref_explicit,
        token=token,
        token_header=token_header,
    )


def _url_from(file: WorkspaceConfig, flag: str | None) -> tuple[str | None, bool]:
    if flag is not None:
        return _normalise_url(flag), True
    if file.gitlab_url is not None:
        return file.gitlab_url, True
    env = os.environ.get("GITLAB_URL", "").strip() or os.environ.get("GITLAB_HOST", "").strip()
    if env:
        return _normalise_url(env), False
    return None, False


def _text_from(file_value: str | None, flag: str | None) -> tuple[str | None, bool]:
    if flag is not None:
        return flag, True
    if file_value is not None:
        return file_value, True
    return None, False


def _normalise_url(value: str) -> str:
    try:
        return parse_base_url(value).browser_base
    except GitLabURLError as exc:
        raise SystemExit(f"gitlab url {value!r} {exc}") from exc


def _provider_name(state: Corpus, chosen: Selection) -> str:
    stored = state.get("provider")
    if stored in _PROVIDERS:
        if chosen.provider_explicit and chosen.provider != stored:
            raise SystemExit(
                f"state in {corpus_path()} is for {stored}; "
                f"delete it to use --provider {chosen.provider}"
            )
        return str(stored)
    if state.get("repo"):
        if chosen.provider_explicit and chosen.provider != "github":
            raise SystemExit(
                f"state in {corpus_path()} has no provider and is treated as github; "
                f"delete it to use --provider {chosen.provider}"
            )
        return "github"
    return chosen.provider


def _endpoint(state: Corpus, chosen: Selection) -> str:
    stored = state.get("endpoint")
    stored_url = stored if isinstance(stored, str) and stored else None
    if chosen.gitlab_url_explicit:
        if stored_url and stored_url != chosen.gitlab_url:
            raise SystemExit(
                f"state in {corpus_path()} is for {stored_url}; "
                f"delete it to scan {chosen.gitlab_url}"
            )
        return chosen.gitlab_url or DEFAULT_BASE
    if stored_url:
        return stored_url
    if chosen.gitlab_url:
        return chosen.gitlab_url
    return DEFAULT_BASE


def _filter(
    state: Corpus,
    key: str,
    value: str | None,
    explicit: bool,
    label: str,
    check: Callable[[str], str],
) -> str | None:
    stored = state.get(key)
    stored_text = stored if isinstance(stored, str) and stored else None
    if explicit:
        checked = check(value or "")
        if stored_text and stored_text != checked:
            raise SystemExit(
                f"state in {corpus_path()} was scanned with {label} {stored_text}; "
                f"delete it to scan with {checked}"
            )
        return checked
    if stored_text:
        return check(stored_text)
    if value:
        return check(value)
    return None


def _reject_gitlab_options(chosen: Selection) -> None:
    # A URL that arrived from the environment is not a choice to use
    # GitLab. Only a flag or a workspace key is, and this provider is not.
    named = []
    if chosen.gitlab_url_explicit:
        named.append("--gitlab-url")
    if chosen.gitlab_source_explicit:
        named.append("--gitlab-source")
    if chosen.gitlab_ref_explicit:
        named.append("--gitlab-ref")
    if named:
        joined = ", ".join(named)
        raise SystemExit(f"{joined} applies to --provider gitlab")


def _gitlab_client(endpoint: str, chosen: Selection) -> GitLabClient:
    global _client
    if _client is not None:
        if _client.web_base != endpoint:
            raise SystemExit(f"gitlab client is bound to {_client.web_base}, not {endpoint}")
        return _client
    _client = GitLabClient(
        endpoint,
        token=chosen.token,
        token_header=chosen.token_header,
    )
    return _client
