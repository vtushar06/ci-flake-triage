import datetime
from pathlib import Path

from flaketriage.paths import reports_dir
from flaketriage.report import _families, _shown, full_report, weekly
from flaketriage.store import save_state


def test_markdown_injection_is_neutralised() -> None:
    shown = _shown("not ok |N| use `curl` | [x](y) <img>", 200)
    assert "`" not in shown
    for index, char in enumerate(shown):
        if char == "|":
            assert shown[index - 1] == "\\", f"unescaped pipe at {index}: {shown!r}"


def test_similar_sigs_grouped_but_never_merged() -> None:
    sigs = [
        "not ok |N| podman mount - basic test",
        "not ok |N| podman stop - basic test",
        "not ok |N| something else entirely different here",
    ]
    families = _families(sigs)
    assert len(families) == 1
    assert len(families[0]) == 2
    assert sigs[2] not in families[0]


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
    today = datetime.datetime.now(datetime.UTC).date()
    inside = today.isoformat()
    outside = (today - datetime.timedelta(days=30)).isoformat()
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
