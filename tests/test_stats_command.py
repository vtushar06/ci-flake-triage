"""The stats command and the report, trend, and quarantine hooks.

Default output of those three commands stays what it was. ``--stats`` is
what adds the intervals.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from flaketriage import cli
from flaketriage.report import build_report, render_json, render_markdown
from flaketriage.stats.errors import StatsError
from flaketriage.stats.hooks import annotate_quarantine, report_bundle, trend_rows
from flaketriage.store import save_state

TODAY = date(2026, 8, 20)
HEALTH = "not ok |N| podman healthcheck"


def _corpus(tmp_path: Path) -> None:
    # Early days plus a burst inside the week ending 2026-08-20, so `trend`
    # has a signature to test and `stats` has a rate above zero.
    dates = [
        "2026-08-01",
        "2026-08-02",
        "2026-08-03",
        "2026-08-10",
        "2026-08-12",
        "2026-08-18",
        "2026-08-19",
        "2026-08-20",
    ]
    runs = {str(i): {"attempts": 2, "created": day} for i, day in enumerate(dates, start=1)}
    flakes = []
    for run_id, day in (
        ("1", "2026-08-01"),
        ("6", "2026-08-18"),
        ("7", "2026-08-19"),
        ("8", "2026-08-20"),
    ):
        flakes.append(
            {
                "run_id": run_id,
                "job_id": run_id + "0",
                "job": "linux",
                "date": day,
                "sig": HEALTH,
                "raw": HEALTH,
            }
        )
    flakes.append(
        {
            "run_id": "4",
            "job_id": "40",
            "job": "win",
            "date": "2026-08-10",
            "sig": "make: *** [TARGET] Error",
            "raw": "",
        }
    )
    save_state(
        {
            "schema": 2,
            "repo": "acme/widgets",
            "workflow": "ci.yml",
            "runs": runs,
            "flakes": flakes,
        }
    )


def test_stats_text_json_and_csv(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _corpus(tmp_path)
    assert cli.main(["stats", "--today", "2026-08-20", "--top", "5"]) == 0
    text = capsys.readouterr().out
    assert "flake statistics as of 2026-08-20" in text
    assert HEALTH in text
    assert "bucket test" in text
    assert "bucket designed" in text

    assert cli.main(["stats", "--today", "2026-08-20", "--json", "--top", "0"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["version"] == 1
    assert body["runs"] == 8
    assert body["prior"]["mean"] == pytest.approx(0.01)
    names = [row["name"] for row in body["signatures"]]
    assert HEALTH in names

    assert cli.main(["stats", "--today", "2026-08-20", "--csv", "-o", "-"]) == 0
    csv_text = capsys.readouterr().out
    assert csv_text.startswith("kind,name,")
    assert "signature" in csv_text
    assert "job" in csv_text


def test_stats_does_not_read_the_clock_when_today_is_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _corpus(tmp_path)
    import flaketriage.commands.stats as stats_cmd

    def boom() -> date:
        raise AssertionError("clock")

    monkeypatch.setattr(stats_cmd, "utc_today", boom)
    assert cli.main(["stats", "--today", "2026-08-20", "--top", "1"]) == 0
    assert "2026-08-20" in capsys.readouterr().out

    monkeypatch.setattr(stats_cmd, "utc_today", lambda: date(2026, 8, 20))
    assert cli.main(["stats", "--top", "1"]) == 0
    assert "as of 2026-08-20" in capsys.readouterr().out


def test_stats_changes_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _corpus(tmp_path)
    assert (
        cli.main(["stats", "changes", HEALTH, "--today", "2026-08-20", "--kind", "signature"]) == 0
    )
    text = capsys.readouterr().out
    assert "changes for signature" in text
    assert HEALTH in text

    assert (
        cli.main(["stats", "compare", HEALTH, "--split", "2026-08-08", "--today", "2026-08-20"])
        == 0
    )
    compared = capsys.readouterr().out
    assert "call:" in compared
    assert "Fisher exact" in compared

    assert (
        cli.main(
            ["stats", "compare", HEALTH, "--split", "2026-08-08", "--today", "2026-08-20", "--json"]
        )
        == 0
    )
    body = json.loads(capsys.readouterr().out)
    assert body["name"] == HEALTH
    assert "fisher" in body
    assert body["call"] in {"reduced", "increased", "not-significant"}


def test_stats_writes_a_file_and_rejects_a_bad_duration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corpus(tmp_path)
    out = tmp_path / "rates.json"
    assert (
        cli.main(
            [
                "stats",
                "--today",
                "2026-08-20",
                "--json",
                "--with-changes",
                "--job-minutes",
                "linux=20",
                "--by",
                "score",
                "-o",
                str(out),
            ]
        )
        == 0
    )
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["duration"]["per_job"]["linux"] == 20
    assert "changes" in body
    assert cli.main(["stats", "--today", "2026-08-20", "--job-minutes", "linux"]) == 2
    assert "name=minutes" in capsys.readouterr().err
    assert cli.main(["stats", "changes", "--today", "2026-08-20", "--csv"]) == 2
    assert "CSV" in capsys.readouterr().err
    assert cli.main(["stats", "changes", "--today", "2026-08-20", "--method", "cusum"]) == 0
    scanned = capsys.readouterr().out
    assert "changes for" in scanned or scanned == "no change point\n"
    directory = tmp_path / "a-dir"
    directory.mkdir()
    assert cli.main(["stats", "--today", "2026-08-20", "-o", str(directory)]) == 1


def test_stats_rejects_bad_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _corpus(tmp_path)
    assert cli.main(["stats", "--today", "yesterday"]) == 2
    assert cli.main(["stats", "--json", "--csv", "--today", "2026-08-20"]) == 2
    err = capsys.readouterr().err
    assert "stats:" in err
    assert cli.main(["stats", "compare", HEALTH, "--today", "2026-08-20"]) == 2
    assert cli.main(["stats", "changes", "not a signature", "--today", "2026-08-20"]) == 2
    assert "no signature" in capsys.readouterr().err


def test_stats_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["stats", "-h"]) == 0
    text = capsys.readouterr().out
    assert "Wilson" in text
    assert cli.main(["stats", "changes", "-h"]) == 0
    assert "CUSUM" in capsys.readouterr().out


def test_report_stats_appends_without_changing_the_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corpus(tmp_path)
    # The golden renderer is the one-argument call. An appendix is opt-in.
    model = build_report(
        {
            "repo": "acme/widgets",
            "workflow": "ci.yml",
            "runs": {"1": {"attempts": 1, "created": "2026-08-01"}},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": "2",
                    "job": "linux",
                    "date": "2026-08-01",
                    "sig": HEALTH,
                    "oracle": "rerun",
                }
            ],
        },
        [],
        TODAY,
    )
    plain = render_markdown(model)
    assert render_markdown(model, None) == plain
    assert "flake rates" not in plain
    with_section = render_markdown(model, "## flake rates\n\nhello\n")
    assert plain.strip() in with_section
    assert "hello" in with_section
    data = json.loads(render_json(model))
    assert "statistics" not in data
    enriched = json.loads(render_json(model, {"runs": 1}))
    assert enriched["statistics"] == {"runs": 1}
    assert (
        cli.main(
            [
                "--data-dir",
                str(tmp_path),
                "report",
                "--no-issues",
                "--stats",
                "--today",
                TODAY.isoformat(),
            ]
        )
        == 0
    )
    written = (tmp_path / "reports" / "known-flakes.md").read_text(encoding="utf-8")
    assert "## flake rates" in written
    payload = json.loads((tmp_path / "reports" / "known-flakes.json").read_text(encoding="utf-8"))
    assert payload["statistics"]["runs"] == 8
    assert any(row["name"] == HEALTH for row in payload["statistics"]["signatures"])


def test_trend_stats_adds_a_fisher_test(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _corpus(tmp_path)
    assert cli.main(["trend", "--today", "2026-08-20", "--stats"]) == 0
    text = capsys.readouterr().out
    assert "trends as of 2026-08-20" in text
    assert "Fisher exact" in text
    assert HEALTH in text
    assert cli.main(["trend", "--today", "2026-08-20", "--stats", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert "statistics" in body
    assert body["counts"]
    rows = trend_rows(
        {
            "runs": {"1": {"attempts": 1, "created": "2026-08-20"}},
            "flakes": [],
        },
        today=TODAY,
        signatures=["missing"],
        recent_start=date(2026, 8, 14),
        recent_end=TODAY,
        prior_start=date(2026, 8, 7),
        prior_end=date(2026, 8, 13),
    )
    assert rows[0]["significant"] is False


def test_quarantine_stats_and_conservative(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Five flakes in 1000 runs clears 0.005 on the point rate and misses it
    # on the Wilson lower bound. Twenty in 100 clears both.
    flakes = []
    runs = {str(i): {"attempts": 1, "created": "2026-08-20"} for i in range(1000)}
    for i in range(5):
        flakes.append(
            {
                "run_id": str(i),
                "job_id": str(i),
                "job": "linux",
                "date": "2026-08-20",
                "sig": "rare " + HEALTH,
            }
        )
    for i in range(20):
        flakes.append(
            {
                "run_id": str(100 + i),
                "job_id": str(100 + i),
                "job": "linux",
                "date": "2026-08-20",
                "sig": HEALTH,
            }
        )
    save_state(
        {"schema": 2, "repo": "acme/widgets", "workflow": "ci.yml", "runs": runs, "flakes": flakes}
    )
    out = tmp_path / "quarantine.toml"
    assert (
        cli.main(
            [
                "quarantine",
                "--no-issues",
                "--today",
                "2026-08-20",
                "--stats",
                "--minutes",
                "10",
                "--no-retry",
                "-o",
                str(out),
            ]
        )
        == 0
    )
    text = out.read_text(encoding="utf-8")
    assert "rate_low" in text
    assert "wasted_minutes" in text
    assert HEALTH in text
    forced = tmp_path / "strict.toml"
    assert (
        cli.main(
            [
                "quarantine",
                "--no-issues",
                "--today",
                "2026-08-20",
                "--conservative",
                "--rank",
                "waste",
                "-o",
                str(forced),
            ]
        )
        == 0
    )
    strict = forced.read_text(encoding="utf-8")
    assert "rare " not in strict
    assert HEALTH in strict
    assert "Wilson lower bound" in strict
    assert cli.main(["quarantine", "check", str(forced), "--today", "2026-08-20", "--stats"]) == 0
    checked = capsys.readouterr().out
    assert "current rates as of 2026-08-20" in checked
    assert "wilson" in checked


def test_report_bundle_and_annotate_round_trip_fields() -> None:
    state = {
        "runs": {"1": {"attempts": 1, "created": "2026-08-20"}},
        "flakes": [
            {
                "run_id": "1",
                "job_id": "2",
                "job": "linux",
                "date": "2026-08-20",
                "sig": HEALTH,
            }
        ],
    }
    markdown, payload = report_bundle(state, TODAY)
    assert "## flake rates" in markdown
    assert payload["signatures"][0]["name"] == HEALTH
    from flaketriage.quarantine import Document, Entry

    document = Document(
        version=1,
        generated=TODAY,
        window_start=TODAY,
        window_end=TODAY,
        runs=1,
        min_count=1,
        min_rate=0.5,
        ttl_days=14,
        quiet_days=21,
        limit=20,
        buckets=("test",),
        entries=(
            Entry(
                signature=HEALTH,
                expires=date(2026, 9, 3),
                reason="kept",
                bucket="test",
                count=1,
                rate=1.0,
                first_seen=TODAY,
                last_seen=TODAY,
                jobs=("linux",),
            ),
        ),
    )
    updated = annotate_quarantine(
        document,
        state,
        today=TODAY,
        conservative=False,
        rank="score",
        limit=20,
    )
    assert updated.entries[0].rate_low is not None
    assert updated.entries[0].wasted_minutes == pytest.approx(30.0)
    with pytest.raises(StatsError):
        annotate_quarantine(document, state, today=TODAY, conservative=False, rank="nope", limit=1)


def test_library_functions_do_not_read_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("clock")

    import datetime as datetime_module

    monkeypatch.setattr(
        datetime_module,
        "datetime",
        type(
            "Boom",
            (),
            {"now": staticmethod(boom), "fromisoformat": datetime_module.datetime.fromisoformat},
        ),
    )
    found_rows = trend_rows(
        {"runs": {}, "flakes": []},
        today=TODAY,
        signatures=[],
        recent_start=date(2026, 8, 14),
        recent_end=TODAY,
        prior_start=date(2026, 8, 7),
        prior_end=date(2026, 8, 13),
    )
    assert found_rows == []


def test_bad_corpus_is_an_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "corpus.json").write_text("{", encoding="utf-8")
    assert cli.main(["--data-dir", str(tmp_path), "stats", "--today", "2026-08-20"]) == 2
    assert "stats:" in capsys.readouterr().err
