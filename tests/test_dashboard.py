"""The HTML dashboard: counts, buckets, the daily line, and escaping."""

import copy
import datetime as dt
import html
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from flaketriage.dashboard import (
    SVG_H,
    SVG_PAD_Y,
    build_model,
    plural,
    render_html,
    template_text,
)

TODAY = dt.date(2026, 12, 4)
GOLDEN = Path(__file__).parent / "fixtures" / "dashboard" / "golden.html"
MAKE = "make: *** [TARGET] Error 1"
INFRA = "Fatal error: retrieved architecture x86_64 does not match target architecture arm64"


def flake(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "run_id": "100",
        "job_id": 200,
        "job": "unit",
        "date": "2026-06-01",
        "sig": "not ok |N| podman healthcheck",
        "oracle": "rerun",
    }
    row.update(overrides)
    return row


def state(
    flakes: list[dict[str, object]],
    runs: dict[str, dict[str, object]] | None = None,
    **extra: object,
) -> dict[str, object]:
    body: dict[str, object] = {
        "repo": "podman-container-tools/podman",
        "workflow": "ci.yml",
        "runs": runs if runs is not None else {"100": {"attempts": 1, "created": "2026-06-01"}},
        "flakes": flakes,
    }
    body.update(extra)
    return body


def model_of(*flakes: dict[str, object], **extra: object):
    return build_model(state(list(flakes), **extra), today=TODAY)


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.starts: list[tuple[str, dict[str, str]]] = []
        self.ends: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.starts.append((tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag: str) -> None:
        self.ends.append(tag)


def _tags(page: str) -> _Tags:
    parser = _Tags()
    parser.feed(page)
    parser.close()
    return parser


def test_summary_counts_and_missing_oracle_is_rerun() -> None:
    runs = {
        "1": {"attempts": 2, "created": "2026-06-01"},
        "2": {"attempts": 1, "created": "2026-06-02"},
        "3": {"attempts": 1, "created": "2026-06-03"},
    }
    flakes = [
        flake(run_id="1", job_id=1, oracle="rerun"),
        flake(run_id="2", job_id=2, oracle="corroborated", date="2026-06-02"),
        flake(run_id="3", job_id=3, date="2026-06-03"),
    ]
    del flakes[2]["oracle"]
    model = build_model(state(flakes, runs), today=TODAY)
    assert model.runs == 3
    assert model.reruns == 1
    assert model.flakes == 3
    assert model.with_signature == 3
    assert model.signatures == 1
    assert model.rerun_confirmed == 2
    assert model.corroborated == 1
    assert model.other_oracle == 0
    labels = [stat.label for stat in model.summary]
    assert "Other oracle" not in labels
    assert "Not extracted yet" not in labels


def test_other_oracle_is_counted_and_still_a_flake() -> None:
    model = model_of(flake(oracle="guessed"))
    assert model.other_oracle == 1
    assert model.flakes == 1
    assert model.rerun_confirmed == 0
    assert any(stat.label == "Other oracle" and stat.value == 1 for stat in model.summary)


def test_buckets_follow_classify_rules() -> None:
    pending = flake(date="2026-06-05")
    del pending["sig"]
    model = model_of(
        flake(sig="not ok |N| podman healthcheck"),
        flake(sig=MAKE, date="2026-06-02"),
        flake(sig="", raw=INFRA, date="2026-06-03"),
        flake(sig=None, date="2026-06-04"),
        pending,
    )
    by_key = {bucket.key: bucket for bucket in model.buckets}
    assert by_key["test"].flakes == 1
    assert by_key["designed"].flakes == 1
    assert by_key["infra"].flakes == 1
    assert by_key["unknown"].flakes == 0
    assert by_key["no-log"].flakes == 1
    assert by_key["pending"].flakes == 1
    assert by_key["pending"].label == "not extracted yet"
    assert model.pending == 1
    assert model.with_signature == 2
    assert model.signatures == 2
    assert sum(bucket.flakes for bucket in model.buckets) == model.flakes
    assert any(stat.label == "Not extracted yet" for stat in model.summary)


def test_empty_signature_is_not_a_row() -> None:
    model = model_of(flake(sig="", raw=""))
    assert model.rows == ()
    assert model.buckets[3].key == "unknown"
    assert model.buckets[3].flakes == 1
    assert model.with_signature == 0


def test_signature_order_is_count_then_name() -> None:
    model = model_of(
        flake(sig="bbb", job_id=1),
        flake(sig="aaa", job_id=2),
        flake(sig="aaa", job_id=3, date="2026-06-02"),
    )
    assert [row.signature for row in model.rows] == ["aaa", "bbb"]
    assert model.rows[0].count == 2


def test_jobs_are_deduped_and_sorted() -> None:
    model = model_of(
        flake(job="zeta", job_id=1),
        flake(job="alpha", job_id=2),
        flake(job="alpha", job_id=3),
        flake(job="  ", job_id=4),
    )
    assert model.rows[0].jobs == ("alpha", "zeta")


def test_newline_signatures_stay_distinct_rows() -> None:
    broken = "not ok\n|N| podman healthcheck"
    model = model_of(
        flake(sig="not ok |N| podman healthcheck", job_id=1),
        flake(sig=broken, job_id=2),
    )
    assert {row.signature for row in model.rows} == {
        "not ok |N| podman healthcheck",
        broken,
    }
    page = render_html(model)
    assert "\n|N|" not in page
    # once in the cell text and once in data-sort, for each of the two rows
    assert page.count("not ok |N| podman healthcheck") == 4


def test_latest_occurrence_is_newest_date_then_highest_ids() -> None:
    model = model_of(
        flake(run_id="10", job_id=1, date="2026-06-01"),
        flake(run_id="30", job_id=2, date="2026-06-02"),
        flake(run_id="20", job_id=9, date="2026-06-02"),
    )
    row = model.rows[0]
    assert row.first == "2026-06-01"
    assert row.last == "2026-06-02"
    assert row.example_date == "2026-06-02"
    assert row.example_url is not None
    assert row.example_url.endswith("/actions/runs/30/job/2")


def test_unsafe_ids_are_not_urls() -> None:
    model = build_model(
        state(
            [flake(run_id="../1", job_id='2" onclick="alert(1)')],
            repo="javascript:alert(1)//x",
        ),
        today=TODAY,
    )
    assert model.rows[0].example_url is None
    page = render_html(model)
    hrefs = [attrs.get("href", "") for tag, attrs in _tags(page).starts if tag == "a"]
    assert hrefs == []
    assert 'href="javascript:' not in page
    assert "onclick=" not in page


def test_safe_ids_become_github_links() -> None:
    model = model_of(flake(run_id="12", job_id=34))
    page = render_html(model)
    href = "https://github.com/podman-container-tools/podman/actions/runs/12/job/34"
    assert href in page
    hrefs = [attrs["href"] for tag, attrs in _tags(page).starts if tag == "a"]
    assert hrefs == [href]


def test_hand_built_bad_href_is_dropped() -> None:
    from dataclasses import replace

    model = model_of(flake(run_id="12", job_id=34))
    bad = replace(
        model.rows[0],
        example_url='https://evil.example/x" onclick="alert(1)',
    )
    page = render_html(replace(model, rows=(bad,)))
    assert "evil.example" not in page
    assert "onclick" not in page


def test_daily_series_fills_gaps_and_expands_to_runs() -> None:
    runs = {
        "1": {"attempts": 1, "created": "2026-06-01"},
        "2": {"attempts": 1, "created": "2026-06-04"},
    }
    model = build_model(
        state(
            [flake(date="2026-06-01"), flake(date="2026-06-03", job_id=2)],
            runs,
        ),
        today=TODAY,
    )
    assert model.daily == (
        ("2026-06-01", 1),
        ("2026-06-02", 0),
        ("2026-06-03", 1),
        ("2026-06-04", 0),
    )
    assert model.window_start == "2026-06-01"
    assert model.window_end == "2026-06-04"
    assert sum(count for _day, count in model.daily) + model.undated == model.flakes


def test_leap_day_is_in_the_range() -> None:
    model = build_model(
        state(
            [
                flake(date="2024-02-28", job_id=1),
                flake(date="2024-03-01", job_id=2),
            ],
            runs={"1": {"attempts": 1, "created": "2024-02-28"}},
        ),
        today=TODAY,
    )
    assert [day for day, _count in model.daily] == [
        "2024-02-28",
        "2024-02-29",
        "2024-03-01",
    ]


def test_unusable_dates_are_left_off_the_line() -> None:
    model = build_model(
        state(
            [
                flake(date="2026-02-31", job_id=1),
                flake(date="06/01/2026", job_id=2),
                flake(date="2026-06-01T00:00:00", job_id=3),
                flake(date="2026-06-02", job_id=4),
            ],
            runs={"4": {"attempts": 1, "created": "2026-06-02"}},
        ),
        today=TODAY,
    )
    assert model.undated == 3
    assert model.daily == (("2026-06-02", 1),)
    assert "3 flakes had no usable date" in model.caption
    assert "not on the line" in model.caption


def test_caption_plurals_and_peak_tie() -> None:
    assert plural(1, "flake") == "1 flake"
    assert plural(2, "day") == "2 days"
    one = model_of(flake(date="2026-06-01"))
    assert one.caption == "The line covers 2026-06-01, with 1 flake."
    quiet = build_model(
        state([], runs={"1": {"attempts": 1, "created": "2026-06-01"}}),
        today=TODAY,
    )
    assert quiet.caption == "The line covers 2026-06-01, and that day has no flake."
    tie = model_of(
        flake(date="2026-06-03", job_id=1),
        flake(date="2026-06-01", job_id=2),
        flake(date="2026-06-01", job_id=3, run_id="2"),
    )
    assert tie.caption.startswith("The busiest day was 2026-06-01, with 2 flakes.")
    assert "1 of them quiet" in tie.caption
    full = model_of(
        flake(date="2026-06-01", job_id=1),
        flake(date="2026-06-02", job_id=2),
    )
    assert "every day has at least one flake" in full.caption
    empty = build_model(state([], runs={}), today=TODAY)
    assert empty.caption == "No dated flakes or runs yet."
    none = model_of(
        flake(date="2026-06-01", sig=None, job_id=1),
        flake(date="not-a-date", sig=None, job_id=2),
    )
    # one dated no-log flake and one undated; the dated day is not quiet
    assert "1 flake had no usable date" in none.caption


def test_non_int_attempts_and_ids_are_ignored() -> None:
    model = build_model(
        state(
            [
                flake(sig=7, job_id=None, run_id="12"),
                flake(sig="not ok |N| other", job_id=1.5, run_id=True, date="2026-06-03"),
            ],
            runs={
                "1": {"attempts": "2", "created": "2026-06-01"},
                "2": {"attempts": True, "created": "2026-06-03"},
            },
        ),
        today=TODAY,
    )
    assert model.reruns == 0
    unknown = next(bucket for bucket in model.buckets if bucket.key == "unknown")
    assert unknown.flakes == 1
    assert [row.signature for row in model.rows] == ["not ok |N| other"]
    assert model.rows[0].example_url is None


def test_quiet_stretch_and_undated_flake_share_the_caption() -> None:
    quiet = build_model(
        state(
            [],
            runs={
                "1": {"attempts": 1, "created": "2026-06-01"},
                "2": {"attempts": 1, "created": "2026-06-03"},
            },
        ),
        today=TODAY,
    )
    assert "none of them has a flake" in quiet.caption
    mixed = build_model(
        state(
            [
                flake(date="2026-06-01", job_id=1),
                flake(date="2026-06-03", job_id=2),
                flake(date="nope", job_id=3, sig=None),
            ],
            runs={"1": {"attempts": 1, "created": "2026-06-01"}},
        ),
        today=TODAY,
    )
    assert mixed.caption.startswith("The busiest day was")
    assert "1 flake had no usable date" in mixed.caption


def test_empty_classify_bucket_becomes_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("flaketriage.dashboard.classify", lambda sig, raw="": ("", "x"))
    model = model_of(flake())
    unknown = next(bucket for bucket in model.buckets if bucket.key == "unknown")
    assert unknown.flakes == 1


def test_missing_attempts_is_not_a_rerun() -> None:
    model = build_model(
        state([flake()], runs={"100": {"created": "2026-06-01"}}),
        today=TODAY,
    )
    assert model.reruns == 0
    assert model.runs == 1


def test_does_not_mutate_the_corpus() -> None:
    corpus = state([flake(sig=None), flake()])
    before = copy.deepcopy(corpus)
    build_model(corpus, today=TODAY)
    assert corpus == before


def test_bad_corpus_shape_is_an_error() -> None:
    with pytest.raises(TypeError, match="flakes must be a list"):
        build_model({"flakes": {}, "runs": {}}, today=TODAY)
    with pytest.raises(TypeError, match="flake 0"):
        build_model({"flakes": ["nope"], "runs": {}}, today=TODAY)
    with pytest.raises(TypeError, match="runs must be an object"):
        build_model({"flakes": [], "runs": []}, today=TODAY)
    with pytest.raises(TypeError, match="run 7"):
        build_model({"flakes": [], "runs": {"7": "nope"}}, today=TODAY)


def test_unknown_bucket_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "flaketriage.dashboard.classify",
        lambda sig, raw="": ("<b>", "because"),
    )
    model = model_of(flake(sig="anything"))
    keys = [bucket.key for bucket in model.buckets]
    assert keys[:5] == ["test", "designed", "infra", "unknown", "no-log"]
    assert "<b>" in keys
    page = render_html(model)
    assert "&lt;b&gt;" in page
    assert "<b>" not in page


def test_share_is_one_decimal() -> None:
    model = model_of(flake(job_id=1), flake(sig=MAKE, job_id=2), flake(sig=None, job_id=3))
    test = next(bucket for bucket in model.buckets if bucket.key == "test")
    assert test.share == pytest.approx(100 / 3)
    page = render_html(model)
    assert "33.3%" in page
    assert 'style="width: 33.3%"' in page


def test_sparkline_scales_the_peak_to_the_top() -> None:
    from flaketriage.dashboard import _points

    assert _points([]) == []
    pts = _points([2, 0, 1])
    assert pts[0][1] == SVG_PAD_Y
    assert pts[1][1] == SVG_H - SVG_PAD_Y
    assert pts[0][1] < pts[2][1] < pts[1][1]


def test_sparkline_single_day_and_all_quiet() -> None:
    from flaketriage.dashboard import _points

    alone = _points([4])
    assert len(alone) == 1
    assert alone[0][1] == SVG_PAD_Y
    flat = _points([0, 0, 0])
    assert {y for _x, y in flat} == {SVG_H - SVG_PAD_Y}
    page = render_html(model_of(flake()))
    match = re.search(r'<polyline[^>]*points="([^"]+)"', page)
    assert match is not None
    assert len(match.group(1).split()) == len(model_of(flake()).daily)
    assert 'preserveAspectRatio="none"' in page
    assert "<circle " in page


def test_injection_is_escaped_in_text_and_attributes() -> None:
    payload = "</script><script>alert(1)</script><img src=x onerror=alert(1)>"
    attribute = '"><img src=x onerror=alert(1)>'
    model = build_model(
        state(
            [
                flake(sig=payload, job=attribute, job_id=1),
                flake(sig=attribute, job="plain", job_id=2, date="2026-06-02"),
            ],
            repo=payload,
            workflow=attribute,
        ),
        today=TODAY,
    )
    page = render_html(model)
    assert payload not in page
    assert attribute not in page
    assert html.escape(payload, quote=True) in page
    assert html.escape(attribute, quote=True) in page
    tags = _tags(page)
    scripts = [attrs for tag, attrs in tags.starts if tag == "script"]
    assert len(scripts) == 1
    assert "src" not in scripts[0]
    assert not [
        tag for tag, _attrs in tags.starts if tag in {"img", "iframe", "link", "object", "embed"}
    ]


def test_dollar_in_a_signature_is_data() -> None:
    sig = "cost is $PATH and ${footer} and $not_a_placeholder"
    page = render_html(model_of(flake(sig=sig)))
    assert sig in page
    assert page.rstrip().endswith("</html>")
    assert "Counts are from the local corpus" in page


def test_no_external_resources() -> None:
    page = render_html(model_of(flake(run_id="12", job_id=34)))
    assert "cdn" not in page.lower()
    assert "http://" not in page
    tags = _tags(page)
    for tag, attrs in tags.starts:
        for key in ("src", "href"):
            url = attrs.get(key, "")
            if not url:
                continue
            if tag == "a":
                assert url.startswith("https://github.com/")
            else:
                raise AssertionError(f"unexpected {tag} {key}={url}")
    assert 'http-equiv="Content-Security-Policy"' in page
    # the only script is inline, and the stylesheet is a style element
    assert "stylesheet" not in page


def test_document_tags_balance() -> None:
    page = render_html(model_of(flake(), flake(sig=MAKE, job_id=2, date="2026-06-02")))
    tags = _tags(page)
    void = {"meta"}
    starts = [tag for tag, _attrs in tags.starts if tag not in void]
    assert sorted(starts) == sorted(tags.ends)
    assert page.startswith("<!DOCTYPE html>")


def test_empty_state_is_a_page() -> None:
    page = render_html(
        build_model({"repo": None, "workflow": None, "runs": {}, "flakes": []}, today=TODAY)
    )
    assert "No repository yet" in page
    assert "No signatures yet." in page
    assert "no runs yet" in page
    assert "No dated flakes or runs yet." in page
    assert "<svg" not in page


def test_render_is_deterministic() -> None:
    corpus = state([flake(), flake(sig=MAKE, job_id=2, oracle="corroborated")])
    assert render_html(build_model(corpus, today=TODAY)) == render_html(
        build_model(corpus, today=TODAY)
    )


def test_template_argument_and_resource(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    model = build_model({"runs": {}, "flakes": []}, today=TODAY)
    page = render_html(model, template="BEFORE $rows AFTER $footer")
    assert page.startswith("BEFORE <tr>")
    assert "No signatures yet." in page
    assert "AFTER flaketriage" in page

    bundled = template_text()
    assert "flake dashboard" in bundled
    custom = tmp_path / "dashboard.html.tmpl"
    custom.write_text("WORKSPACE $footer", encoding="utf-8")
    monkeypatch.setattr("flaketriage.paths.data_dir", lambda: tmp_path)
    rendered = render_html(model)
    assert rendered.startswith("WORKSPACE flaketriage")


def test_golden_snapshot() -> None:
    page = render_html(build_model(_golden_state(), today=TODAY))
    assert page == GOLDEN.read_text(encoding="utf-8")


def test_command_writes_the_default_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage.cli import main

    code = main(["--data-dir", str(tmp_path), "dashboard"])
    assert code == 0
    out = (tmp_path / "reports" / "dashboard.html").resolve()
    assert out.is_file()
    assert "No signatures yet." in out.read_text(encoding="utf-8")
    assert f"wrote {out}" in capsys.readouterr().out


def test_command_output_flag_and_saved_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage import paths
    from flaketriage.cli import main
    from flaketriage.store import save_state

    paths.set_data_dir(tmp_path)
    save_state(_golden_state())
    dest = tmp_path / "out" / "flakes.html"
    code = main(["--data-dir", str(tmp_path), "dashboard", "-o", str(dest)])
    assert code == 0
    text = dest.read_text(encoding="utf-8")
    assert "podman healthcheck" in text
    assert "make: *** [TARGET] Error 1" in text
    assert f"wrote {dest}" in capsys.readouterr().out


def test_command_rejects_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage.cli import main

    code = main(["--data-dir", str(tmp_path), "dashboard", "-o", str(tmp_path)])
    assert code == 1
    assert "directory" in capsys.readouterr().err


def test_command_reports_a_file_where_a_directory_should_be(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage.cli import main

    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    code = main(["--data-dir", str(tmp_path), "dashboard", "-o", str(blocker / "out.html")])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.strip() == f"dashboard: {blocker} is not a directory"
    assert "Traceback" not in captured.err
    assert "wrote" not in captured.out


def test_command_reports_an_unwritable_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flaketriage.cli import main

    def refuse(self: Path, *args: object, **kwargs: object) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "write_text", refuse)
    dest = tmp_path / "out.html"
    code = main(["--data-dir", str(tmp_path), "dashboard", "-o", str(dest)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.strip() == f"dashboard: cannot write {dest}: Permission denied"
    assert "Traceback" not in captured.err


def test_command_reports_a_corrupt_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage.cli import main

    data = tmp_path / "data"
    data.mkdir()
    (data / "corpus.json").write_text("{", encoding="utf-8")
    dest = tmp_path / "out.html"
    code = main(["--data-dir", str(tmp_path), "dashboard", "-o", str(dest)])
    assert code == 1
    assert not dest.exists()
    assert capsys.readouterr().err.strip()


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage.cli import main

    assert main(["dashboard", "-h"]) == 0
    assert "dashboard" in capsys.readouterr().out


def test_unknown_flag_exits_two() -> None:
    from flaketriage.cli import main

    assert main(["dashboard", "--nope"]) == 2


def _golden_state() -> dict[str, object]:
    runs = {
        "11": {"attempts": 2, "created": "2026-06-01"},
        "12": {"attempts": 1, "created": "2026-06-02"},
        "13": {"attempts": 1, "created": "2026-06-03"},
        "14": {"attempts": 1, "created": "2026-06-04"},
        "15": {"attempts": 1, "created": "2026-06-05"},
    }
    flakes = [
        flake(
            run_id="11",
            job_id=101,
            job="sys local / lima",
            date="2026-06-01",
            sig="not ok |N| podman healthcheck",
        ),
        flake(
            run_id="14",
            job_id=102,
            job="sys remote / podman",
            date="2026-06-04",
            sig="not ok |N| podman healthcheck",
        ),
        flake(
            run_id="12",
            job_id=201,
            job="Validate source code changes",
            date="2026-06-02",
            sig=MAKE,
            oracle="corroborated",
        ),
        flake(run_id="13", job_id=301, job="int / lima", date="2026-06-03", sig=None),
        flake(
            run_id="11",
            job_id=103,
            job='pod "a"',
            date="2026-06-01",
            sig="not ok |N| a & b <c>",
        ),
    ]
    return state(flakes, runs)
