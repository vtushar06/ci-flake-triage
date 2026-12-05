"""Policy load, precedence, rates, clean-run release, and quarantine output."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from flaketriage.policy import (
    PolicyError,
    Tracked,
    adjust_audit,
    evaluate,
    format_json,
    format_text,
    load_policy,
    overridden,
    quarantine_document,
    tracked_from_document,
)
from flaketriage.quarantine import audit, parse_toml, render_toml

TODAY = date(2026, 8, 27)
HEALTH = "not ok |N| podman healthcheck"
STOP = "not ok |N| podman stop - basic test"
MAKE = "make: *** [TARGET] Error 1"
INFRA = "retrieved architecture amd64 does not match arm64"


def _flake(
    signature: str,
    day: str,
    *,
    job: str = "linux",
    run_id: str,
    path: str | None = None,
    oracle: str = "rerun",
) -> dict[str, object]:
    row: dict[str, object] = {
        "sig": signature,
        "date": day,
        "job": job,
        "raw": signature,
        "run_id": run_id,
        "job_id": run_id,
        "oracle": oracle,
    }
    if path is not None:
        row["path"] = path
    return row


def _runs(days: list[str]) -> dict[str, dict[str, object]]:
    return {str(index): {"attempts": 1, "created": day} for index, day in enumerate(days, start=1)}


def _state(
    flakes: list[dict[str, object]],
    runs: dict[str, dict[str, object]],
    *,
    repo: str | None = "acme/widgets",
) -> dict[str, object]:
    return {"repo": repo, "workflow": "ci.yml", "flakes": flakes, "runs": runs}


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _days(count: int, day: str = "2026-08-27") -> list[str]:
    return [day] * count


BASE = """\
version = 1

[defaults]
min_count = 5
min_rate = 0.02
window_runs = 0
window_days = 0
clean_runs = 8
ttl_days = 14
anchor = "horizon"

[owners]
file = "CODEOWNERS"
fallback = ["@unassigned"]

[[rules]]
name = "rate-gate"
action = "quarantine"
when = "rate"

[[rules]]
name = "release-clean"
action = "release"
when = "clean"
"""


def test_rate_above_the_threshold_quarantines_and_an_exact_tie_does_not(tmp_path: Path) -> None:
    policy = load_policy(_write(tmp_path / "policy.toml", BASE))
    hot = [
        _flake(HEALTH, "2026-08-27", run_id=str(index), path="test/system/healthcheck.bats")
        for index in range(1, 4)
    ]
    # 3 flakes / 100 runs = 0.03, which is above 0.02. min_count is 5, so it holds.
    state = _state(hot, _runs(_days(100)))
    held = evaluate(policy, state, today=TODAY)
    assert held.summary()["hold"] == 1
    rate = next(view for view in held.decisions[0].considered if view.name == "rate-gate")
    assert "need above 2.00 per 100 and at least 5 flakes" in rate.why

    enough = [
        _flake(HEALTH, "2026-08-27", run_id=str(index), path="test/system/healthcheck.bats")
        for index in range(1, 6)
    ]
    # 5/100 = 0.05 > 0.02 and count >= 5.
    fired = evaluate(policy, _state(enough, _runs(_days(100))), today=TODAY)
    assert fired.decisions[0].action == "quarantine"
    assert fired.decisions[0].rule == "rate-gate"
    assert "above 2.00 per 100 and at least 5 flakes" in fired.decisions[0].why

    # Exactly the rate is not above it: 2/100 = 0.02, min_count lowered to 2.
    tied = overridden(policy, min_count=2, min_rate=0.02)
    exact = evaluate(
        tied,
        _state(
            [_flake(HEALTH, "2026-08-27", run_id=str(i)) for i in range(1, 3)],
            _runs(_days(100)),
        ),
        today=TODAY,
    )
    assert exact.decisions[0].action == "hold"
    assert exact.actionable() == 0


def test_window_runs_ignores_flakes_outside_the_last_n(tmp_path: Path) -> None:
    text = BASE.replace("window_runs = 0", "window_runs = 10").replace(
        "min_count = 5", "min_count = 2"
    )
    text = text.replace("min_rate = 0.02", "min_rate = 0.1")
    policy = load_policy(_write(tmp_path / "policy.toml", text))
    days = ["2026-08-01"] * 20 + ["2026-08-20"] * 10
    old = [_flake(HEALTH, "2026-08-01", run_id=str(i)) for i in range(1, 6)]
    state = _state(old, _runs(days))
    result = evaluate(policy, state, today=TODAY)
    assert result.decisions[0].action == "hold"
    assert result.decisions[0].count == 0
    assert result.decisions[0].runs == 10

    recent = old + [_flake(HEALTH, "2026-08-20", run_id=str(i)) for i in range(21, 24)]
    fired = evaluate(policy, _state(recent, _runs(days)), today=TODAY)
    assert fired.decisions[0].action == "quarantine"
    assert fired.decisions[0].count == 3
    assert fired.decisions[0].window_start == date(2026, 8, 20)


def test_job_override_beats_a_later_general_release(tmp_path: Path) -> None:
    text = """\
version = 1

[defaults]
min_count = 2
min_rate = 0.0
clean_runs = 1
anchor = "today"
buckets = ["test", "unknown"]

[[rules]]
name = "linux-only"
action = "quarantine"
when = "rate"
jobs = ["linux*"]
min_count = 2
min_rate = 0.0

[[rules]]
name = "release-clean"
action = "release"
when = "clean"
clean_runs = 1
"""
    policy = load_policy(_write(tmp_path / "p.toml", text))
    flakes = [_flake(HEALTH, "2026-08-01", run_id=str(i), job="linux") for i in range(1, 3)]
    flakes += [_flake(HEALTH, "2026-08-01", run_id=str(i), job="windows") for i in range(3, 5)]
    days = ["2026-08-01", "2026-08-01", "2026-08-01", "2026-08-01", "2026-08-10", "2026-08-11"]
    tracked = (Tracked(HEALTH, ("linux", "windows"), "test"),)
    result = evaluate(policy, _state(flakes, _runs(days)), today=TODAY, tracked=tracked)
    by_job = {item.job: item for item in result.decisions}
    # Two clean runs after 2026-08-01, so the general release fires, but the
    # linux rule is more specific and still sees a rate above zero.
    assert by_job["linux"].action == "quarantine"
    assert by_job["linux"].rule == "linux-only"
    assert "release-clean" in by_job["linux"].outranked[0]
    assert by_job["windows"].action == "release"
    assert by_job["windows"].clean_runs == 2


def test_release_requires_the_quarantine_list(tmp_path: Path) -> None:
    text = BASE.replace("min_count = 5", "min_count = 1").replace(
        "min_rate = 0.02", "min_rate = 0.0"
    )
    text = text.replace("clean_runs = 8", "clean_runs = 2").replace(
        'anchor = "horizon"', 'anchor = "today"'
    )
    text = text.replace("window_runs = 0", "window_runs = 1")
    policy = load_policy(_write(tmp_path / "p.toml", text))
    flakes = [_flake(HEALTH, "2026-08-01", run_id="1")]
    runs = _runs(["2026-08-01", "2026-08-02", "2026-08-03"])
    quiet = evaluate(policy, _state(flakes, runs), today=TODAY)
    assert quiet.decisions[0].action == "hold"
    assert any("not on the quarantine list" in view.why for view in quiet.decisions[0].considered)
    listed = evaluate(
        policy,
        _state(flakes, runs),
        today=TODAY,
        tracked=(Tracked(HEALTH, ("linux",), "test"),),
    )
    assert listed.decisions[0].action == "release"
    assert "releases after 2 clean runs" in listed.decisions[0].why


def test_same_day_runs_are_not_clean_and_a_missing_signature_can_release(
    tmp_path: Path,
) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
anchor = "today"
[[rules]]
name = "release-clean"
action = "release"
when = "clean"
clean_runs = 2
buckets = ["test", "unknown", "designed", "infra", "no-log"]
""",
        )
    )
    flakes = [_flake(HEALTH, "2026-08-27", run_id="1")]
    runs = _runs(["2026-08-27", "2026-08-27", "2026-08-28"])
    listed = evaluate(
        policy,
        _state(flakes, runs),
        today=date(2026, 8, 28),
        tracked=(Tracked(HEALTH, ("linux",), "test"),),
    )
    assert listed.decisions[0].clean_runs == 1
    assert listed.decisions[0].action == "hold"

    absent = evaluate(
        policy,
        _state([], _runs(["2026-08-01", "2026-08-02"])),
        today=TODAY,
        tracked=(Tracked(STOP, ("linux",), "test"),),
    )
    assert absent.decisions[0].action == "release"
    assert "not in the corpus" in absent.decisions[0].why


def test_path_rule_and_codeowners(tmp_path: Path) -> None:
    (tmp_path / "CODEOWNERS").write_text(
        "* @global\ndocs/** @docs\ntest/system/** @oncall\n",
        encoding="utf-8",
    )
    policy = load_policy(
        _write(
            tmp_path / "policy.toml",
            """\
version = 1

[defaults]
min_count = 5
min_rate = 0.5
buckets = ["test", "unknown"]

[owners]
file = "CODEOWNERS"
required = true

[[bindings]]
signature = "*healthcheck*"
paths = ["test/system/healthcheck.bats"]

[[rules]]
name = "rate-gate"
action = "quarantine"
when = "rate"

[[rules]]
name = "health-path"
action = "quarantine"
when = "rate"
paths = ["test/system/**"]
min_count = 1
min_rate = 0.0
severity = "critical"
note = "healthcheck blocks the merge queue"
""",
        )
    )
    flakes = [
        _flake(HEALTH, "2026-08-27", run_id="1"),
        _flake(STOP, "2026-08-27", run_id="2", path="test/system/stop.bats"),
    ]
    result = evaluate(policy, _state(flakes, _runs(_days(10))), today=TODAY)
    by_sig = {item.signature: item for item in result.decisions}
    assert by_sig[HEALTH].action == "quarantine"
    assert by_sig[HEALTH].rule == "health-path"
    assert by_sig[HEALTH].severity == "critical"
    assert by_sig[HEALTH].owners == ("@oncall",)
    assert by_sig[HEALTH].paths == ("test/system/healthcheck.bats",)
    assert by_sig[HEALTH].note == "healthcheck blocks the merge queue"
    assert by_sig[STOP].action == "quarantine"
    assert by_sig[STOP].rule == "health-path"
    # The baseline does not fire: one flake is under min_count 5.
    assert any(view.name == "rate-gate" and not view.fired for view in by_sig[STOP].considered)
    text = format_text(result)
    assert "job linux" in text
    assert "@oncall" in text
    assert "healthcheck blocks the merge queue" in text
    payload = format_json(result)
    assert '"action": "quarantine"' in payload
    assert '"severity": "critical"' in payload


def test_designed_is_ignored_and_infra_is_not_in_the_default_buckets(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
[[rules]]
name = "rate-gate"
action = "quarantine"
when = "rate"
[[rules]]
name = "skip-designed"
action = "ignore"
buckets = ["designed", "infra"]
""",
        )
    )
    flakes = [
        _flake(MAKE, "2026-08-27", run_id="1"),
        _flake(INFRA, "2026-08-27", run_id="2"),
        _flake(HEALTH, "2026-08-27", run_id="3"),
    ]
    result = evaluate(policy, _state(flakes, _runs(_days(3))), today=TODAY)
    by_sig = {item.signature: item for item in result.decisions}
    assert by_sig[MAKE].action == "ignore"
    assert by_sig[INFRA].action == "ignore"
    assert by_sig[HEALTH].action == "quarantine"
    assert by_sig[HEALTH].links == ("https://github.com/acme/widgets/actions/runs/3/job/3",)


def test_per_job_counts_do_not_share_a_signature_row_until_suggest(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 3
min_rate = 0.0
ttl_days = 7
[[rules]]
name = "rate-gate"
when = "rate"
""",
        )
    )
    flakes = [_flake(HEALTH, "2026-08-27", run_id=str(i), job="linux") for i in range(1, 4)]
    flakes += [_flake(HEALTH, "2026-08-27", run_id=str(i), job="windows") for i in range(4, 5)]
    state = _state(flakes, _runs(_days(4)))
    result = evaluate(policy, state, today=TODAY)
    by_job = {item.job: item for item in result.decisions}
    assert by_job["linux"].action == "quarantine"
    assert by_job["windows"].action == "hold"
    document = quarantine_document(policy, state, today=TODAY)
    assert document.repo == "acme/widgets"
    assert len(document.entries) == 1
    entry = document.entries[0]
    assert entry.jobs == ("linux",)
    assert entry.count == 3
    assert entry.expires == date(2026, 9, 3)
    assert "rule rate-gate" in entry.reason
    parsed = parse_toml(render_toml(document))
    assert parsed.entries[0].signature == HEALTH
    assert tracked_from_document(parsed)[0].jobs == ("linux",)


def test_horizon_anchor_does_not_follow_today(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
anchor = "horizon"
min_count = 1
min_rate = 0.5
window_days = 0
[[rules]]
name = "rate-gate"
when = "rate"
""",
        )
    )
    flakes = [_flake(HEALTH, "2026-08-01", run_id="1")]
    runs = _runs(["2026-08-01", "2026-08-27"])
    # today mode would include the later empty run and drop the rate to 0.5,
    # which is not above 0.5. Horizon stops on the flake's own day.
    as_horizon = evaluate(policy, _state(flakes, runs), today=date(2026, 9, 1))
    assert as_horizon.anchor == date(2026, 8, 1)
    assert as_horizon.decisions[0].action == "quarantine"
    as_today = evaluate(
        overridden(policy, anchor="today"),
        _state(flakes, runs),
        today=date(2026, 8, 27),
    )
    assert as_today.anchor == date(2026, 8, 27)
    assert as_today.decisions[0].runs == 2
    assert as_today.decisions[0].action == "hold"


def test_validation_collects_field_errors(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "bad.toml",
        "version = 2\n"
        'rule = "nope"\n'
        "[defaults]\n"
        "min_count = true\n"
        "min_rate = 2\n"
        'anchor = "yesterday"\n'
        'buckets = ["nope"]\n'
        "[owners]\n"
        'fallback = ["not-an-owner"]\n'
        'required = "yes"\n'
        "[[rules]]\n"
        'name = "Bad Name"\n'
        'action = "ship"\n'
        'when = "rate"\n'
        "clean_runs = 3\n"
        "jobs = []\n"
        "min_count = 0\n"
        f'note = "{"x" * 501}"\n'
        "[[rules]]\n"
        'name = "rate-gate"\n'
        'action = "quarantine"\n',
    )
    with pytest.raises(PolicyError) as caught:
        load_policy(path)
    text = str(caught.value)
    assert "unsupported policy version 2" in text
    assert "[[rules]]" in text
    assert "min_count is not an integer" in text
    assert "min_rate must be between 0 and 1" in text
    assert "yesterday" in text
    assert "unknown bucket" in text
    assert "not-an-owner" in text
    assert "required is not a boolean" in text
    assert "Bad Name" in text or "short identifier" in text
    assert "ship" in text
    assert "clean_runs is not used" in text
    assert "jobs is empty" in text
    assert "longer than 500" in text


def test_duplicate_names_bad_toml_and_missing_rules(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="repeats"):
        load_policy(
            _write(
                tmp_path / "dup.toml",
                """\
version = 1
[[rules]]
name = "rate-gate"
action = "quarantine"
[[rules]]
name = "rate-gate"
action = "notify"
""",
            )
        )
    with pytest.raises(PolicyError, match="valid TOML|Invalid"):
        load_policy(_write(tmp_path / "nope.toml", "version = [\n"))
    with pytest.raises(PolicyError, match="rules is required"):
        load_policy(_write(tmp_path / "empty.toml", "version = 1\n"))
    with pytest.raises(PolicyError, match="UTF-8"):
        (tmp_path / "bin.toml").write_bytes(b"\xff")
        load_policy(tmp_path / "bin.toml")
    missing = tmp_path / "absent.toml"
    with pytest.raises(PolicyError, match="absent.toml"):
        load_policy(missing)


def test_binding_must_be_scoped_and_paths_must_stay_in_the_tree(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="every subject"):
        load_policy(
            _write(
                tmp_path / "wide.toml",
                """\
version = 1
[[bindings]]
paths = ["test/a.bats"]
[[rules]]
name = "rate-gate"
action = "quarantine"
""",
            )
        )
    with pytest.raises(PolicyError, match="\\.\\."):
        load_policy(
            _write(
                tmp_path / "escape.toml",
                """\
version = 1
[[bindings]]
job = "linux"
paths = ["../secret"]
[[rules]]
name = "rate-gate"
action = "quarantine"
""",
            )
        )


def test_missing_codeowners_is_a_note_unless_required(tmp_path: Path) -> None:
    optional = load_policy(
        _write(
            tmp_path / "opt.toml",
            """\
version = 1
[owners]
file = "no-such-CODEOWNERS"
[[rules]]
name = "rate-gate"
action = "quarantine"
min_count = 1
min_rate = 0.0
""",
        )
    )
    result = evaluate(
        optional,
        _state([_flake(HEALTH, "2026-08-27", run_id="1")], _runs(_days(1))),
        today=TODAY,
    )
    assert result.notes
    assert "not found" in result.notes[0]
    required = load_policy(
        _write(
            tmp_path / "req.toml",
            """\
version = 1
[owners]
file = "no-such-CODEOWNERS"
required = true
[[rules]]
name = "rate-gate"
action = "quarantine"
""",
        )
    )
    with pytest.raises(PolicyError, match="not found"):
        evaluate(required, _state([], _runs(_days(1))), today=TODAY)


def test_quarantine_check_gains_a_release_line(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
clean_runs = 2
anchor = "today"
[[rules]]
name = "rate-gate"
when = "rate"
[[rules]]
name = "release-clean"
when = "clean"
""",
        )
    )
    flakes = [_flake(HEALTH, "2026-08-01", run_id="1")]
    runs = _runs(["2026-08-01", "2026-08-10", "2026-08-11"])
    state = _state(flakes, runs)
    document = quarantine_document(policy, state, today=date(2026, 8, 27))
    # Built while the flake is still on the horizon, so the row exists.
    assert document.entries
    result = audit(document, state, today=date(2026, 8, 27))
    assert result.ok
    adjusted = adjust_audit(
        result,
        evaluate(policy, state, today=date(2026, 8, 27), tracked=tracked_from_document(document)),
    )
    assert not adjusted.ok
    assert adjusted.findings[0].policy
    assert adjusted.findings[0].line.startswith("RELEASE")
    assert "release-clean" in adjusted.findings[0].line


def test_expired_row_is_not_relabelled(tmp_path: Path) -> None:
    policy = load_policy(_write(tmp_path / "p.toml", BASE))
    document = parse_toml(
        f"""\
version = 1
quiet_days = 21
[[entry]]
signature = "{HEALTH}"
expires = 2026-08-01
"""
    )
    state = _state([_flake(HEALTH, "2026-08-27", run_id="1")], _runs(_days(1)))
    result = audit(document, state, today=TODAY)
    adjusted = adjust_audit(result, evaluate(policy, state, today=TODAY))
    assert adjusted.findings[0].expired
    assert not adjusted.findings[0].policy
    assert adjusted.findings[0].line.startswith("EXPIRED")


def test_corrupt_corpus_names_the_flake(tmp_path: Path) -> None:
    policy = load_policy(
        _write(tmp_path / "p.toml", 'version = 1\n[[rules]]\nname = "a"\naction = "quarantine"\n')
    )
    with pytest.raises(PolicyError, match="flake 1"):
        evaluate(policy, {"flakes": ["nope"], "runs": {}}, today=TODAY)
    with pytest.raises(PolicyError, match="bad date"):
        evaluate(
            policy,
            _state([{"sig": HEALTH, "date": "yesterday", "job": "linux"}], {}),
            today=TODAY,
        )
    with pytest.raises(PolicyError, match="not an object"):
        evaluate(policy, ["nope"], today=TODAY)  # type: ignore[arg-type]


def test_empty_corpus_writes_no_list_and_suggest_needs_runs(tmp_path: Path) -> None:
    policy = load_policy(_write(tmp_path / "p.toml", BASE))
    result = evaluate(policy, _state([], {}), today=TODAY)
    assert result.decisions == ()
    assert "no subject" in format_text(result)
    with pytest.raises(PolicyError, match="no dated runs"):
        quarantine_document(policy, _state([], {}), today=TODAY)
    document = quarantine_document(policy, _state([], _runs(_days(3))), today=TODAY)
    assert document.entries == ()
    assert document.runs == 3
    assert document.repo == "acme/widgets"


def test_limit_and_severity_order_the_file(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
limit = 1
severity = "low"
[[rules]]
name = "ordinary"
when = "rate"
signatures = ["*stop*"]
[[rules]]
name = "hot"
when = "rate"
signatures = ["*health*"]
severity = "critical"
""",
        )
    )
    flakes = [
        _flake(STOP, "2026-08-27", run_id="1"),
        _flake(HEALTH, "2026-08-27", run_id="2"),
    ]
    document = quarantine_document(policy, _state(flakes, _runs(_days(2))), today=TODAY)
    assert len(document.entries) == 1
    assert document.entries[0].signature == HEALTH


def test_override_rejects_a_bad_value(tmp_path: Path) -> None:
    policy = load_policy(_write(tmp_path / "p.toml", BASE))
    with pytest.raises(PolicyError, match="min_count"):
        overridden(policy, min_count=0)
    with pytest.raises(PolicyError, match="buckets"):
        overridden(policy, buckets=frozenset())
    assert overridden(policy).defaults.min_count == policy.defaults.min_count
    changed = overridden(policy, min_count=9, buckets=frozenset({"test"}))
    assert changed.defaults.min_count == 9
    assert changed.defaults.buckets == ("test",)
    assert policy.defaults.min_count == 5


def test_orphan_flake_counts_by_date_and_a_known_run_outside_the_window_does_not(
    tmp_path: Path,
) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
window_runs = 1
[[rules]]
name = "rate-gate"
when = "rate"
""",
        )
    )
    runs = _runs(["2026-08-01", "2026-08-27"])
    inside = _flake(HEALTH, "2026-08-27", run_id="2")
    outside = _flake(STOP, "2026-08-01", run_id="1")
    orphan = _flake("not ok |N| podman info", "2026-08-27", run_id="999")
    result = evaluate(policy, _state([inside, outside, orphan], runs), today=TODAY)
    by_sig = {item.signature: item for item in result.decisions}
    assert by_sig[HEALTH].count == 1
    assert by_sig[STOP].count == 0
    assert by_sig["not ok |N| podman info"].count == 1


def test_bad_path_on_a_flake_fails_closed(tmp_path: Path) -> None:
    policy = load_policy(_write(tmp_path / "p.toml", BASE))
    flake = _flake(HEALTH, "2026-08-27", run_id="1", path="../secret")
    with pytest.raises(PolicyError, match="\\.\\."):
        evaluate(policy, _state([flake], _runs(_days(1))), today=TODAY)


def test_issue_link_and_ignore_and_day_window(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
window_days = 2
anchor = "today"
ttl_days = 9
[[rules]]
name = "rate-gate"
when = "rate"
[[rules]]
name = "skip-designed"
action = "ignore"
buckets = ["designed"]
""",
        )
    )
    old = _flake(HEALTH, "2026-08-01", run_id="1")
    fresh = _flake(HEALTH, "2026-08-27", run_id="2")
    designed = _flake(MAKE, "2026-08-27", run_id="3")
    runs = _runs(["2026-08-01", "2026-08-26", "2026-08-27"])
    state = _state([old, fresh, designed], runs)
    result = evaluate(policy, state, today=TODAY)
    by_sig = {item.signature: item for item in result.decisions}
    assert by_sig[HEALTH].count == 1
    assert by_sig[HEALTH].window_start == date(2026, 8, 26)
    assert by_sig[MAKE].action == "ignore"
    issues = [
        {
            "number": 9,
            "title": "podman healthcheck flakes",
            "body": "seen again: not ok |N| podman healthcheck on the builder",
        }
    ]
    document = quarantine_document(policy, state, today=TODAY, issues=issues)
    assert document.entries[0].issue == 9
    assert document.entries[0].issue_url == "https://github.com/acme/widgets/issues/9"
    listed = parse_toml(
        f"""\
version = 1
quiet_days = 30
[[entry]]
signature = "{MAKE}"
expires = 2026-09-01
bucket = "designed"
"""
    )
    checked = audit(listed, state, today=TODAY)
    adjusted = adjust_audit(checked, result)
    assert adjusted.findings[0].line.startswith("IGNORE")
    assert adjusted.findings[0].policy


def test_notify_action_does_not_count_as_actionable(tmp_path: Path) -> None:
    policy = load_policy(
        _write(
            tmp_path / "p.toml",
            """\
version = 1
[defaults]
min_count = 1
min_rate = 0.0
[[rules]]
name = "ping"
action = "notify"
when = "rate"
severity = "high"
""",
        )
    )
    result = evaluate(
        policy,
        _state([_flake(HEALTH, "2026-08-27", run_id="1")], _runs(_days(1))),
        today=TODAY,
    )
    assert result.decisions[0].action == "notify"
    assert result.decisions[0].severity == "high"
    assert result.actionable() == 0
    document = quarantine_document(
        policy, _state([_flake(HEALTH, "2026-08-27", run_id="1")], _runs(_days(1))), today=TODAY
    )
    assert document.entries == ()
