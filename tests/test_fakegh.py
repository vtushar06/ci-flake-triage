import pytest
from flaketriage import gh

from tests import fakegh


def test_json_route_and_a_later_page_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = fakegh.install(
        monkeypatch,
        {"repos/o/r/actions/workflows/1/runs": {"workflow_runs": [{"id": 1}]}},
    )
    assert list(gh.paginate("repos/o/r/actions/workflows/1/runs", "workflow_runs")) == [{"id": 1}]
    assert any("page=2" in path for path in fake.paths)


def test_steps_retries_a_502_then_returns_the_log(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = fakegh.install(
        monkeypatch,
        {"repos/o/r/actions/jobs/1/logs": fakegh.Steps(502, "hello log\n")},
    )
    assert gh.api_text("repos/o/r/actions/jobs/1/logs") == "hello log\n"
    assert fake.slept == [5]


def test_none_is_a_missing_log(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(monkeypatch, {"repos/o/r/actions/jobs/1/logs": None})
    assert gh.api_text("repos/o/r/actions/jobs/1/logs") is None


def test_unknown_route_does_not_touch_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    fakegh.install(monkeypatch, {})
    with pytest.raises(AssertionError, match="no fake gh route"):
        gh.api("repos/missing")
