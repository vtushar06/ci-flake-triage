"""Deterministic trend tests. Each corpus is built in the test."""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import subprocess
import sys
import types
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from flaketriage.commands.trend import main, register, run
from flaketriage.trend import (
    GONE_QUIET,
    NEW,
    RISING,
    STEADY,
    SignatureTrend,
    Thresholds,
    Window,
    parse_today,
    render_json,
    render_text,
    rolling_windows,
    to_dict,
    trends,
    utc_today,
)

TODAY = datetime.date(2026, 8, 20)


def on(offset: int) -> str:
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


def flakes(sig: str, *offsets: int) -> list[dict[str, str]]:
    return [{"sig": sig, "date": on(offset)} for offset in offsets]


def one(sig: str, *offsets: int) -> dict[str, list[dict[str, str]]]:
    return {"flakes": flakes(sig, *offsets)}


def only(state: dict[str, Any], **kwargs: Any) -> SignatureTrend | None:
    report = trends(state, TODAY, **kwargs)
    if not report.signatures:
        return None
    assert len(report.signatures) == 1
    return report.signatures[0]


def install_store(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> list[int]:
    calls: list[int] = []

    def load_state() -> dict[str, Any]:
        calls.append(1)
        return state

    module = types.ModuleType("flaketriage.store")
    module.load_state = load_state  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "flaketriage.store", module)
    return calls


def test_windows_are_trailing_days_and_contiguous() -> None:
    windows = rolling_windows(TODAY, 7, 4)
    # 2026-08-20 is a Thursday. A calendar week would start on Monday the 17th.
    assert windows[-1] == Window(datetime.date(2026, 8, 14), TODAY)
    assert windows[-1].start != datetime.date(2026, 8, 17)
    assert [window.start.isoformat() for window in windows] == [
        "2026-07-24",
        "2026-07-31",
        "2026-08-07",
        "2026-08-14",
    ]
    for older, newer in pairwise(windows):
        assert newer.start - older.end == datetime.timedelta(days=1)
        assert (older.end - older.start).days + 1 == 7


def test_leap_day_counts_in_the_window_that_covers_it() -> None:
    today = datetime.date(2028, 3, 1)
    state = {"flakes": [{"sig": "s", "date": "2028-02-29"}]}
    report = trends(state, today, history=2)
    assert report.recent_window == Window(datetime.date(2028, 2, 24), today)
    row = report.signatures[0]
    assert row.recent == 1
    assert row.status == NEW


def test_year_boundary_is_just_another_date() -> None:
    today = datetime.date(2027, 1, 2)
    state = {"flakes": [{"sig": "s", "date": "2026-12-31"}]}
    row = trends(state, today, history=2).signatures[0]
    assert row.recent == 1
    assert row.status == NEW
    assert rolling_windows(today, 7, 2)[-1].covers(datetime.date(2026, 12, 31))


def test_window_edges_are_inclusive_and_do_not_overlap() -> None:
    state = {
        "flakes": [
            {"sig": "edge", "date": "2026-08-14"},
            {"sig": "edge", "date": "2026-08-13"},
            {"sig": "edge", "date": "2026-08-07"},
            {"sig": "edge", "date": "2026-08-06"},
        ]
    }
    row = only(state)
    assert row is not None
    assert row.recent == 1
    assert row.prior == 2
    assert row.weeks == (0, 1, 2, 1)
    assert row.status == STEADY


def test_one_day_windows() -> None:
    row = only(one("s", 0, -1), window_days=1, history=2)
    assert row is not None
    assert row.recent == 1
    assert row.prior == 1
    assert row.weeks == (1, 1)
    assert row.status == STEADY


@pytest.mark.parametrize(
    ("offsets", "expected"),
    [
        ((0,), NEW),
        ((0, -1), NEW),
        ((-6,), NEW),
        ((-7, -7), GONE_QUIET),
        ((-13, -13), GONE_QUIET),
        ((-7,), None),
        ((-14, -14), None),
        ((-10, -9, -3, -2, -1, 0), RISING),
        ((-10, -10, -10, 0, 0, 0, 0, 0, 0), RISING),
        ((-10, -10, -1, -1, -1), STEADY),
        ((-10, -10, -10, -10, 0, 0, 0, 0), STEADY),
        ((-10, -10, -10, -10, -10, -10, -10, -10, 0, 0, 0), STEADY),
        ((-21, 0, -1, -2), RISING),
        ((-21, 0, -1), STEADY),
    ],
)
def test_status(offsets: tuple[int, ...], expected: str | None) -> None:
    row = only(one("s", *offsets))
    got = None if row is None else row.status
    assert got == expected


def test_rising_weeks_include_older_history_but_class_uses_the_last_two() -> None:
    row = only(one("s", -21, -10, -9, -3, -2, -1, 0))
    assert row is not None
    assert row.status == RISING
    assert row.weeks == (1, 0, 2, 4)
    assert row.prior == 2
    assert row.recent == 4
    assert row.total == 7
    assert row.first_seen.isoformat() == "2026-07-30"
    assert row.last_seen.isoformat() == "2026-08-20"


def test_same_day_records_count_separately() -> None:
    state = {"flakes": [{"sig": "s", "date": on(0)}, {"sig": "s", "date": on(0)}]}
    row = only(state)
    assert row is not None
    assert row.recent == 2
    assert row.total == 2


def test_new_below_min_is_omitted() -> None:
    assert only(one("s", 0), thresholds=Thresholds(new_min=2)) is None


def test_single_prior_hit_is_quiet_only_when_the_gate_says_so() -> None:
    assert only(one("s", -7)) is None
    row = only(one("s", -7), thresholds=Thresholds(quiet_min=1))
    assert row is not None
    assert row.status == GONE_QUIET


def test_ratio_boundary() -> None:
    gates = Thresholds(rise_ratio=1.5, rise_min=1)
    rising = only(one("s", *([-10] * 4 + [0] * 6)), thresholds=gates)
    under = only(one("s", *([-10] * 4 + [0] * 5)), thresholds=gates)
    assert rising is not None and rising.status == RISING
    assert under is not None and under.status == STEADY


def test_integer_ratio_is_stored_as_float() -> None:
    gates = Thresholds(rise_ratio=2)
    assert gates.rise_ratio == 2.0
    assert isinstance(gates.rise_ratio, float)


def test_last_weeks_debut_that_stopped_is_gone_quiet() -> None:
    row = only(one("s", -10, -9))
    assert row is not None
    assert row.status == GONE_QUIET
    assert row.recent == 0
    assert row.prior == 2


def test_both_oracles_count_as_occurrences() -> None:
    state = {
        "flakes": [
            {"sig": "s", "date": on(0), "oracle": "rerun"},
            {"sig": "s", "date": on(-1), "oracle": "corroborated"},
        ]
    }
    row = only(state)
    assert row is not None
    assert row.status == NEW
    assert row.recent == 2


def test_padded_date_counts_and_blank_lines_do_not() -> None:
    state = {
        "flakes": [
            {"sig": "s", "date": " 2026-08-20 "},
            {"sig": "\n", "date": on(0)},
            {"sig": "a\tb", "date": on(0)},
        ]
    }
    report = trends(state, TODAY)
    assert report.ignored.no_signature == 1
    counted = {row.signature: row.recent for row in report.signatures}
    assert counted == {"s": 1, "a b": 1}


def test_gone_quiet_is_not_reported_again_the_following_week() -> None:
    # Two hits on Aug 6, which is the window before the prior week when
    # today is Aug 20. It already went quiet. It should not nag again.
    assert only({"flakes": [{"sig": "s", "date": "2026-08-06"}] * 2}) is None


def test_internal_double_space_does_not_merge_signatures() -> None:
    state = {
        "flakes": [
            {"sig": "a  b", "date": on(0)},
            {"sig": "a b", "date": on(0)},
            {"sig": "a\nb", "date": on(-1)},
        ]
    }
    rows = trends(state, TODAY).signatures
    assert [row.signature for row in rows] == ["a b", "a  b"]
    assert rows[0].recent == 2
    assert rows[1].recent == 1


def test_future_dates_do_not_enter_the_latest_window() -> None:
    state = {"flakes": [{"sig": "s", "date": on(0)}, {"sig": "s", "date": on(1)}]}
    row = only(state)
    assert row is not None
    assert row.recent == 1
    assert row.total == 2
    assert row.last_seen == TODAY + datetime.timedelta(days=1)
    assert row.status == NEW
    assert only(one("s", 1)) is None


def test_bad_records_are_counted_and_the_rest_still_classify() -> None:
    state: dict[str, Any] = {
        "flakes": [
            "nope",
            {"sig": 3, "date": on(0)},
            {"sig": "   ", "date": on(0)},
            {"sig": "", "date": on(0)},
            {"date": on(0)},
            {"sig": "s", "date": "yesterday"},
            {"sig": "s", "date": "2026-08-20 ish"},
            {"sig": "s", "date": "2026-02-31"},
            {"sig": "s", "date": 20260820},
            {"sig": "s", "date": on(0)},
            {"sig": "s", "date": "2026-08-20T23:00:00Z"},
            {"sig": "s", "date": datetime.date(2026, 8, 19)},
            {
                "sig": "s",
                "date": datetime.datetime(2026, 8, 18, 12, 0, tzinfo=datetime.UTC),
            },
        ]
    }
    report = trends(state, TODAY)
    assert report.ignored.no_signature == 3
    assert report.ignored.bad_record == 2
    assert report.ignored.bad_date == 4
    row = report.signatures[0]
    assert row.signature == "s"
    assert row.recent == 4
    assert row.status == NEW
    text = render_text(report)
    assert "ignored  no-signature 3, bad-date 4, bad-record 2" in text


def test_input_state_is_not_mutated() -> None:
    state = one("s", 0, -10)
    original = copy.deepcopy(state)
    first = trends(state, TODAY)
    second = trends(state, TODAY)
    assert state == original
    assert first == second


def test_missing_flakes_is_an_empty_report() -> None:
    for state in ({}, {"flakes": None}, {"flakes": []}):
        text = render_text(trends(state, TODAY))
        assert "no signatures in this window" in text
        assert "ignored" not in text
        assert "new 0  rising 0  gone-quiet 0  steady 0" in text


def test_corrupt_state_is_rejected() -> None:
    with pytest.raises(TypeError, match="flakes"):
        trends({"flakes": "nope"}, TODAY)
    with pytest.raises(TypeError, match="mapping"):
        trends([], TODAY)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Thresholds"):
        trends(one("s", 0), TODAY, thresholds="no")  # type: ignore[arg-type]


def test_sort_is_status_then_count_then_name() -> None:
    state = {
        "flakes": [
            *([{"sig": "steady", "date": on(0)}] * 10),
            *([{"sig": "steady", "date": on(-10)}] * 10),
            *flakes("rise", *([-10] * 2 + [0] * 4)),
            {"sig": "b", "date": on(0)},
            {"sig": "a", "date": on(0)},
            {"sig": "a", "date": on(-1)},
            {"sig": "c", "date": on(0)},
            {"sig": "c", "date": on(-1)},
        ]
    }
    rows = trends(state, TODAY).signatures
    assert [row.status for row in rows] == [NEW, NEW, NEW, RISING, STEADY]
    assert [row.signature for row in rows[:3]] == ["a", "c", "b"]


def test_section_order_and_falling_still_shows_the_prior_count() -> None:
    state = {
        "flakes": [
            *flakes("new-sig", 0),
            *flakes("rise-sig", -10, -9, 0, -1, -2, -3),
            *flakes("quiet-sig", -10, -9),
            *flakes("steady-sig", -10, -9, -8, 0, -1, -2),
            *flakes("falling", *([-10] * 4 + [0])),
        ]
    }
    text = render_text(trends(state, TODAY))
    assert (
        text.index("new (1)")
        < text.index("rising (1)")
        < text.index("gone-quiet (1)")
        < text.index("steady (2)")
    )
    assert "[1 prior 4] falling" in text
    assert "rising (" in text
    assert "[4 prior 2] rise-sig" in text
    assert "[0 prior 2] quiet-sig" in text


def test_text_omits_empty_sections() -> None:
    text = render_text(trends(one("alpha", 0), TODAY))
    assert "new (1)" in text
    assert "rising (" not in text
    assert "steady (" not in text
    assert "gone-quiet (" not in text


def test_history_can_be_shortened() -> None:
    report = trends(one("s", 0), TODAY, history=2)
    assert len(report.windows) == 2
    assert report.signatures[0].weeks == (0, 1)


def test_alpha_text_and_json_are_stable() -> None:
    report = trends(one("alpha", 0), TODAY)
    assert render_text(report) == EXPECTED_ALPHA_TEXT
    assert to_dict(report) == EXPECTED_ALPHA
    assert json.loads(render_json(report)) == EXPECTED_ALPHA
    assert render_json(report).endswith("\n")
    payload = json.loads(render_json(report))
    assert list(payload) == [
        "as_of",
        "window_days",
        "history",
        "recent",
        "prior",
        "windows",
        "thresholds",
        "ignored",
        "counts",
        "signatures",
    ]
    assert payload["windows"][-1] == payload["recent"]
    assert payload["windows"][-2] == payload["prior"]


def test_json_keeps_non_ascii_signatures() -> None:
    report = trends({"flakes": [{"sig": "café", "date": on(0)}]}, TODAY)
    rendered = render_json(report)
    assert "café" in rendered
    assert "\\u" not in rendered


def test_custom_ratio_is_printed() -> None:
    report = trends(
        one("s", *([-10] * 4 + [0] * 6)),
        TODAY,
        thresholds=Thresholds(rise_ratio=1.5, rise_min=1),
    )
    assert "rising recent>=1 x1.5" in render_text(report)


@pytest.mark.parametrize(
    ("kwargs", "exc"),
    [
        ({"new_min": True}, TypeError),
        ({"new_min": 0}, ValueError),
        ({"rise_min": 0}, ValueError),
        ({"quiet_min": -1}, ValueError),
        ({"rise_ratio": 0}, ValueError),
        ({"rise_ratio": -2.0}, ValueError),
        ({"rise_ratio": float("nan")}, ValueError),
        ({"rise_ratio": float("inf")}, ValueError),
        ({"rise_ratio": True}, TypeError),
        ({"new_min": 1.5}, TypeError),
    ],
)
def test_thresholds_reject_bad_values(kwargs: dict[str, Any], exc: type[Exception]) -> None:
    with pytest.raises(exc):
        Thresholds(**kwargs)


def test_window_rules_reject_bad_values() -> None:
    with pytest.raises(ValueError, match="window"):
        rolling_windows(TODAY, 0, 4)
    with pytest.raises(ValueError, match="history"):
        rolling_windows(TODAY, 7, 1)
    with pytest.raises(TypeError, match="today"):
        rolling_windows(datetime.datetime(2026, 8, 20, 0, 0), 7, 2)


def test_parse_today() -> None:
    assert parse_today("2026-08-20") == TODAY
    with pytest.raises(ValueError):
        parse_today("2026-08-20T00:00:00")
    with pytest.raises(ValueError):
        parse_today("2026-02-31")
    with pytest.raises(ValueError):
        parse_today("08-20-2026")


def test_utc_today_is_the_utc_calendar_day() -> None:
    assert utc_today() == datetime.datetime.now(datetime.UTC).date()


def test_parse_today_none_uses_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("flaketriage.trend.utc_today", lambda: TODAY)
    assert parse_today(None) == TODAY


def test_register_and_run_round_trip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_store(monkeypatch, one("alpha", 0))
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    register(subparsers)
    args = parser.parse_args(["trend", "--today", "2026-08-20", "--json"])
    assert args.func is run
    assert args.func(args) == 0
    assert json.loads(capsys.readouterr().out) == EXPECTED_ALPHA


def test_cli_json_and_default_today(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("flaketriage.trend.utc_today", lambda: TODAY)
    install_store(monkeypatch, one("alpha", 0))
    assert main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == EXPECTED_ALPHA


def test_cli_quiet_min_changes_the_class(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_store(monkeypatch, {"flakes": [{"sig": "s", "date": "2026-08-13"}]})
    assert main(["--today", "2026-08-20", "--json", "--quiet-min", "1"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["signatures"][0]["status"] == GONE_QUIET
    assert payload["thresholds"]["quiet_min"] == 1


def test_cli_bad_window_does_not_load_the_corpus(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = install_store(monkeypatch, one("alpha", 0))
    assert main(["--today", "2026-08-20", "--window", "0"]) == 2
    assert calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "window" in captured.err


def test_cli_text_matches_the_library(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_store(monkeypatch, one("alpha", 0))
    assert main(["--today", "2026-08-20"]) == 0
    assert capsys.readouterr().out == EXPECTED_ALPHA_TEXT


def test_cli_rejects_a_nan_ratio_before_loading(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = install_store(monkeypatch, one("alpha", 0))
    assert main(["--today", "2026-08-20", "--rise-ratio", "nan"]) == 2
    assert calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "rise_ratio" in captured.err


def test_cli_reads_the_workspace_corpus(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from flaketriage.cli import main as cli_main
    from flaketriage.store import save_state

    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "1",
                    "job_id": 1,
                    "job": "sys",
                    "date": "2026-08-20",
                    "sig": "alpha",
                }
            ],
        }
    )
    assert cli_main(["trend", "--today", "2026-08-20", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["signatures"] == EXPECTED_ALPHA["signatures"]
    assert payload["counts"]["new"] == 1


def test_top_level_help_lists_trend(capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage.cli import main as cli_main

    assert cli_main(["-h"]) == 0
    assert "trend" in capsys.readouterr().out
    assert cli_main(["trend", "-h"]) == 0
    assert "gone-quiet" in capsys.readouterr().out


def test_cli_window_flag_is_applied(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_store(
        monkeypatch,
        {"flakes": [{"sig": "s", "date": "2026-08-20"}, {"sig": "s", "date": "2026-08-19"}]},
    )
    assert main(["--today", "2026-08-20", "--json", "--window", "1", "--history", "2"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["window_days"] == 1
    assert payload["history"] == 2
    assert payload["signatures"][0]["recent"] == 1
    assert payload["signatures"][0]["prior"] == 1
    assert payload["signatures"][0]["status"] == STEADY


def test_cli_bad_today_and_corrupt_corpus(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = install_store(monkeypatch, {"flakes": "nope"})
    assert main(["--today", "20-08-2026"]) == 2
    assert calls == []
    assert main(["--today", "2026-08-20"]) == 2
    assert calls == [1]
    err = capsys.readouterr().err
    assert "YYYY-MM-DD" in err
    assert "flakes" in err


def test_cli_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--window", "no"])
    assert exc.value.code == 2


def test_help_mentions_the_rules(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["-h"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "UTC" in out
    assert "gone-quiet" in out
    assert "does not call GitHub" in out


def test_command_import_does_not_touch_store_or_github() -> None:
    root = Path(__file__).resolve().parents[1]
    script = (
        "import sys\n"
        "import flaketriage.commands.trend\n"
        "assert 'flaketriage.store' not in sys.modules\n"
        "assert 'flaketriage.gh' not in sys.modules\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    subprocess.run([sys.executable, "-c", script], cwd=root, env=env, check=True)


EXPECTED_ALPHA_TEXT = """\
trends as of 2026-08-20
recent 2026-08-14..2026-08-20 (7d)
prior  2026-08-07..2026-08-13 (7d)
thresholds  new>=1  rising recent>=3 x2  quiet prior>=2
new 1  rising 0  gone-quiet 0  steady 0

new (1)
  [1] alpha
      2026-08-20 .. 2026-08-20  weeks 0 0 0 1
"""

EXPECTED_ALPHA: dict[str, Any] = {
    "as_of": "2026-08-20",
    "window_days": 7,
    "history": 4,
    "recent": {"start": "2026-08-14", "end": "2026-08-20"},
    "prior": {"start": "2026-08-07", "end": "2026-08-13"},
    "windows": [
        {"start": "2026-07-24", "end": "2026-07-30"},
        {"start": "2026-07-31", "end": "2026-08-06"},
        {"start": "2026-08-07", "end": "2026-08-13"},
        {"start": "2026-08-14", "end": "2026-08-20"},
    ],
    "thresholds": {"new_min": 1, "rise_ratio": 2.0, "rise_min": 3, "quiet_min": 2},
    "ignored": {"no_signature": 0, "bad_date": 0, "bad_record": 0},
    "counts": {"new": 1, "rising": 0, "gone-quiet": 0, "steady": 0},
    "signatures": [
        {
            "signature": "alpha",
            "status": "new",
            "recent": 1,
            "prior": 0,
            "weeks": [0, 0, 0, 1],
            "total": 1,
            "first_seen": "2026-08-20",
            "last_seen": "2026-08-20",
        }
    ],
}
