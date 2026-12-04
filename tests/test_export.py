"""Exports of known flake signatures: JUnit, CSV, SARIF 2.1.0, and JSON."""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from flaketriage.export import (
    CSV_COLUMNS,
    FORMATS,
    SARIF_SCHEMA,
    ExportError,
    assign_rule_ids,
    build_report,
    render,
    write_output,
)

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "export"
TODAY = date(2026, 12, 4)
NASTY = 'odd <img src=x onerror=alert(1)> & "q", end'
HEALTH = "not ok |N| podman healthcheck"
DESIGNED = "make: *** [TARGET] Error 1"
INFRA = "retrieved architecture amd64 does not match"

_LEVELS = {"none", "note", "warning", "error"}
_KINDS = {"notApplicable", "pass", "fail", "review", "open", "informational"}
_RULE_ID = re.compile(r"^flake/[0-9a-f]{16}(?:-[1-9][0-9]*)?$")


def _load() -> dict[str, Any]:
    return json.loads((FIXTURES / "corpus.json").read_text(encoding="utf-8"))


def _flake(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "run_id": "100",
        "job_id": "10",
        "job": "unit",
        "date": "2026-06-01",
        "sig": HEALTH,
    }
    record.update(overrides)
    return record


def _state(flakes: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "repo": "acme/widgets",
        "workflow": "ci.yml",
        "flakes": flakes,
    }
    state.update(extra)
    return state


def validate_sarif(doc: dict[str, Any]) -> None:
    """Check the SARIF 2.1.0 structure this exporter is required to produce.

    This is not a substitute for the published JSON Schema (that file is
    not vendored, and tests do not fetch it). It checks every required
    object the spec and the GitHub upload rules actually enforce, plus the
    invariants this tool adds on top: unique rule ids, ruleIndex pointing
    at that rule, and a fingerprint of the signature.
    """
    assert set(doc) >= {"$schema", "version", "runs"}
    assert doc["version"] == "2.1.0"
    assert doc["$schema"] == SARIF_SCHEMA
    assert isinstance(doc["runs"], list) and doc["runs"]
    for run in doc["runs"]:
        driver = run["tool"]["driver"]
        assert isinstance(driver["name"], str) and driver["name"].strip()
        rules = driver["rules"]
        assert isinstance(rules, list)
        ids: list[str] = []
        for rule in rules:
            assert _RULE_ID.match(rule["id"]), rule["id"]
            short = rule["shortDescription"]["text"]
            full = rule["fullDescription"]["text"]
            assert isinstance(short, str) and short.strip()
            assert isinstance(full, str) and full.strip()
            assert isinstance(rule["help"]["text"], str) and rule["help"]["text"].strip()
            assert isinstance(rule["properties"]["bucket"], str)
            ids.append(rule["id"])
        assert len(ids) == len(set(ids))
        results = run["results"]
        assert isinstance(results, list)
        assert len(results) == len(rules)
        for index, result in enumerate(results):
            assert result["ruleId"] == ids[index]
            assert result["ruleIndex"] == index
            assert result["level"] in _LEVELS
            assert result["kind"] in _KINDS
            message = result["message"]["text"]
            assert isinstance(message, str) and message.strip()
            locations = result["locations"]
            assert isinstance(locations, list) and locations
            uri = locations[0]["physicalLocation"]["artifactLocation"]["uri"]
            assert isinstance(uri, str) and uri.strip()
            fingerprint = result["partialFingerprints"]["signatureSha256"]
            assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
            props = result["properties"]
            assert isinstance(props["signature"], str) and props["signature"]
            assert props["count"] >= 1
            assert props["first_seen"] <= props["last_seen"]
            assert isinstance(props["jobs"], list)
            if "relatedLocations" in result:
                related_ids = [item["id"] for item in result["relatedLocations"]]
                assert related_ids == list(range(1, len(related_ids) + 1))
                for item in result["relatedLocations"]:
                    related_uri = item["physicalLocation"]["artifactLocation"]["uri"]
                    assert isinstance(related_uri, str) and related_uri
        omitted = run["properties"]["omitted_without_signature"]
        assert isinstance(omitted, int) and omitted >= 0


def test_golden_files() -> None:
    state = _load()
    expected = {
        "json": FIXTURES / "known.json",
        "csv": FIXTURES / "known.csv",
        "sarif": FIXTURES / "known.sarif.json",
        "junit": FIXTURES / "known.junit.xml",
    }
    for fmt, path in expected.items():
        assert render(state, fmt, today=TODAY) == path.read_text(encoding="utf-8")


def test_formats_agree_on_the_fixture() -> None:
    state = _load()
    document = json.loads(render(state, "json"))
    rows = list(csv.DictReader(io.StringIO(render(state, "csv"))))
    sarif = json.loads(render(state, "sarif"))
    root = ET.fromstring(render(state, "junit", today=TODAY))
    validate_sarif(sarif)

    assert document["omitted_without_signature"] == 3
    assert [row["signature"] for row in document["signatures"]] == [
        NASTY,
        HEALTH,
        DESIGNED,
        INFRA,
    ]
    assert [row["signature"] for row in rows] == [
        item["signature"] for item in document["signatures"]
    ]
    assert list(rows[0]) == list(CSV_COLUMNS)
    assert "\r" not in render(state, "csv")

    nasty = document["signatures"][0]
    assert nasty["bucket"] == "unknown"
    assert nasty["count"] == 3
    assert nasty["rerun_count"] == 2
    assert nasty["corroborated_count"] == 1
    assert nasty["first_seen"] == "2026-06-01"
    assert nasty["last_seen"] == "2026-08-01"
    assert nasty["jobs"] == ['unit "c"', "unit, a", "unit, b"]
    assert [item["date"] for item in nasty["occurrences"]] == [
        "2026-06-01",
        "2026-07-01",
        "2026-08-01",
    ]
    assert rows[0]["sample_run_id"] == nasty["occurrences"][-1]["run_id"]
    assert rows[0]["count"] == "3"
    assert rows[0]["sample_job_id"] == "42"

    health = document["signatures"][1]
    assert health["bucket"] == "test"
    assert health["count"] == 2
    assert health["rerun_count"] == 1
    assert health["corroborated_count"] == 1
    assert health["occurrences"][0]["job_id"] == "15"
    assert health["occurrences"][0]["oracle"] == "rerun"
    assert health["occurrences"][0]["url"].endswith("/runs/100/job/15")
    assert health["occurrences"][-1]["oracle"] == "corroborated"
    assert rows[1]["sample_run_id"] == "200"

    assert document["signatures"][2]["bucket"] == "designed"
    assert document["signatures"][3]["bucket"] == "infra"

    cases = root.findall("./testsuite/testcase")
    assert [case.get("name") for case in cases] == [
        item["signature"] for item in document["signatures"]
    ]
    assert cases[0].find("flakyFailure") is not None
    assert cases[0].find("skipped") is None
    assert cases[2].find("flakyFailure") is None
    assert cases[2].find("skipped") is not None
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "0"
    assert suite.get("skipped") == "1"
    assert suite.get("timestamp") == "2026-12-04T00:00:00Z"

    junit = render(state, "junit", today=TODAY)
    assert "<img" not in junit
    assert "&lt;img" in junit
    assert "&amp;" in junit

    results = sarif["runs"][0]["results"]
    assert results[0]["level"] == "warning"
    assert results[0]["kind"] == "review"
    assert results[2]["level"] == "none"
    assert results[2]["kind"] == "informational"
    assert results[3]["level"] == "note"
    assert results[1]["hostedViewerUri"].endswith("/runs/200/job/20")
    assert len(results[0]["relatedLocations"]) == 2
    assert "relatedLocations" not in results[2]
    want = hashlib.sha256(HEALTH.encode()).hexdigest()
    assert results[1]["ruleId"] == "flake/" + want[:16]
    assert results[1]["partialFingerprints"]["signatureSha256"] == want


def test_since_is_inclusive_and_drops_empty_signatures() -> None:
    state = _load()
    kept = json.loads(render(state, "json", since="2026-07-01"))
    assert kept["since"] == "2026-07-01"
    assert kept["omitted_without_signature"] == 0
    assert [row["signature"] for row in kept["signatures"]] == [
        NASTY,
        DESIGNED,
        HEALTH,
        INFRA,
    ]
    assert kept["signatures"][0]["count"] == 2
    assert kept["signatures"][0]["first_seen"] == "2026-07-01"
    assert kept["signatures"][2]["count"] == 1
    assert kept["signatures"][2]["corroborated_count"] == 1
    assert kept["signatures"][2]["rerun_count"] == 0

    boundary = json.loads(render(state, "json", since="2026-06-02"))
    health = next(row for row in boundary["signatures"] if row["signature"] == HEALTH)
    assert [item["date"] for item in health["occurrences"]] == [
        "2026-06-02",
        "2026-08-13",
    ]
    assert boundary["omitted_without_signature"] == 2

    later = json.loads(render(state, "json", since="2026-06-03"))
    health = next(row for row in later["signatures"] if row["signature"] == HEALTH)
    assert [item["date"] for item in health["occurrences"]] == ["2026-08-13"]

    only = json.loads(render(state, "json", since="2026-08-13"))
    assert [row["signature"] for row in only["signatures"]] == [HEALTH]
    assert only["signatures"][0]["count"] == 1

    empty = json.loads(render(state, "json", since="2026-12-01"))
    assert empty["signatures"] == []
    assert empty["omitted_without_signature"] == 0
    assert render(state, "csv", since="2026-12-01").strip().split(",") == list(CSV_COLUMNS)
    validate_sarif(json.loads(render(state, "sarif", since="2026-12-01")))
    root = ET.fromstring(render(state, "junit", since="2026-12-01", today=TODAY))
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "0"


def test_since_rejects_dates_that_would_sort_wrong() -> None:
    for bad in (
        "2026/06/01",
        "2026-6-01",
        "June 1",
        "2026-02-31",
        "2026-06-01T00:00:00Z",
        "",
    ):
        with pytest.raises(ExportError) as caught:
            render(_load(), "json", since=bad)
        assert caught.value.exit_code == 2
        assert "YYYY-MM-DD" in str(caught.value)


def test_render_does_not_mutate_the_corpus() -> None:
    state = _load()
    before = copy.deepcopy(state)
    for fmt in FORMATS:
        render(state, fmt, today=TODAY)
    assert state == before


def test_render_is_deterministic() -> None:
    state = _load()
    for fmt in FORMATS:
        assert render(state, fmt, today=TODAY) == render(state, fmt, today=TODAY)


def test_junit_timestamp_defaults_to_utc_today(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock:
        @staticmethod
        def now(tz: tzinfo | None = None) -> datetime:
            return datetime(2024, 5, 6, 12, 0, tzinfo=tz)

    monkeypatch.setattr("flaketriage.export.datetime", Clock)
    text = render({"flakes": []}, "junit")
    assert 'timestamp="2024-05-06T00:00:00Z"' in text
    assert "2024-05-06" not in render({"flakes": []}, "csv")


def test_opaque_ids_sort_as_text() -> None:
    state = _state(
        [
            _flake(run_id="3", job_id="1", date="2026-06-01"),
            _flake(run_id="20", job_id="9", date="2026-06-01"),
            _flake(run_id="20", job_id="10", date="2026-06-01"),
            _flake(run_id="10", job_id="1", date="2026-06-02"),
        ]
    )
    document = json.loads(render(state, "json"))
    got = [
        (item["date"], item["run_id"], item["job_id"])
        for item in document["signatures"][0]["occurrences"]
    ]
    assert got == [
        ("2026-06-01", "20", "10"),
        ("2026-06-01", "20", "9"),
        ("2026-06-01", "3", "1"),
        ("2026-06-02", "10", "1"),
    ]
    assert document["signatures"][0]["jobs"] == ["unit"]


def test_missing_oracle_is_rerun_and_unknown_oracle_is_kept() -> None:
    state = _state(
        [
            _flake(sig=HEALTH, run_id="1"),
            _flake(sig=INFRA, run_id="2", oracle="manual", job="other"),
        ]
    )
    document = json.loads(render(state, "json"))
    by_sig = {row["signature"]: row for row in document["signatures"]}
    assert by_sig[HEALTH]["rerun_count"] == 1
    assert by_sig[HEALTH]["occurrences"][0]["oracle"] == "rerun"
    assert by_sig[INFRA]["count"] == 1
    assert by_sig[INFRA]["rerun_count"] == 0
    assert by_sig[INFRA]["corroborated_count"] == 0
    assert by_sig[INFRA]["occurrences"][0]["oracle"] == "manual"


def test_blank_signatures_are_omitted_without_being_rewritten() -> None:
    kept = "not ok |N| trailing space "
    state = _state(
        [
            _flake(sig=None, run_id="1"),
            _flake(sig="", run_id="2"),
            _flake(sig="   ", run_id="3"),
            _flake(sig=12, run_id="4"),
            _flake(sig=kept, run_id="5"),
        ]
    )
    document = json.loads(render(state, "json"))
    assert document["omitted_without_signature"] == 4
    assert document["signatures"][0]["signature"] == kept


def test_missing_repo_uses_a_urn_and_an_empty_csv_url() -> None:
    state = {"flakes": [_flake()]}
    document = json.loads(render(state, "json"))
    assert document["repo"] is None
    assert document["signatures"][0]["occurrences"][0]["url"] == ""
    sarif = json.loads(render(state, "sarif"))
    uri = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"][
        "uri"
    ]
    assert uri == "urn:flaketriage:100:10"
    assert "hostedViewerUri" not in sarif["runs"][0]["results"][0]
    rows = list(csv.DictReader(io.StringIO(render(state, "csv"))))
    assert rows[0]["sample_url"] == ""
    assert rows[0]["repo"] == ""


def test_xml_roundtrip_keeps_markup_and_drops_illegal_controls() -> None:
    signature = 'not ok |N| bad\u0001name <x> & "q"\nnext'
    state = _state([_flake(sig=signature)])
    text = render(state, "junit", today=TODAY)
    assert "\u0001" not in text
    root = ET.fromstring(text)
    case = root.find("./testsuite/testcase")
    assert case is not None
    assert case.get("name") == 'not ok |N| bad\ufffdname <x> & "q"\nnext'
    failure = case.find("flakyFailure")
    assert failure is not None
    assert failure.get("type") == "test"
    assert signature.replace("\u0001", "\ufffd") in (failure.text or "")


def test_csv_quotes_commas_and_quotes() -> None:
    text = render(_load(), "csv")
    assert '"odd <img src=x onerror=alert(1)> & ""q"", end"' in text
    assert '"unit ""c""; unit, a; unit, b"' in text


def test_rule_id_collision_is_suffixed() -> None:
    assert assign_rule_ids(["a", "b", "c"], digest=lambda _text: "abcd") == [
        "flake/abcd",
        "flake/abcd-2",
        "flake/abcd-3",
    ]


def test_corrupt_records_name_the_flake() -> None:
    with pytest.raises(ExportError) as caught:
        render(_state([_flake(date="yesterday")]), "json")
    assert caught.value.exit_code == 1
    assert "yesterday" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render(_state([_flake(date="2026-02-31")]), "json")
    assert "2026-02-31" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render(_state([{"sig": HEALTH, "date": "2026-06-01"}]), "json")
    assert "missing run_id" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render({"flakes": "nope"}, "json")
    assert "not a list" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render({"flakes": ["nope"]}, "json")
    assert "non-object" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render([], "json")  # type: ignore[arg-type]
    assert "not an object" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render({"repo": 3, "flakes": []}, "json")
    assert "repo" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        render(_state([_flake()]), "xml")
    assert caught.value.exit_code == 2


def test_write_output_replaces_a_file_and_leaves_no_temp(tmp_path: Path) -> None:
    dest = tmp_path / "flakes.json"
    dest.write_text("old\n", encoding="utf-8")
    write_output("{}\n", str(dest))
    assert dest.read_text(encoding="utf-8") == "{}\n"
    assert list(tmp_path.iterdir()) == [dest]


def test_write_output_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    write_output("a,b\n", None)
    write_output("c,d\n", "-")
    captured = capsys.readouterr()
    assert captured.out == "a,b\nc,d\n"


def test_null_flakes_is_an_empty_export() -> None:
    document = json.loads(render({"repo": "acme/widgets", "flakes": None}, "json"))
    assert document["signatures"] == []
    assert document["omitted_without_signature"] == 0


def test_long_signature_stays_whole_in_json_and_is_shortened_in_sarif() -> None:
    signature = "not ok |N| " + ("x" * 500)
    state = _state([_flake(sig=signature)])
    document = json.loads(render(state, "json"))
    assert document["signatures"][0]["signature"] == signature
    sarif = json.loads(render(state, "sarif"))
    rule = sarif["runs"][0]["tool"]["driver"]["rules"][0]
    assert rule["fullDescription"]["text"] == signature
    assert rule["shortDescription"]["text"].endswith("...")
    assert len(rule["shortDescription"]["text"]) == 120
    message = sarif["runs"][0]["results"][0]["message"]["text"]
    assert message.endswith("...")
    assert signature not in message


def test_write_output_removes_the_temp_file_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_src: str, _dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("flaketriage.export.os.replace", boom)
    dest = tmp_path / "flakes.json"
    with pytest.raises(OSError, match="disk full"):
        write_output("{}\n", str(dest))
    assert list(tmp_path.iterdir()) == []


def test_write_output_rejects_a_missing_directory_or_a_directory(
    tmp_path: Path,
) -> None:
    with pytest.raises(ExportError) as caught:
        write_output("x\n", str(tmp_path / "missing" / "out.json"))
    assert caught.value.exit_code == 1
    assert "directory does not exist" in str(caught.value)

    with pytest.raises(ExportError) as caught:
        write_output("x\n", str(tmp_path))
    assert "directory" in str(caught.value)

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(ExportError):
        write_output("x\n", str(blocker / "out.json"))


def test_committed_corpus_exports_cleanly() -> None:
    path = REPO / "data" / "corpus.json"
    if not path.exists():
        pytest.skip("corpus is not in this tree")
    state = json.loads(path.read_text(encoding="utf-8"))
    before = copy.deepcopy(state)
    signatures = {
        flake["sig"]
        for flake in state["flakes"]
        if isinstance(flake.get("sig"), str) and flake["sig"].strip()
    }
    document = json.loads(render(state, "json"))
    assert {row["signature"] for row in document["signatures"]} == signatures
    pairs = [(row["count"], row["signature"]) for row in document["signatures"]]
    assert pairs == sorted(pairs, key=lambda item: (-item[0], item[1]))
    for row in document["signatures"]:
        dates = [item["date"] for item in row["occurrences"]]
        assert dates == sorted(dates)
        assert row["count"] == len(row["occurrences"])
        assert row["first_seen"] == dates[0]
        assert row["last_seen"] == dates[-1]
        assert row["rerun_count"] + row["corroborated_count"] <= row["count"]
    validate_sarif(json.loads(render(state, "sarif")))
    root = ET.fromstring(render(state, "junit", today=TODAY))
    assert len(root.findall("./testsuite/testcase")) == len(signatures)
    header = render(state, "csv").splitlines()[0]
    assert header.split(",") == list(CSV_COLUMNS)
    assert state == before
    report = build_report(state)
    omitted = sum(
        1
        for flake in state["flakes"]
        if not isinstance(flake.get("sig"), str) or not flake["sig"].strip()
    )
    assert report.omitted_without_signature == omitted
    assert omitted + sum(row.count for row in report.signatures) == len(state["flakes"])


def test_cli_export_of_a_missing_corpus_is_empty(capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage import cli

    assert cli.main(["export", "--format", "csv"]) == 0
    assert capsys.readouterr().out.splitlines() == [",".join(CSV_COLUMNS)]


def test_cli_export_reads_the_corpus(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage import cli
    from flaketriage.store import save_state

    save_state(
        {
            "repo": "acme/widgets",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "100",
                    "job_id": 15,
                    "job": "int remote",
                    "date": "2026-06-02",
                    "sig": HEALTH,
                }
            ],
        }
    )
    before = (workspace / "data" / "corpus.json").read_bytes()
    assert cli.main(["export", "--format", "json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["repo"] == "acme/widgets"
    assert document["signatures"][0]["signature"] == HEALTH
    assert document["signatures"][0]["occurrences"][0]["job_id"] == "15"
    assert (workspace / "data" / "corpus.json").read_bytes() == before


def test_cli_export_honours_data_dir_since_and_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage import cli

    chosen = tmp_path / "chosen"
    data = chosen / "data"
    data.mkdir(parents=True)
    corpus = {
        "repo": "o/r",
        "workflow": "ci.yml",
        "runs": {},
        "flakes": [
            {
                "run_id": "9",
                "job_id": "3",
                "job": "unit",
                "date": "2026-08-01",
                "sig": HEALTH,
            },
            {
                "run_id": "8",
                "job_id": "2",
                "job": "unit",
                "date": "2026-01-01",
                "sig": HEALTH,
            },
        ],
    }
    (data / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
    dest = chosen / "flakes.csv"
    code = cli.main(
        [
            "--data-dir",
            str(chosen),
            "export",
            "--format",
            "csv",
            "--since",
            "2026-08-01",
            "-o",
            str(dest),
        ]
    )
    assert code == 0
    text = dest.read_text(encoding="utf-8")
    assert "2026-01-01" not in text
    assert "2026-08-01" in text
    assert "o/r" in text
    assert capsys.readouterr().out == ""


def test_cli_export_usage_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage import cli

    assert cli.main(["export", "-h"]) == 0
    help_text = capsys.readouterr().out
    assert "--since" in help_text
    assert "sarif" in help_text

    assert cli.main(["export"]) == 2
    assert "--format" in capsys.readouterr().err
    assert cli.main(["export", "--format", "nope"]) == 2
    assert cli.main(["export", "--format", "json", "--since", "2026-02-31"]) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_cli_export_reports_an_os_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from flaketriage import cli

    def boom(_src: str, _dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("flaketriage.export.os.replace", boom)
    assert cli.main(["export", "--format", "json", "-o", str(tmp_path / "out.json")]) == 1
    assert "disk full" in capsys.readouterr().err


def test_run_rejects_a_missing_format(capsys: pytest.CaptureFixture[str]) -> None:
    from flaketriage.commands.export import run

    assert run(argparse.Namespace(since=None, format=None, output=None)) == 2
    assert "missing --format" in capsys.readouterr().err


def test_cli_export_reports_a_bad_path_and_a_bad_corpus(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flaketriage import cli

    assert (
        cli.main(["export", "--format", "json", "-o", str(workspace / "missing" / "out.json")]) == 1
    )
    assert "directory does not exist" in capsys.readouterr().err

    data = workspace / "data"
    data.mkdir()
    (data / "corpus.json").write_text("{", encoding="utf-8")
    assert cli.main(["export", "--format", "json"]) == 1
    assert "JSON" in capsys.readouterr().err
