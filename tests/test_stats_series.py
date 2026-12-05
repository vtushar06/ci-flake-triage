"""Corpus counting, change points, waste, and the rendered estimates."""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta

import pytest
from flaketriage.stats.analysis import analyze, compare_group, detect_changes, rank_estimates
from flaketriage.stats.changepoint import (
    BinsegConfig,
    CusumConfig,
    binary_segmentation,
    bocpd,
    consensus,
    cusum,
)
from flaketriage.stats.errors import StatsError
from flaketriage.stats.render import (
    render_changes,
    render_comparison,
    render_csv,
    render_json,
    render_text,
)
from flaketriage.stats.series import DayCount, clean_label, daily_rate_summary, parse_day, prepare
from flaketriage.stats.waste import DurationModel, wasted_minutes

TODAY = date(2026, 8, 20)


def _days(spec: list[tuple[int, int]], start: date = date(2026, 1, 1)) -> list[DayCount]:
    return [
        DayCount(start + timedelta(days=i), trials, events)
        for i, (events, trials) in enumerate(spec)
    ]


def _state(runs: dict[str, str], flakes: list[dict[str, object]]) -> dict[str, object]:
    return {
        "repo": "acme/widgets",
        "workflow": "ci.yml",
        "runs": {key: {"attempts": 1, "created": day} for key, day in runs.items()},
        "flakes": flakes,
    }


def _flake(
    run: str, day: str, signature: str, job: str = "linux", raw: str = ""
) -> dict[str, object]:
    return {
        "run_id": run,
        "job_id": run + "j",
        "job": job,
        "date": day,
        "sig": signature,
        "raw": raw,
    }


def test_day_count_rejects_more_events_than_trials() -> None:
    with pytest.raises(StatsError):
        DayCount(TODAY, 1, 2)
    with pytest.raises(StatsError):
        DayCount(TODAY, 0, 0)


def test_parse_day_accepts_a_timestamp_and_rejects_junk() -> None:
    assert parse_day("2026-08-20") == TODAY
    assert parse_day("2026-08-20T15:04:05Z") == TODAY
    assert parse_day("2026-08-20 extra") == TODAY
    assert parse_day("2026-08-20xyz") is None
    assert parse_day("not-a-date") is None
    assert parse_day(None) is None
    assert clean_label("  a\tb\n") == "a b"


def test_a_run_is_one_trial_and_two_flakes_on_it_are_one_event() -> None:
    runs = {"1": "2026-08-01", "2": "2026-08-01", "3": "2026-08-02"}
    flakes = [
        _flake("1", "2026-08-01", "alpha", "linux"),
        _flake("1", "2026-08-01", "alpha", "linux"),
        _flake("3", "2026-08-02", "beta", "win"),
    ]
    calendar = prepare(_state(runs, flakes), today=date(2026, 8, 2))
    assert calendar.trials == 3
    alpha = next(group for group in calendar.signatures if group.name == "alpha")
    assert alpha.events == 1
    assert alpha.trials == 3
    assert len(alpha.occurrences) == 2
    assert alpha.days[0].events == 1
    assert alpha.days[0].trials == 2
    assert alpha.days[1].events == 0
    beta = next(group for group in calendar.signatures if group.name == "beta")
    assert beta.events == 1
    assert beta.jobs == ("win",)
    linux = next(group for group in calendar.jobs if group.name == "linux")
    assert linux.events == 1
    assert len(linux.occurrences) == 2


def test_future_runs_unlinked_flakes_and_blank_labels_are_counted() -> None:
    runs = {"1": "2026-08-01", "2": "2026-08-25", "bad": "nope"}
    flakes = [
        _flake("1", "2026-08-01", "alpha"),
        _flake("2", "2026-08-25", "later"),
        _flake("missing", "2026-08-01", "ghost"),
        {"run_id": "1", "job_id": "z", "job": "linux", "date": "2026-08-01", "sig": "  "},
        {"run_id": "1", "job_id": "y", "date": "2026-08-01", "sig": "named"},
        "not-a-record",
    ]
    calendar = prepare(_state(runs, flakes), today=TODAY)
    names = {group.name for group in calendar.signatures}
    assert "later" not in names
    assert "ghost" not in names
    assert "alpha" in names
    assert "named" in names
    assert calendar.trials == 1
    assert calendar.ignored.bad_run == 1
    assert calendar.ignored.unlinked == 1
    assert calendar.ignored.blank_signature == 1
    assert calendar.ignored.blank_job == 1
    assert calendar.ignored.bad_record == 1
    assert calendar.ignored.unusable() == 3


def test_window_flags_and_a_corpus_that_is_not_an_object() -> None:
    runs = {"1": "2026-08-01", "2": "2026-08-10"}
    calendar = prepare(_state(runs, []), today=TODAY, since=date(2026, 8, 10))
    assert calendar.trials == 1
    assert calendar.first_run == date(2026, 8, 10)
    with pytest.raises(StatsError):
        prepare(_state(runs, []), today=TODAY, until=date(2026, 8, 21))
    with pytest.raises(StatsError):
        prepare(_state(runs, []), today=TODAY, since=date(2026, 8, 11), until=date(2026, 8, 1))
    with pytest.raises(StatsError):
        prepare([], today=TODAY)  # type: ignore[arg-type]
    with pytest.raises(StatsError):
        prepare({"runs": [], "flakes": []}, today=TODAY)
    with pytest.raises(StatsError):
        prepare({"runs": {}, "flakes": {}}, today=TODAY)


def test_cusum_stays_quiet_at_the_reference_and_alarms_after_a_jump() -> None:
    quiet = _days([(1, 10)] * 20)
    assert cusum(quiet, CusumConfig(baseline_rate=0.1)).events == ()
    jumped = _days([(0, 20)] * 20 + [(10, 20)] * 8)
    found = cusum(jumped)
    assert [event.direction for event in found.events] == ["increase"]
    assert found.events[0].onset_index >= 20
    assert "decrease detector off" in found.notes[0]
    dropped = _days([(8, 10)] * 15 + [(1, 10)] * 10)
    fall = cusum(dropped, CusumConfig(baseline_rate=0.8))
    assert [event.direction for event in fall.events] == ["decrease"]
    assert fall.events[0].index >= 15


def test_cusum_then_sees_the_fix_and_binary_segmentation_finds_both() -> None:
    spec = [(0, 20)] * 15 + [(10, 20)] * 15 + [(0, 20)] * 15
    series = _days(spec)
    directions = [event.direction for event in cusum(series).events]
    assert directions == ["increase", "decrease"]
    splits = binary_segmentation(series, BinsegConfig(min_points=5, min_trials=20))
    assert [(event.direction, event.index) for event in splits.events] == [
        ("increase", 15),
        ("decrease", 30),
    ]
    flat = binary_segmentation(_days([(1, 20)] * 30))
    assert flat.events == ()
    assert flat.notes
    short = binary_segmentation(_days([(1, 20)] * 4), BinsegConfig(min_points=5))
    assert short.events == ()


def test_bocpd_collapses_onto_a_jump_and_stays_put_on_a_flat_series() -> None:
    series = _days([(0, 20)] * 25 + [(10, 20)] * 15)
    found = bocpd(series)
    assert len(found.events) == 1
    assert found.events[0].direction == "increase"
    assert found.events[0].index == 25
    assert found.regime_start == 25
    assert found.events[0].statistic > 0.5
    assert found.map_run_length[-1] == 14
    flat = bocpd(_days([(1, 20)] * 40))
    assert flat.events == ()
    assert flat.regime_start is None
    assert "start of the window" in flat.notes[0]


def test_consensus_requires_two_methods_and_the_same_direction() -> None:
    series = _days([(0, 20)] * 20 + [(10, 20)] * 10)
    pieces = (
        list(cusum(series).events)
        + list(binary_segmentation(series, BinsegConfig(min_points=5, min_trials=20)).events)
        + list(bocpd(series).events)
    )
    agreed = consensus(pieces, series, tolerance_days=3)
    assert len(agreed) == 1
    assert agreed[0].method == "consensus"
    assert agreed[0].direction == "increase"
    assert "cusum" in agreed[0].detail and "binseg" in agreed[0].detail
    alone = consensus(pieces[:1], series)
    assert alone == ()
    with pytest.raises(StatsError):
        consensus(pieces, series, tolerance_days=-1)


def test_waste_counts_the_retry_and_a_job_override() -> None:
    runs = {str(i): "2026-08-01" for i in range(1, 5)}
    flakes = [
        _flake("1", "2026-08-01", "alpha", "linux"),
        _flake("2", "2026-08-01", "alpha", "win"),
    ]
    model = DurationModel(minutes=15, per_job=(("win", 40),), count_retry=True)
    found = analyze(_state(runs, flakes), today=TODAY, duration=model)
    alpha = found.signatures[0]
    # linux 15*2 + win 40*2.
    assert alpha.wasted_minutes == pytest.approx(110)
    assert alpha.waste_share == pytest.approx(1.0)
    no_retry = DurationModel(minutes=15, count_retry=False)
    assert wasted_minutes(found.signatures and [], no_retry) == 0.0
    with pytest.raises(StatsError):
        DurationModel(minutes=-1)
    with pytest.raises(StatsError):
        DurationModel(per_job=(("", 1.0),))


def test_estimates_rank_by_waste_and_label_the_bucket() -> None:
    runs = {str(i): f"2026-08-{i:02d}" for i in range(1, 11)}
    flakes = [_flake(str(i), f"2026-08-{i:02d}", "not ok alpha", "linux") for i in range(1, 6)]
    flakes.append(_flake("6", "2026-08-06", "make: *** [TARGET] Error 1", "linux"))
    found = analyze(_state(runs, flakes), today=date(2026, 8, 10), min_events=1)
    alpha = next(row for row in found.signatures if row.name == "not ok alpha")
    gate = next(row for row in found.signatures if "TARGET" in row.name)
    assert alpha.bucket == "test"
    assert gate.bucket == "designed"
    assert alpha.events == 5
    assert alpha.trials == 10
    assert alpha.point == pytest.approx(0.5)
    assert alpha.wilson_low < alpha.point < alpha.wilson_high
    assert alpha.credible_low < alpha.posterior_mean < alpha.credible_high
    assert alpha.score > 0
    # Five failures against one, both with the retry, so alpha is the waste rank 1.
    by_waste = rank_estimates(found.signatures, "waste")
    assert by_waste[0].name == "not ok alpha"
    by_rate = rank_estimates(found.signatures, "rate")
    assert {row.name for row in by_rate} == {row.name for row in by_waste}
    with pytest.raises(StatsError):
        rank_estimates(found.signatures, "nope")
    assert daily_rate_summary(()) == (None, None)


def test_compare_calls_a_real_drop_reduced_and_a_tie_not_significant() -> None:
    runs = {str(i): f"2026-07-{i:02d}" for i in range(1, 21)}
    runs.update({str(100 + i): f"2026-08-{i:02d}" for i in range(1, 21)})
    flakes = [_flake(str(i), f"2026-07-{i:02d}", "alpha") for i in range(1, 16)]
    flakes += [_flake(str(100 + i), f"2026-08-{i:02d}", "alpha") for i in range(1, 3)]
    state = _state(runs, flakes)
    dropped = compare_group(state, "alpha", split=date(2026, 8, 1), today=date(2026, 8, 20))
    assert dropped.call == "reduced"
    assert dropped.before_events == 15
    assert dropped.after_events == 2
    assert dropped.test.fisher.pvalue_less < 0.05
    tied = _state(
        {"1": "2026-08-01", "2": "2026-08-02"},
        [_flake("1", "2026-08-01", "alpha")],
    )
    # One side of a split that has no runs is not a result.
    with pytest.raises(StatsError):
        compare_group(tied, "alpha", split=date(2026, 8, 1), today=TODAY)
    with pytest.raises(StatsError):
        compare_group(state, "missing", split=date(2026, 8, 1), today=date(2026, 8, 20))


def test_detect_changes_reports_the_planted_jump_and_the_consensus() -> None:
    runs = {}
    flakes = []
    day = date(2026, 6, 1)
    for index in range(40):
        current = day + timedelta(days=index)
        runs[str(index)] = current.isoformat()
        if index >= 20:
            flakes.append(_flake(str(index), current.isoformat(), "alpha"))
    report = detect_changes(_state(runs, flakes), "alpha", today=day + timedelta(days=39))
    methods = {event.method for event in report.events}
    assert {"cusum", "binseg", "bocpd", "consensus"} <= methods
    increases = [event for event in report.events if event.direction == "increase"]
    assert increases
    assert report.days[20].events == 1
    assert report.daily_median is not None
    text = render_changes(report)
    assert "consensus" in text
    assert "alpha" in text


def test_render_text_json_and_csv_agree_on_the_rows() -> None:
    runs = {str(i): "2026-08-01" for i in range(4)}
    flakes = [_flake("1", "2026-08-01", "a, b", "linux"), _flake("2", "2026-08-01", "plain", "win")]
    found = analyze(_state(runs, flakes), today=TODAY)
    text = render_text(found, top=20)
    assert "flake statistics as of 2026-08-20" in text
    assert "a, b" in text
    assert "ranked by waste" in text
    body = json.loads(render_json(found, top=0))
    assert body["version"] == 1
    assert body["runs"] == 4
    assert {row["name"] for row in body["signatures"]} == {"a, b", "plain"}
    rows = list(csv.DictReader(render_csv(found).splitlines()))
    assert rows[0]["kind"] == "signature"
    assert any(row["name"] == "a, b" for row in rows)
    assert any(row["kind"] == "job" for row in rows)
    truncated = render_text(found, top=1)
    assert "more" in truncated


def test_comparison_text_states_the_call() -> None:
    runs = {str(i): f"2026-08-{i:02d}" for i in range(1, 11)}
    flakes = [_flake(str(i), f"2026-08-{i:02d}", "alpha") for i in range(1, 6)]
    result = compare_group(
        _state(runs, flakes),
        "alpha",
        split=date(2026, 8, 6),
        today=date(2026, 8, 10),
    )
    text = render_comparison(result)
    assert text.startswith("compare signature alpha\n")
    assert "Fisher exact" in text
    assert "call:" in text
    empty = render_changes(
        detect_changes(
            _state({"1": "2026-08-01"}, [_flake("1", "2026-08-01", "alpha")]), "alpha", today=TODAY
        )
    )
    assert "alpha" in empty
