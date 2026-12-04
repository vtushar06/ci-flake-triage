"""Quarantine suggestions and the check that retires stale rows."""

from __future__ import annotations

import copy
from datetime import UTC, date, datetime, timedelta
from itertools import count

import pytest
from flaketriage.quarantine import (
    DEFAULT_BUCKETS,
    DEFAULT_LIMIT,
    DEFAULT_MIN_COUNT,
    DEFAULT_MIN_RATE,
    DEFAULT_QUIET_DAYS,
    DEFAULT_TTL_DAYS,
    QuarantineError,
    audit,
    build,
    format_report,
    gone_quiet,
    parse_toml,
    render_toml,
    utc_today,
)

TODAY = date(2026, 8, 27)
HEALTH = "not ok |N| podman healthcheck"
MAKE = "make: *** [TARGET] Error 1"
INFRA = "retrieved architecture amd64 does not match arm64"
UNKNOWN = "connection reset by peer while pulling"


# Each occurrence is its own job. load_state merges flakes that share a
# run id and a job id, so five copies of one id would become one flake
# and fall under the quarantine minimum.
_job_ids = count(1)


def flake(sig, day, job="linux", raw=None):
    job_id = str(next(_job_ids))
    return {
        "sig": sig,
        "date": day,
        "job": job,
        "raw": sig if raw is None else raw,
        "run_id": job_id,
        "job_id": job_id,
    }


def runs_on(day, count, start=0):
    return {str(start + i): {"attempts": 1, "created": day} for i in range(count)}


def corpus(flakes, runs, repo="acme/widgets", workflow="ci.yml"):
    return {"repo": repo, "workflow": workflow, "flakes": flakes, "runs": runs}


def repeat(sig, day, count, job="linux"):
    return [flake(sig, day, job=job) for _ in range(count)]


GOLDEN = """\
# Quarantine list suggested by flaketriage.
# This file does not change any workflow. Copy a row into the project's
# skip list by hand, and remove it when `flaketriage quarantine check`
# reports the row expired or gone quiet.
version = 1
generated = 2026-08-27
repo = "acme/widgets"
workflow = "ci.yml"
window_start = 2026-08-27
window_end = 2026-08-27
runs = 100
min_count = 5
min_rate = 0.005
ttl_days = 14
quiet_days = 21
limit = 20
buckets = ["test", "unknown"]

[[entry]]
id = "not ok |N| podman healthcheck"
signature = "not ok |N| podman healthcheck"
reason = "5 flakes in 100 runs from 2026-08-27 to 2026-08-27 (5.00 per 100 runs); threshold is 5 flakes and 0.50 per 100 runs"
bucket = "test"
count = 5
rate = 0.05
first_seen = 2026-08-27
last_seen = 2026-08-27
expires = 2026-09-10
jobs = ["linux"]
"""


def test_utc_today_is_the_current_utc_date():
    assert utc_today() == datetime.now(UTC).date()


def test_defaults_match_the_documented_policy():
    assert DEFAULT_MIN_COUNT == 5
    assert DEFAULT_MIN_RATE == 0.005
    assert DEFAULT_TTL_DAYS == 14
    assert DEFAULT_QUIET_DAYS == 21
    assert DEFAULT_LIMIT == 20
    assert DEFAULT_BUCKETS == frozenset({"test", "unknown"})


def test_golden_file_and_round_trip():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    doc = build(state, today=TODAY)
    text = render_toml(doc)
    assert text == GOLDEN
    assert render_toml(doc) == text
    parsed = parse_toml(text)
    assert parsed.generated == TODAY
    assert parsed.runs == 100
    assert parsed.window_start == TODAY
    assert parsed.window_end == TODAY
    assert parsed.min_count == 5
    assert parsed.min_rate == pytest.approx(0.005)
    assert parsed.ttl_days == 14
    assert parsed.quiet_days == 21
    assert parsed.limit == 20
    assert parsed.buckets == ("test", "unknown")
    assert parsed.repo == "acme/widgets"
    entry = parsed.entries[0]
    assert entry.signature == HEALTH
    assert entry.count == 5
    assert entry.rate == pytest.approx(0.05)
    assert entry.expires == date(2026, 9, 10)
    assert entry.first_seen == TODAY
    assert entry.last_seen == TODAY
    assert entry.jobs == ("linux",)
    assert entry.bucket == "test"
    assert entry.issue is None
    assert "does not change any workflow" in text


def test_threshold_boundary_is_inclusive():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 1000))
    assert len(build(state, today=TODAY, min_count=5, min_rate=0.005).entries) == 1
    assert build(state, today=TODAY, min_count=6, min_rate=0.005).entries == ()
    assert build(state, today=TODAY, min_count=5, min_rate=0.0051).entries == ()


def test_real_classifier_drops_designed_and_infra():
    flakes = []
    for sig in (HEALTH, MAKE, INFRA, UNKNOWN):
        flakes.extend(repeat(sig, "2026-08-27", 5))
    doc = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY)
    assert [entry.signature for entry in doc.entries] == [UNKNOWN, HEALTH]
    assert [entry.bucket for entry in doc.entries] == ["unknown", "test"]


def test_buckets_flag_can_opt_in_to_designed():
    flakes = repeat(MAKE, "2026-08-27", 5) + repeat(HEALTH, "2026-08-27", 5)
    state = corpus(flakes, runs_on("2026-08-27", 100))
    doc = build(state, today=TODAY, buckets=frozenset({"designed"}))
    assert [entry.signature for entry in doc.entries] == [MAKE]
    assert doc.buckets == ("designed",)


def test_blank_signatures_are_not_candidates():
    flakes = [
        {"sig": None, "date": "2026-08-27", "job": "linux"},
        {"sig": "", "date": "2026-08-27", "job": "linux"},
        {"date": "2026-08-27", "job": "linux"},
    ]
    flakes.extend(repeat(HEALTH, "2026-08-27", 5))
    doc = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY)
    assert [entry.signature for entry in doc.entries] == [HEALTH]


def test_default_window_stops_at_the_observation_horizon():
    # Five flakes on the last day a signature was extracted, then a thousand
    # runs whose logs were never read. Counting those runs would push the
    # rate under the default 0.5 per 100 runs.
    flakes = repeat(HEALTH, "2026-08-27", 5)
    runs = runs_on("2026-08-27", 10)
    runs.update(runs_on("2026-11-30", 1000, start=10))
    doc = build(corpus(flakes, runs), today=date(2026, 12, 4))
    assert doc.runs == 10
    assert doc.window_end == TODAY
    assert len(doc.entries) == 1
    forced = build(corpus(flakes, runs), today=date(2026, 12, 4), until=date(2026, 11, 30))
    assert forced.runs == 1010
    assert forced.entries == ()


def test_window_counts_only_that_span():
    flakes = repeat(HEALTH, "2026-08-01", 5) + repeat(HEALTH, "2026-08-27", 5)
    runs = {}
    day = date(2026, 8, 1)
    index = 0
    while day <= TODAY:
        runs[str(index)] = {"attempts": 1, "created": day.isoformat()}
        index += 1
        day += timedelta(days=1)
    doc = build(corpus(flakes, runs), today=TODAY, window_days=7)
    assert doc.runs == 8
    assert doc.window_start == date(2026, 8, 20)
    assert doc.window_end == TODAY
    assert doc.entries[0].count == 5
    assert doc.entries[0].first_seen == TODAY
    assert doc.entries[0].last_seen == TODAY


def test_since_and_until_bound_the_rate():
    flakes = repeat(HEALTH, "2026-08-01", 5) + repeat(HEALTH, "2026-08-27", 5)
    runs = {**runs_on("2026-08-01", 10), **runs_on("2026-08-27", 10, start=10)}
    doc = build(
        corpus(flakes, runs),
        today=TODAY,
        since=date(2026, 8, 1),
        until=date(2026, 8, 1),
    )
    assert doc.runs == 10
    assert doc.entries[0].count == 5
    assert doc.entries[0].last_seen == date(2026, 8, 1)


def test_window_flags_that_contradict_each_other():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    with pytest.raises(QuarantineError, match="either --window or --since"):
        build(state, today=TODAY, window_days=7, since=date(2026, 8, 1))
    with pytest.raises(QuarantineError, match="after --until"):
        build(state, today=TODAY, since=date(2026, 8, 27), until=date(2026, 8, 1))


def test_no_runs_in_the_window_is_an_error():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    with pytest.raises(QuarantineError, match="no runs in the window"):
        build(state, today=TODAY, until=date(2020, 1, 1))


def test_undated_runs_are_not_the_denominator():
    runs = runs_on("2026-08-27", 100)
    runs["undated"] = {"attempts": 1}
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs)
    doc = build(state, today=TODAY, min_rate=0.05)
    assert doc.runs == 100
    assert len(doc.entries) == 1


def test_jobs_are_deduped_and_dates_span_the_window():
    flakes = [
        flake(HEALTH, "2026-08-20", job="zeta"),
        flake(HEALTH, "2026-08-21", job="alpha"),
        flake(HEALTH, "2026-08-27", job="alpha"),
    ]
    # min_count 3, rate 3/10 = 0.3
    doc = build(
        corpus(flakes, runs_on("2026-08-27", 10)),
        today=TODAY,
        min_count=3,
        min_rate=0.2,
    )
    entry = doc.entries[0]
    assert entry.jobs == ("alpha", "zeta")
    assert entry.first_seen == date(2026, 8, 20)
    assert entry.last_seen == TODAY
    assert entry.expires == TODAY + timedelta(days=14)


def test_singular_reason():
    doc = build(
        corpus(repeat(HEALTH, "2026-08-27", 1), runs_on("2026-08-27", 1)),
        today=TODAY,
        min_count=1,
        min_rate=0,
    )
    assert "1 flake in 1 run " in doc.entries[0].reason
    assert "threshold is 1 flake and 0.00 per 100 runs" in doc.entries[0].reason
    assert "rate = 1.0\n" in render_toml(doc)


def test_today_accepts_a_datetime_and_rejects_text():
    stamped = datetime(2026, 8, 27, 23, 5, tzinfo=UTC)
    doc = build(
        corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100)),
        today=stamped,
    )
    assert doc.generated == TODAY
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    with pytest.raises(QuarantineError, match="today"):
        build(state, today="2026-08-27")  # type: ignore[arg-type]


def test_empty_window_names_the_span():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    with pytest.raises(QuarantineError, match="through 2020-01-01"):
        build(state, today=TODAY, until=date(2020, 1, 1))
    with pytest.raises(QuarantineError, match="from 2026-12-01"):
        build(state, today=TODAY, since=date(2026, 12, 1))
    with pytest.raises(QuarantineError, match="2026-08-01 to 2026-08-02"):
        build(state, today=TODAY, since=date(2026, 8, 1), until=date(2026, 8, 2))
    undated = corpus([], {"1": {"attempts": 1}})
    with pytest.raises(QuarantineError, match="the whole corpus"):
        build(undated, today=TODAY)


def test_gone_quiet_is_measured_from_the_horizon():
    keep = "not ok |N| kept"
    old = "not ok |N| old"
    marker = "not ok |N| marker"
    flakes = repeat(keep, "2026-08-06", 5)
    flakes += repeat(old, "2026-08-05", 5)
    flakes += repeat(marker, "2026-08-27", 5)
    doc = build(corpus(flakes, runs_on("2026-08-27", 200)), today=TODAY)
    assert [entry.signature for entry in doc.entries] == [keep, marker]


def test_horizon_includes_signatures_below_the_count_threshold():
    # One later sighting, too rare to quarantine, is still evidence that
    # we kept extracting. The older signature has gone quiet.
    old = "not ok |N| old"
    flakes = repeat(old, "2026-06-01", 10)
    flakes.append(flake("not ok |N| marker", "2026-08-27"))
    doc = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY)
    assert doc.entries == ()


@pytest.mark.parametrize(
    ("last", "horizon", "quiet"),
    [
        (date(2026, 8, 27), date(2026, 8, 27), False),
        (date(2026, 8, 6), date(2026, 8, 27), False),
        (date(2026, 8, 5), date(2026, 8, 27), True),
        (None, date(2026, 8, 27), True),
        (date(2026, 6, 1), None, True),
        (None, None, True),
    ],
)
def test_gone_quiet_boundary(last, horizon, quiet):
    assert gone_quiet(last, horizon, 21) is quiet


def test_limit_orders_by_rate_then_signature():
    high, mid, low = "not ok |N| high", "not ok |N| mid", "not ok |N| low"
    flakes = repeat(high, "2026-08-27", 10)
    flakes += repeat(mid, "2026-08-27", 6)
    flakes += repeat(low, "2026-08-27", 5)
    state = corpus(flakes, runs_on("2026-08-27", 100))
    doc = build(state, today=TODAY, limit=2)
    assert [entry.signature for entry in doc.entries] == [high, mid]
    tied = repeat("not ok |N| zeta", "2026-08-27", 5)
    tied += repeat("not ok |N| alpha", "2026-08-27", 5)
    ordered = build(corpus(tied, runs_on("2026-08-27", 100)), today=TODAY)
    assert [entry.signature for entry in ordered.entries] == [
        "not ok |N| alpha",
        "not ok |N| zeta",
    ]


def test_default_limit_keeps_twenty_in_signature_order():
    flakes = []
    for index in range(21):
        flakes.extend(repeat(f"not ok |N| case {index:02d}", "2026-08-27", 5))
    doc = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY)
    assert len(doc.entries) == 20
    assert doc.entries[0].signature.endswith("case 00")
    assert doc.entries[-1].signature.endswith("case 19")
    unlimited = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY, limit=0)
    assert len(unlimited.entries) == 21


def test_build_does_not_mutate_the_corpus():
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    before = copy.deepcopy(state)
    build(state, today=TODAY)
    assert state == before


def test_issue_link_uses_the_matcher_and_states_when_it_needs_a_human(monkeypatch):
    def fake_match(counts, issues):
        assert issues[0]["number"] == 7
        return [
            {
                "sig": HEALTH,
                "issue": 42,
                "title": "healthcheck flake",
                "basis": "name similarity only",
                "needs_human": True,
            }
        ]

    monkeypatch.setattr("flaketriage.quarantine.match_signatures", fake_match)
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    doc = build(state, today=TODAY, issues=[{"number": 7, "title": "x", "body": ""}])
    entry = doc.entries[0]
    assert entry.issue == 42
    assert entry.issue_needs_check is True
    assert entry.issue_basis == "name similarity only"
    assert entry.issue_title == "healthcheck flake"
    assert entry.issue_url == "https://github.com/acme/widgets/issues/42"
    text = render_toml(doc)
    assert "issue_needs_check = true" in text
    assert "issue_needs_check = false" not in text


def test_verbatim_issue_match_is_not_marked_needs_check():
    sig = "not ok |N| podman healthcheck timeout while waiting"
    other = "not ok |N| unrelated mount failure mode"
    flakes = repeat(sig, "2026-08-27", 5) + repeat(other, "2026-08-27", 5)
    issues = [
        {
            "number": 23871,
            "title": "healthcheck flakes",
            "body": "seen in ci: not ok |N| podman healthcheck timeout while waiting overnight",
        }
    ]
    doc = build(corpus(flakes, runs_on("2026-08-27", 100)), today=TODAY, issues=issues)
    by_sig = {entry.signature: entry for entry in doc.entries}
    linked = by_sig[sig]
    assert linked.issue == 23871
    assert linked.issue_needs_check is False
    assert linked.issue_url == "https://github.com/acme/widgets/issues/23871"
    assert "issue_needs_check = false" in render_toml(doc)
    assert by_sig[other].issue is None


def test_issue_url_needs_an_owner_and_name(monkeypatch):
    monkeypatch.setattr(
        "flaketriage.quarantine.match_signatures",
        lambda counts, issues: [{"sig": HEALTH, "issue": 42, "needs_human": False}],
    )
    issues = [{"number": 1, "title": "t", "body": ""}]
    bare = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100), repo="podman")
    assert build(bare, today=TODAY, issues=issues).entries[0].issue_url is None
    spaced = corpus(
        repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100), repo="acme/foo bar"
    )
    assert build(spaced, today=TODAY, issues=issues).entries[0].issue_url is None
    missing = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100), repo=None)
    assert build(missing, today=TODAY, issues=issues).entries[0].issue == 42
    assert build(missing, today=TODAY, issues=issues).entries[0].issue_url is None


def test_a_bad_match_row_is_not_linked(monkeypatch):
    def fake_match(_counts, _issues):
        return [
            "nope",
            {"sig": "someone-else", "issue": 1},
            {"sig": HEALTH, "issue": True},
            {"sig": HEALTH, "issue": 9, "needs_human": "maybe"},
        ]

    monkeypatch.setattr("flaketriage.quarantine.match_signatures", fake_match)
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    with pytest.raises(QuarantineError, match="unexpected row"):
        build(state, today=TODAY, issues=[{"number": 1, "title": "t", "body": ""}])
    monkeypatch.setattr(
        "flaketriage.quarantine.match_signatures",
        lambda _counts, _issues: [
            {"sig": "someone-else", "issue": 1},
            {"sig": HEALTH, "issue": True},
            {"sig": HEALTH, "issue": 9, "needs_human": "maybe"},
        ],
    )
    entry = build(state, today=TODAY, issues=[{"number": 1, "title": "t", "body": ""}]).entries[0]
    assert entry.issue == 9
    assert entry.issue_needs_check is True


def test_no_issues_does_not_call_the_matcher(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("matcher should not be called")

    monkeypatch.setattr("flaketriage.quarantine.match_signatures", boom)
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 100))
    assert build(state, today=TODAY).entries[0].issue is None
    assert build(state, today=TODAY, issues=[]).entries[0].issue is None


def test_special_characters_round_trip():
    sig = 'not ok |N| say "hi" \\\n\r\t\b\f\x07 [[entry]]'
    job = 'job ] "weird"'
    state = corpus(repeat(sig, "2026-08-27", 5, job=job), runs_on("2026-08-27", 20))
    parsed = parse_toml(render_toml(build(state, today=TODAY)))
    assert parsed.entries[0].signature == sig
    assert parsed.entries[0].jobs == (job,)


def test_check_passes_a_current_row_and_fails_the_day_after_expiry():
    state = corpus(repeat(HEALTH, "2026-08-27", 1), runs_on("2026-08-27", 1))
    text = 'version = 1\n\n[[entry]]\nsignature = "not ok |N| podman healthcheck"\nexpires = 2026-08-27\n'
    doc = parse_toml(text)
    assert audit(doc, state, today=TODAY).ok
    later = audit(doc, state, today=date(2026, 8, 28))
    assert later.findings[0].expired
    assert not later.ok
    assert later.findings[0].quiet is False


def test_check_does_not_reapply_the_rate_threshold():
    # One recent flake is under the suggestion threshold. A row that has
    # not expired and has not gone quiet still passes.
    state = corpus(repeat(HEALTH, "2026-08-27", 1), runs_on("2026-08-27", 1000))
    text = (
        "version = 1\n\n[[entry]]\n"
        'signature = "not ok |N| podman healthcheck"\n'
        "expires = 2026-09-10\n"
    )
    assert audit(parse_toml(text), state, today=TODAY).ok


def test_quiet_follows_the_horizon_not_the_wall_clock():
    flakes = repeat(HEALTH, "2026-08-27", 1) + repeat("not ok |N| old", "2026-06-01", 1)
    state = corpus(flakes, runs_on("2026-08-27", 1))
    text = """\
version = 1
quiet_days = 21

[[entry]]
signature = "not ok |N| podman healthcheck"
expires = 2026-12-18

[[entry]]
signature = "not ok |N| old"
expires = 2026-12-18
"""
    result = audit(parse_toml(text), state, today=date(2026, 12, 4))
    by_sig = {finding.signature: finding for finding in result.findings}
    assert by_sig[HEALTH].quiet is False
    assert by_sig[HEALTH].expired is False
    assert by_sig["not ok |N| old"].quiet is True
    assert result.ok is False


def test_check_ignores_the_last_seen_written_in_the_file():
    flakes = repeat(HEALTH, "2026-08-27", 1) + [flake("not ok |N| old", "2026-06-01")]
    state = corpus(flakes, runs_on("2026-08-27", 1))
    lied = """\
version = 1
quiet_days = 21

[[entry]]
signature = "not ok |N| old"
expires = 2026-12-01
last_seen = 2026-08-27
"""
    finding = audit(parse_toml(lied), state, today=TODAY).findings[0]
    assert finding.quiet
    assert "2026-06-01" in finding.line
    fresh = """\
version = 1
quiet_days = 21

[[entry]]
signature = "not ok |N| podman healthcheck"
expires = 2026-12-01
last_seen = 2026-06-01
"""
    assert audit(parse_toml(fresh), state, today=TODAY).ok


def test_missing_signature_is_quiet():
    state = corpus(repeat(HEALTH, "2026-08-27", 1), runs_on("2026-08-27", 1))
    text = 'version = 1\n\n[[entry]]\nsignature = "not ok |N| not in the corpus"\nexpires = 2026-12-01\n'
    finding = audit(parse_toml(text), state, today=TODAY).findings[0]
    assert finding.quiet
    assert "not in the corpus" in finding.line


def test_report_names_expired_and_quiet_rows():
    flakes = [flake("alpha", "2026-08-27"), flake("old", "2026-06-01")]
    state = corpus(flakes, runs_on("2026-08-27", 1))
    text = """\
version = 1
quiet_days = 21

[[entry]]
signature = "alpha"
expires = 2026-09-10

[[entry]]
signature = "old"
expires = 2026-09-10
"""
    report = format_report("q.toml", audit(parse_toml(text), state, today=TODAY))
    assert report == (
        "q.toml: 2 entries, 1 stale\n"
        "OK      alpha  expires 2026-09-10, last seen 2026-08-27\n"
        "QUIET   old  last seen 2026-06-01 (more than 21 days before horizon 2026-08-27)\n"
        "observation horizon: 2026-08-27 (a signature is quiet when its last occurrence "
        "is more than 21 days before this date)\n"
        "today: 2026-08-27\n"
    )
    both = """\
version = 1
quiet_days = 21

[[entry]]
signature = "missing"
expires = 2026-08-01
"""
    stale = format_report("q.toml", audit(parse_toml(both), state, today=TODAY))
    assert stale.splitlines()[0] == "q.toml: 1 entry, 1 stale"
    assert stale.splitlines()[1] == (
        "STALE   missing  expired 2026-08-01 (today 2026-08-27); not in the corpus"
    )


def test_newline_in_a_signature_stays_on_one_report_line():
    sig = "not ok |N| a\nb"
    state = corpus(repeat(sig, "2026-08-27", 5), runs_on("2026-08-27", 20))
    result = audit(parse_toml(render_toml(build(state, today=TODAY))), state, today=TODAY)
    report = format_report("q.toml", result)
    assert len(report.splitlines()) == 4
    assert r"\n" in report.splitlines()[1]


def test_quiet_days_in_the_file_and_the_override():
    # Horizon 27 Aug, last seen 17 Aug: quiet at 5 days, still active at 30.
    flakes = [flake(HEALTH, "2026-08-17"), flake("not ok |N| marker", "2026-08-27")]
    state = corpus(flakes, runs_on("2026-08-27", 1))
    text = f"""\
version = 1
quiet_days = 5

[[entry]]
signature = "{HEALTH}"
expires = 2026-12-01
"""
    assert audit(parse_toml(text), state, today=TODAY).findings[0].quiet
    assert audit(parse_toml(text), state, today=TODAY, quiet_days=30).ok
    with pytest.raises(QuarantineError, match="quiet_days"):
        audit(parse_toml(text), state, today=TODAY, quiet_days=0)


def test_empty_list_checks_clean_when_nothing_was_extracted():
    doc = parse_toml("version = 1\n")
    result = audit(doc, {"flakes": [], "runs": {}}, today=TODAY)
    assert result.ok
    report = format_report("q.toml", result)
    assert report.splitlines()[0] == "q.toml: 0 entries, 0 stale"
    assert "no extracted signatures" in report


def test_parser_rejects_mistyped_fields():
    samples = [
        ("version = 1\n\n[[entry]]\nexpires = 2026-09-10\n", "missing signature"),
        ('version = 1\n\n[[entry]]\nid = ""\nexpires = 2026-09-10\n', "id is empty"),
        ('version = 1\n\nentry = ["x"]\n', "not a table"),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\ncount = -1\n',
            "negative",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\nrate = -0.1\n',
            "negative",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\nreason = 1\n',
            "not a string",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\njobs = "linux"\n',
            "not an array",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\njobs = [1]\n',
            "not a string",
        ),
        ('version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 1\n', "not a date"),
        ('version = 1\n\n[[entry]]\nsignature = "x"\nexpires = "nope"\n', "not a YYYY-MM-DD"),
        (
            'version = 1\nmin_rate = true\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\n',
            "not a number",
        ),
    ]
    for text, message in samples:
        with pytest.raises(QuarantineError, match=message):
            parse_toml(text)
    dated = parse_toml(
        'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10T15:00:00Z\n'
        "issue_needs_check = true\n"
    )
    assert dated.entries[0].expires == date(2026, 9, 10)
    assert dated.entries[0].issue_needs_check is True


def test_hand_written_file_accepts_id_and_a_quoted_date():
    text = """\
version = 1

[[entry]]
id = "not ok |N| podman healthcheck"
expires = "2026-09-10"
"""
    doc = parse_toml(text)
    assert doc.entries[0].signature == HEALTH
    assert doc.entries[0].expires == date(2026, 9, 10)
    assert doc.quiet_days == DEFAULT_QUIET_DAYS


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version = [\n", "not valid TOML"),
        ("version = 2\n", "unsupported quarantine version"),
        ('[[entry]]\nsignature = "x"\nexpires = 2026-09-10\n', "version"),
        (
            'version = 1\n\n[entry]\nsignature = "x"\nexpires = 2026-09-10\n',
            "array of tables",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = ""\nexpires = 2026-09-10\n',
            "empty",
        ),
        (
            'version = 1\n\n[[entry]]\nid = "a"\nsignature = "b"\nexpires = 2026-09-10\n',
            "disagree",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\n',
            "missing expires",
        ),
        (
            'version = 1\nquiet_days = 0\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\n',
            "quiet_days",
        ),
        (
            'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\ncount = "five"\n',
            "count",
        ),
        (
            (
                'version = 1\n\n[[entry]]\nsignature = "x"\nexpires = 2026-09-10\n'
                "issue_needs_check = 1\n"
            ),
            "boolean",
        ),
    ],
)
def test_malformed_files_are_rejected(text, message):
    with pytest.raises(QuarantineError, match=message):
        parse_toml(text)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"min_count": 0}, "min_count"),
        ({"min_rate": -0.1}, "min_rate"),
        ({"min_rate": 1.1}, "min_rate"),
        ({"min_rate": True}, "min_rate"),
        ({"buckets": frozenset({""})}, "buckets"),
        ({"ttl_days": 0}, "ttl_days"),
        ({"quiet_days": 0}, "quiet_days"),
        ({"limit": -1}, "limit"),
        ({"window_days": 0}, "window_days"),
        ({"buckets": frozenset()}, "buckets"),
    ],
)
def test_bad_thresholds_are_rejected(kwargs, message):
    state = corpus(repeat(HEALTH, "2026-08-27", 5), runs_on("2026-08-27", 10))
    with pytest.raises(QuarantineError, match=message):
        build(state, today=TODAY, **kwargs)


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ({"flakes": "nope", "runs": {}}, "flakes"),
        ({"flakes": ["nope"], "runs": {}}, "not an object"),
        (
            {
                "flakes": [{"sig": HEALTH}],
                "runs": {"1": {"attempts": 1, "created": "2026-08-27"}},
            },
            "no date",
        ),
        (
            {
                "flakes": [{"sig": HEALTH, "date": "yesterday"}],
                "runs": {"1": {"attempts": 1, "created": "2026-08-27"}},
            },
            "bad date",
        ),
        ({"flakes": [], "runs": []}, "runs"),
        ({"flakes": [], "runs": {"1": "nope"}}, "not an object"),
        (
            {"flakes": [], "runs": {"1": {"created": "yesterday"}}},
            "bad date",
        ),
        (
            {
                "flakes": [{"sig": 3, "date": "2026-08-27"}],
                "runs": {"1": {"attempts": 1, "created": "2026-08-27"}},
            },
            "not a string",
        ),
        (
            {"flakes": [], "runs": {"1": {"created": 5}}},
            "bad date",
        ),
    ],
)
def test_corrupt_corpus_is_rejected(state, message):
    with pytest.raises(QuarantineError, match=message):
        build(state, today=TODAY)


def test_corpus_that_is_not_an_object_is_rejected():
    with pytest.raises(QuarantineError, match="not an object"):
        build([], today=TODAY)  # type: ignore[arg-type]


def test_runs_with_no_qualifying_signature_still_write_an_empty_list():
    state = corpus([], runs_on("2026-08-27", 10))
    doc = build(state, today=TODAY)
    assert doc.entries == ()
    assert doc.runs == 10
    text = render_toml(doc)
    assert "[[entry]]" not in text
    assert text.endswith('buckets = ["test", "unknown"]\n')
