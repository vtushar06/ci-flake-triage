"""The no-log marker is for an empty body or a storage-error page.

A short log is still a log. The old rule was "shorter than 1000 bytes",
which filed real framework lines as missing and would have accepted a
long storage-error page as a log.
"""

import pytest
from flaketriage import gh
from flaketriage.extract import extract_all, log_unavailable
from flaketriage.store import load_state, save_state

from tests import fakegh

STORAGE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    "<Error><Code>BlobNotFound</Code>"
    "<Message>The specified blob does not exist.</Message></Error>"
)
SHORT = "not ok 3 |220| podman healthcheck in 10ms\n"


def test_empty_and_storage_error_bodies() -> None:
    assert log_unavailable(None)
    assert log_unavailable("")
    assert log_unavailable("  \n")
    assert log_unavailable(STORAGE)
    replaced = STORAGE.replace("BlobNotFound", "ResourceNotFound")
    replaced = replaced.replace(
        "The specified blob does not exist.", "The specified resource does not exist."
    )
    assert log_unavailable(replaced)
    assert log_unavailable("BlobNotFoundThe specified blob does not exist.\n")
    assert len(SHORT) < 1000
    assert not log_unavailable(SHORT)
    # mentioned later in a real log, not the page itself
    real = SHORT + ("x" * 500) + "\nBlobNotFound in the test output\n"
    assert not log_unavailable(real)


def _flake() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [{"run_id": "1", "job_id": 2, "job": "sys", "date": "2026-08-01"}],
        }
    )


def test_a_short_log_is_extracted(monkeypatch: pytest.MonkeyPatch) -> None:
    _flake()
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/2/logs": SHORT})
    extract_all(log=lambda *_args: None)
    flake = load_state()["flakes"][0]
    assert flake["sig"] == "not ok |N| podman healthcheck"
    assert "no_log" not in flake


def test_a_storage_error_page_is_a_missing_log(monkeypatch: pytest.MonkeyPatch) -> None:
    _flake()
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/2/logs": STORAGE})
    extract_all(log=lambda *_args: None)
    flake = load_state()["flakes"][0]
    assert flake["no_log"] is True
    assert flake["sig"] is None


def test_an_empty_body_is_a_missing_log(monkeypatch: pytest.MonkeyPatch) -> None:
    _flake()
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/2/logs": " \n"})
    extract_all(log=lambda *_args: None)
    assert load_state()["flakes"][0]["no_log"] is True


def test_permission_failure_saves_nothing_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {"run_id": "1", "job_id": 1, "job": "sys", "date": "2026-08-01"},
                {"run_id": "1", "job_id": 2, "job": "int", "date": "2026-08-01"},
            ],
        }
    )
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/jobs/1/logs": SHORT,
            "repos/o/r/actions/jobs/2/logs": 403,
        },
    )
    with pytest.raises(gh.Forbidden, match="PODMAN_READ_TOKEN"):
        extract_all(log=lambda *_args: None)
    flakes = load_state()["flakes"]
    assert flakes[0]["sig"] == "not ok |N| podman healthcheck"
    assert "no_log" not in flakes[1]
    assert "sig" not in flakes[1]
