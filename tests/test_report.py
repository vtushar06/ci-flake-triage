"""The report model, its two renderers, and the files the commands write."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from flaketriage import report as report_mod
from flaketriage.paths import reports_dir
from flaketriage.report import (
    _families,
    _shown,
    build_report,
    full_report,
    render_json,
    render_markdown,
    render_weekly,
    weekly,
)
from flaketriage.store import save_state

FIX = Path(__file__).resolve().parent / "fixtures"
TODAY = date(2026, 12, 1)
HEALTH = "not ok |N| podman healthcheck"


def mini() -> dict:
    return json.loads((FIX / "corpus" / "mini.json").read_text())


def issue_rows() -> list[dict]:
    raw = json.loads((FIX / "api" / "issues" / "flakes.json").read_text())
    return [
        {
            "number": item["number"],
            "title": item["title"],
            "body": item.get("body") or "",
        }
        for item in raw
        if "pull_request" not in item
    ]


def model():
    return build_report(mini(), issue_rows(), TODAY)


def _state(flakes: list[dict], runs: dict | None = None) -> dict:
    if runs is None:
        runs = {"1": {"attempts": 2, "created": "2026-11-28"}}
    return {
        "repo": "example/repo",
        "workflow": "ci.yml",
        "runs": runs,
        "flakes": flakes,
    }


def _flake(job: object, sig: object, day: str = "2026-11-28", **extra: object) -> dict:
    item: dict = {
        "run_id": "1",
        "job_id": job,
        "job": "sys local root fedora-current",
        "date": day,
        "sig": sig,
    }
    item.update(extra)
    return item


def test_golden_known_flakes_markdown() -> None:
    got = render_markdown(model())
    expected = (FIX / "corpus" / "golden" / "known-flakes.md").read_text()
    assert got == expected


def test_golden_known_flakes_json() -> None:
    got = render_json(model())
    expected = (FIX / "corpus" / "golden" / "known-flakes.json").read_text()
    assert got == expected


def test_golden_weekly() -> None:
    got = render_weekly(model())
    expected = (FIX / "corpus" / "golden" / "weekly.md").read_text()
    assert got == expected


def test_weekly_keeps_the_oracles_and_the_no_log_count_apart() -> None:
    text = render_weekly(model())
    summary = (
        "7 flakes this week: 6 rerun-confirmed and 1 corroborated, "
        "across 2 signatures. No retrievable log: 4."
    )
    assert summary in text
    assert "Warning: 4 of 7 flakes in this window have no retrievable log." in text
    assert "1 signatures" not in text
    assert "1 flakes" not in text


def test_markdown_injection_is_neutralised() -> None:
    shown = _shown("not ok |N| use `curl` | [x](y) <img>", 200)
    assert "`" not in shown
    for index, char in enumerate(shown):
        if char == "|":
            assert shown[index - 1] == "\\", shown


def test_shown_truncates_before_escaping_and_flattens_newlines() -> None:
    assert _shown("abcde`|", 5) == "abcde"
    assert _shown("`|\n", 10) == "'\\| "


def test_similar_signatures_are_suggested_not_merged() -> None:
    sigs = [
        "not ok |N| podman mount - basic test",
        "not ok |N| podman stop - basic test",
        "not ok |N| something else entirely different here",
    ]
    families = _families(sigs)
    assert len(families) == 1
    assert families[0] == sigs[:2]


def test_a_long_family_is_truncated_with_an_ellipsis() -> None:
    sigs = [
        "not ok |N| podman network thing alpha",
        "not ok |N| podman network thing alphe",
        "not ok |N| podman network thing alpho",
        "not ok |N| podman network thing alphu",
        "not ok |N| podman network thing alphy",
    ]
    flakes = [_flake(str(i), sig, "2026-11-01") for i, sig in enumerate(sigs)]
    text = render_markdown(build_report(_state(flakes), [], TODAY))
    family = next(line for line in text.splitlines() if "flakes across" in line)
    assert family.endswith(" ...")
    assert "alphy" not in family
    assert "alpha" in family


def test_counts_partition_the_corpus() -> None:
    report = model()
    assert report.flake_count == 18
    assert report.with_signature + report.no_marker + report.no_log == 18
    assert report.rerun + report.corroborated == 18
    assert report.no_log == 4
    assert report.corroborated == 1
    assert report.warning is None


def test_build_report_does_not_mutate_the_corpus() -> None:
    state = mini()
    before = json.dumps(state, sort_keys=True)
    build_report(state, issue_rows(), TODAY)
    assert json.dumps(state, sort_keys=True) == before


def test_int_job_id_is_carried_through_opaquely() -> None:
    data = json.loads(render_json(model()))
    seen: list[str] = []
    for bucket in data["buckets"]:
        for row in bucket["rows"]:
            for item in row["occurrences"]:
                assert isinstance(item["job_id"], str)
                seen.append(item["job_id"])
    assert "9001" in seen
    odd = build_report(_state([_flake("not-a-number", HEALTH)]), [], TODAY)
    assert odd.buckets[0].rows[0].occurrences[0].url.endswith("/job/not-a-number")


def test_stale_no_log_flag_does_not_hide_a_signature() -> None:
    state = _state([_flake("1", HEALTH, no_log=True)])
    report = build_report(state, [], TODAY)
    keys = {bucket.key for bucket in report.buckets}
    assert keys == {"test"}
    assert report.no_log == 0
    assert report.with_signature == 1


def test_no_log_majority_warns_in_markdown_and_json() -> None:
    flakes = [
        _flake("a", None, no_log=True),
        _flake("b", None, no_log=True),
        _flake("c", HEALTH),
    ]
    report = build_report(_state(flakes), [], TODAY)
    assert report.warning is not None
    assert report.warning.startswith("Warning: 2 of 3 flakes")
    assert report.warning in render_markdown(report)
    assert json.loads(render_json(report))["warning"] == report.warning


def test_job_names_keep_only_the_part_before_the_slash() -> None:
    flake = _flake("1", HEALTH)
    flake["job"] = "sys local root / podman"
    text = render_weekly(build_report(_state([flake]), [], TODAY))
    jobs = next(line for line in text.splitlines() if line.startswith("jobs:"))
    assert jobs == "jobs: sys local root"


def test_an_unknown_bucket_is_filed_under_unmatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(report_mod, "classify", lambda _sig, _raw="": ("other", "no"))
    report = build_report(_state([_flake("a", HEALTH)]), [], TODAY)
    assert [bucket.key for bucket in report.buckets] == ["unknown"]


def test_an_even_split_does_not_warn() -> None:
    flakes = [_flake("a", None, no_log=True), _flake("b", HEALTH)]
    report = build_report(_state(flakes), [], TODAY)
    assert report.warning is None
    assert "Warning:" not in render_markdown(report)


def test_weekly_plural_and_the_seven_day_edge() -> None:
    inside = TODAY - timedelta(days=7)
    outside = TODAY - timedelta(days=8)
    flakes = [
        _flake("a", HEALTH, inside.isoformat()),
        _flake("b", "not ok |N| podman outside the window", outside.isoformat()),
    ]
    text = render_weekly(build_report(_state(flakes), [], TODAY))
    assert (
        "1 flake this week: 1 rerun-confirmed and 0 corroborated, "
        "across 1 signature. No retrievable log: 0."
    ) in text
    assert "outside the window" not in text
    assert "1 flakes" not in text
    assert "1 signatures" not in text


def test_a_week_of_no_log_reads_as_a_data_problem() -> None:
    flakes = [_flake(str(i), None, no_log=True) for i in range(3)]
    text = render_weekly(build_report(_state(flakes), [], TODAY))
    assert (
        "3 flakes this week: 3 rerun-confirmed and 0 corroborated, "
        "across 0 signatures. No retrievable log: 3."
    ) in text
    assert "Warning: 3 of 3 flakes" in text


def test_empty_signature_is_labelled_no_marker() -> None:
    text = render_weekly(build_report(_state([_flake("a", "")]), [], TODAY))
    assert "`(no marker)`" in text
    assert "no retrievable log" not in text.split("No retrievable log:")[0]


def test_no_flakes_in_the_window() -> None:
    old = (TODAY - timedelta(days=8)).isoformat()
    text = render_weekly(build_report(_state([_flake("a", HEALTH, old)]), [], TODAY))
    assert "No flakes in the window." in text
    assert "Warning:" not in text


def test_today_uses_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            seen.append(tz)
            return datetime(2026, 8, 19, 23, 30, tzinfo=UTC)

    monkeypatch.setattr(report_mod.datetime, "datetime", Clock)
    assert report_mod._today() == date(2026, 8, 19)
    assert seen == [UTC]


def test_full_report_without_issues_does_not_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_mod, "load_state", mini)
    monkeypatch.setattr(report_mod, "reports_dir", lambda: tmp_path)

    def boom(repo: str) -> list[dict]:
        raise AssertionError(repo)

    monkeypatch.setattr(report_mod.matcher, "fetch_issues", boom)
    path = full_report(with_issues=False, today=TODAY, log=lambda _line: None)
    assert path == str(tmp_path / "known-flakes.md")
    text = (tmp_path / "known-flakes.md").read_text()
    data = json.loads((tmp_path / "known-flakes.json").read_text())
    assert "#23871" not in text
    assert data["flakes"]["total"] == 18
    assert data["warning"] is None


def test_full_report_with_issues_asks_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_mod, "load_state", mini)
    monkeypatch.setattr(report_mod, "reports_dir", lambda: tmp_path)
    seen: list[str] = []

    def fake(repo: str) -> list[dict]:
        seen.append(repo)
        return issue_rows()

    monkeypatch.setattr(report_mod.matcher, "fetch_issues", fake)
    full_report(with_issues=True, today=TODAY, log=lambda _line: None)
    assert seen == ["example/repo"]
    assert "#23871 needs-check" in (tmp_path / "known-flakes.md").read_text()


def test_full_report_with_no_runs_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_mod, "load_state", lambda: {"repo": None, "runs": {}, "flakes": []})
    monkeypatch.setattr(report_mod, "reports_dir", lambda: tmp_path)
    messages: list[str] = []
    assert full_report(log=messages.append) is None
    assert messages == ["no state yet - run scan first"]
    assert list(tmp_path.iterdir()) == []


def test_weekly_writes_without_fetching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_mod, "load_state", mini)
    monkeypatch.setattr(report_mod, "reports_dir", lambda: tmp_path)

    def boom(repo: str) -> list[dict]:
        raise AssertionError(repo)

    monkeypatch.setattr(report_mod.matcher, "fetch_issues", boom)
    path = weekly(today=TODAY, log=lambda _line: None)
    assert Path(path).name == "weekly.md"
    assert "week ending 2026-12-01" in Path(path).read_text()


def test_full_report_without_issues_writes_the_buckets() -> None:
    mount = "not ok |N| podman mount - basic test"
    stop = "not ok |N| podman stop - basic test"
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {
                "1": {"attempts": 2, "created": "2026-06-01"},
                "2": {"attempts": 1, "created": "2026-06-02"},
            },
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 10,
                    "job": "sys / lima",
                    "date": "2026-06-01",
                    "sig": mount,
                    "raw": mount,
                    "model": {"cause": "race", "confidence": "low", "deciding_line": "x"},
                },
                {
                    "run_id": "2",
                    "job_id": 11,
                    "job": "sys / lima",
                    "date": "2026-06-02",
                    "sig": stop,
                    "raw": stop,
                },
                {
                    "run_id": "1",
                    "job_id": 12,
                    "job": "sys / lima",
                    "date": "2026-06-01",
                    "sig": None,
                    "no_log": True,
                },
            ],
        }
    )
    out = full_report(with_issues=False, log=lambda *_args: None)
    assert out is not None
    text = Path(out).read_text(encoding="utf-8")
    assert "# known flakes - o/r" in text
    assert "rerun-confirmed" in text
    assert "no retrievable log" in text
    assert "race" in text
    assert "possible families" in text
    assert "podman mount" in text


def test_empty_state_writes_nothing() -> None:
    assert full_report(with_issues=False, log=lambda *_args: None) is None
    assert not (reports_dir() / "known-flakes.md").exists()


def test_weekly_keeps_the_last_seven_days() -> None:
    today = datetime.now(UTC).date()
    inside = today.isoformat()
    outside = (today - timedelta(days=30)).isoformat()
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 2, "created": inside}},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 1,
                    "job": "sys / lima",
                    "date": inside,
                    "sig": "not ok |N| podman healthcheck",
                },
                {
                    "run_id": "1",
                    "job_id": 2,
                    "job": "sys / lima",
                    "date": outside,
                    "sig": "not ok |N| podman ancient",
                },
            ],
        }
    )
    out = weekly(log=lambda *_args: None)
    text = Path(out).read_text(encoding="utf-8")
    assert "podman healthcheck" in text
    assert "ancient" not in text


def test_report_no_issues_offline_against_the_committed_corpus(
    tmp_path: Path,
) -> None:
    from flaketriage.cli import main

    repo = Path(__file__).resolve().parents[1]
    chosen = tmp_path / "offline"
    (chosen / "data").mkdir(parents=True)
    corpus_path = repo / "data" / "corpus.json"
    (chosen / "data" / "corpus.json").write_text(
        corpus_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert main(["--data-dir", str(chosen), "report", "--no-issues"]) == 0
    text = (chosen / "reports" / "known-flakes.md").read_text(encoding="utf-8")
    data = json.loads((chosen / "reports" / "known-flakes.json").read_text(encoding="utf-8"))
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    assert data["repo"] == corpus["repo"]
    # load merges a job that the v1 file stored twice, so the report counts
    # each job once rather than each row of the file
    jobs = {(str(flake["run_id"]), str(flake["job_id"])) for flake in corpus["flakes"]}
    assert data["flakes"]["total"] == len(jobs)
    assert data["flakes"]["rerun"] + data["flakes"]["corroborated"] == data["flakes"]["total"]
    covered = data["flakes"]["with_signature"] + data["flakes"]["no_marker"]
    assert covered + data["flakes"]["no_log"] == data["flakes"]["total"]
    assert corpus["repo"] in text
    assert "rerun-confirmed" in text
    assert "corroborated" in text
    dominates = data["flakes"]["no_log"] * 2 > data["flakes"]["total"]
    assert (data["warning"] is not None) is dominates
    assert ("Warning:" in text) is dominates


def test_committed_corpus_renders_offline() -> None:
    repo = Path(__file__).resolve().parents[1]
    state = json.loads((repo / "data" / "corpus.json").read_text())
    report = build_report(state, [], date(2026, 12, 4))
    assert report.repo == state["repo"]
    assert report.flake_count == len(state["flakes"])
    assert report.rerun + report.corroborated == report.flake_count
    covered = report.with_signature + report.no_marker + report.no_log
    assert covered == report.flake_count
    data = json.loads(render_json(report))
    assert data["flakes"]["total"] == report.flake_count
    dominates = report.no_log * 2 > report.flake_count
    assert (report.warning is not None) is dominates
    text = render_markdown(report)
    assert ("Warning:" in text) is dominates
    assert state["repo"] in text
    # rendering the week must not need the network either
    assert render_weekly(report).startswith("# flake report, week ending ")
