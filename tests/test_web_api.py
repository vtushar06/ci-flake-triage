"""JSON routes agree with the report, dashboard, trend, and quarantine models."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from flaketriage import gh
from flaketriage.dashboard import build_model
from flaketriage.propose import build_drafts
from flaketriage.quarantine import build
from flaketriage.report import build_report, render_weekly
from flaketriage.store import save_state
from flaketriage.trend import to_dict, trends
from flaketriage.web.routes import ROUTES

from tests.webutil import TODAY, call, install_mini, json_body, make_app, mini_state


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch):
    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("serve called GitHub")

    monkeypatch.setattr(gh, "api", boom)
    monkeypatch.setattr(gh, "api_text", boom)
    monkeypatch.setattr(gh, "api_bytes", boom)
    install_mini()
    return make_app()


def test_summary_matches_the_dashboard_and_the_week(app) -> None:
    state = mini_state()
    model = build_model(state, today=TODAY)
    report = build_report(state, [], TODAY)
    body = json_body(call(app, "/api/summary"))
    assert body["repo"] == model.repo
    assert body["flakes"] == model.flakes
    assert body["runs"] == model.runs
    assert body["reruns"] == model.reruns
    assert body["pending"] == model.pending
    assert [(item["label"], item["value"]) for item in body["summary"]] == [
        (item.label, item.value) for item in model.summary
    ]
    assert [item["date"] for item in body["daily"]] == [day for day, _count in model.daily]
    weekly = render_weekly(report)
    week = body["week"]
    assert f"{week['rerun']} rerun-confirmed" in weekly
    assert f"{week['corroborated']} corroborated" in weekly
    assert f"No retrievable log: {week['no_log']}" in weekly
    assert body["read_only"] is True
    assert body["report"]["flakes"] == report.flake_count


def test_flakes_filter_sort_and_page(app) -> None:
    first = json_body(call(app, "/api/flakes?limit=2&bucket=test"))
    assert first["limit"] == 2
    assert first["total"] >= 2
    assert all(item["bucket"] == "test" for item in first["items"])
    second = json_body(call(app, "/api/flakes?limit=2&offset=2&bucket=test"))
    assert second["items"][0]["job_id"] != first["items"][0]["job_id"]
    assert "Link" in dict(call(app, "/api/flakes?limit=2").headers)
    ordered = json_body(call(app, "/api/flakes?sort=job&order=asc&limit=200"))
    names = [item["job"] for item in ordered["items"]]
    assert names == sorted(names, key=str.casefold)
    since = json_body(call(app, "/api/flakes?since=2026-11-28&until=2026-11-28"))
    assert since["total"] >= 1
    assert all(item["date"] == "2026-11-28" for item in since["items"])


def test_flake_detail_and_unknown_id(app) -> None:
    body = json_body(call(app, "/api/flakes/9401"))
    assert body["run_id"] == "104"
    assert body["signature"]
    missing = call(app, "/api/flakes/does-not-exist")
    assert missing.status == 404
    assert json_body(missing)["error"] == "not_found"


def test_signatures_and_families_match_the_report(app) -> None:
    report = build_report(mini_state(), [], TODAY)
    body = json_body(call(app, "/api/signatures?limit=200"))
    rows = [row for bucket in report.buckets for row in bucket.rows]
    assert body["total"] == len(rows)
    assert body["items"][0]["count"] == rows[0].count
    families = json_body(call(app, "/api/families"))
    expected = [
        (bucket.key, list(family.signatures), family.total)
        for bucket in report.buckets
        for family in bucket.families
    ]
    assert [
        (item["bucket"], [member["signature"] for member in item["signatures"]], item["flakes"])
        for item in families["items"]
    ] == [(key, sigs[:8], total) for key, sigs, total in expected]
    one = json_body(call(app, "/api/families/" + families["items"][0]["id"]))
    assert one["flakes"] == families["items"][0]["flakes"]
    assert call(app, "/api/families/nope").status == 404
    sig_id = next(item["id"] for item in body["items"] if item["id"])
    detail = json_body(call(app, "/api/signatures/" + sig_id))
    assert detail["occurrences"]
    assert call(app, "/api/signatures/ab").status == 404


def test_jobs_and_runs(app) -> None:
    jobs = json_body(call(app, "/api/jobs?limit=200"))
    assert (
        sum(item["flakes"] for item in jobs["items"])
        == json_body(call(app, "/api/flakes?limit=1"))["total"]
    )
    runs = json_body(call(app, "/api/runs"))
    assert {item["run_id"] for item in runs["items"]} == set(mini_state()["runs"])
    rerun = json_body(call(app, "/api/runs?rerun=true&limit=200"))
    assert all(item["rerun"] for item in rerun["items"])
    one = json_body(call(app, "/api/runs/101"))
    assert one["flakes"] >= 1
    assert call(app, "/api/runs/missing").status == 404


def test_trends_match_the_trend_report(app) -> None:
    expected = to_dict(trends(mini_state(), TODAY))
    body = json_body(call(app, "/api/trends"))
    assert body["as_of"] == expected["as_of"]
    assert body["counts"] == expected["counts"]
    assert body["windows"] == expected["windows"]
    assert body["signatures"] == expected["signatures"]
    assert body["matched"] == len(expected["signatures"])
    narrowed = json_body(call(app, "/api/trends?status=new&q=no-such-signature"))
    assert narrowed["counts"] == expected["counts"]
    assert narrowed["signatures"] == []
    assert narrowed["matched"] == 0


def test_quarantine_matches_build(app) -> None:
    document = build(mini_state(), today=TODAY, issues=[], min_count=1, limit=0)
    body = json_body(call(app, "/api/quarantine?min_count=1&max=0&limit=200"))
    assert body["suggestion"]["available"] is True
    assert [item["signature"] for item in body["suggestion"]["entries"]] == [
        entry.signature for entry in document.entries
    ]
    assert body["audit"]["loaded"] is False


def test_proposals_follow_build_drafts(app, tmp_path: Path) -> None:
    signature = "not ok |N| podman healthcheck"
    issues = [{"number": 17, "title": "zzzz unique", "body": signature}]
    path = tmp_path / "issues.json"
    path.write_text(json.dumps(issues), encoding="utf-8")
    app = make_app(issues_path=path)
    report = build_report(mini_state(), issues, TODAY)
    drafts = build_drafts(report, min_count=3)
    body = json_body(call(app, "/api/proposals?min_count=3"))
    assert body["issues_loaded"] is True
    assert [item["issue"] for item in body["items"]] == [draft.issue for draft in drafts]
    assert drafts
    assert any(
        sig["signature"] == signature for item in body["items"] for sig in item["signatures"]
    )


def test_diffs_use_attemptdiff_and_hide_shared_lines(app, tmp_path: Path) -> None:
    from flaketriage.attemptdiff import diff

    logs = tmp_path / "logs"
    logs.mkdir()
    fail = "setup line\nSECRET_TOKEN=abc\nnot ok 1 | podman healthcheck\nonly-in-fail\n"
    passed = "setup line\nSECRET_TOKEN=abc\nok 1 | podman healthcheck\n"
    (logs / "9401.fail.log").write_text(fail, encoding="utf-8")
    (logs / "9401.pass.log").write_text(passed, encoding="utf-8")
    app = make_app(logs_path=logs)
    body = json_body(call(app, "/api/diffs/9401"))
    assert body["available"] is True
    assert body["lines"] == diff(fail, passed)
    assert b"SECRET_TOKEN" not in call(app, "/api/diffs/9401").body
    listed = json_body(call(app, "/api/diffs?oracle=rerun&available=true&limit=200"))
    assert any(item["job_id"] == "9401" for item in listed["items"])
    missing = json_body(call(app, "/api/diffs/9001"))
    assert missing["available"] is False


def test_diff_rejects_a_symlink_that_leaves_the_directory(tmp_path: Path) -> None:
    install_mini()
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("SECRET-OUTSIDE", encoding="utf-8")
    (logs / "9401.fail.log").symlink_to(outside)
    (logs / "9401.pass.log").write_text("ok\n", encoding="utf-8")
    app = make_app(logs_path=logs)
    body = json_body(call(app, "/api/diffs/9401"))
    assert body["available"] is False
    assert "escape" in body["reason"]
    assert b"SECRET-OUTSIDE" not in call(app, "/api/diffs/9401").body


def test_html_pages_render(app) -> None:
    pages = [
        "/",
        "/flakes",
        "/flakes/9401",
        "/signatures",
        "/families",
        "/jobs",
        "/runs",
        "/runs/101",
        "/trends",
        "/quarantine",
        "/diffs",
        "/diffs/9401",
        "/proposals",
    ]
    sigs = json_body(call(app, "/api/signatures?limit=1&bucket=test"))
    if sigs["items"] and sigs["items"][0]["id"]:
        pages.append("/signatures/" + sigs["items"][0]["id"])
    families = json_body(call(app, "/api/families?limit=1"))
    if families["items"]:
        pages.append("/families/" + families["items"][0]["id"])
    for path in pages:
        response = call(app, path)
        assert response.status == 200, path
        assert b"<!DOCTYPE html>" in response.body
        assert b"/static/serve.css" in response.body


def test_openapi_lists_every_route(app) -> None:
    spec = json_body(call(app, "/openapi.json"))
    assert spec["openapi"] == "3.0.3"
    assert spec["info"]["version"] == "0.2.0"
    for route in ROUTES:
        assert route.path in spec["paths"]
        assert "get" in spec["paths"][route.path]


def test_bad_query_is_400(app) -> None:
    response = call(app, "/api/flakes?limit=0")
    assert response.status == 400
    assert json_body(response)["error"] == "bad_query"
    assert call(app, "/api/flakes?nope=1").status == 400
    assert call(app, "/api/flakes?since=2026-13-01").status == 400
    assert call(app, "/api/flakes?since=2026-11-02&until=2026-11-01").status == 400
    assert call(app, "/api/health?x=1").status == 400


def test_reload_sees_a_new_flake_and_a_broken_file_is_500() -> None:
    install_mini()
    app = make_app()
    before = json_body(call(app, "/api/health"))["flakes"]
    state = mini_state()
    state["flakes"].append(
        {
            "run_id": "200",
            "job_id": "2001",
            "job": "added",
            "date": "2026-11-30",
            "sig": "not ok |N| added flake",
            "raw": "not ok |N| added flake",
        }
    )
    state["runs"]["200"] = {"attempts": 2, "created": "2026-11-30"}
    save_state(state)
    assert json_body(call(app, "/api/health"))["flakes"] == before + 1
    from flaketriage.paths import corpus_path

    corpus_path().write_text("{", encoding="utf-8")
    broken = call(app, "/api/health")
    assert broken.status == 500
    assert json_body(broken)["error"] == "corpus"
    save_state(mini_state())
    assert json_body(call(app, "/api/health"))["flakes"] == before


def test_ambiguous_job_id_names_both_runs() -> None:
    state = mini_state()
    state["flakes"].append(
        {
            "run_id": "999",
            "job_id": "9401",
            "job": "other",
            "date": "2026-11-01",
            "sig": "not ok |N| other",
            "raw": "not ok |N| other",
        }
    )
    state["runs"]["999"] = {"attempts": 2, "created": "2026-11-01"}
    save_state(state)
    app = make_app()
    conflict = call(app, "/api/flakes/9401")
    assert conflict.status == 409
    assert sorted(json_body(conflict)["details"]["run_ids"]) == ["104", "999"]
    named = json_body(call(app, "/api/runs/104/jobs/9401"))
    assert named["run_id"] == "104"


def test_pending_extraction_is_not_called_no_log() -> None:
    from flaketriage.store import load_state

    state = mini_state()
    state["flakes"].append(
        {"run_id": "300", "job_id": "3001", "job": "not extracted", "date": "2026-11-02"}
    )
    state["runs"]["300"] = {"attempts": 2, "created": "2026-11-02"}
    save_state(state)
    app = make_app()
    body = json_body(call(app, "/api/flakes?extraction=pending"))
    assert body["total"] == 1
    assert body["items"][0]["extraction"] == "pending"
    assert body["items"][0]["bucket"] == "no-log"
    summary = json_body(call(app, "/api/summary"))
    assert summary["pending"] == build_model(load_state(), today=TODAY).pending
