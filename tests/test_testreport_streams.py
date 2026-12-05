"""go test -json, both pytest JSON reports, and the sniffer."""

from __future__ import annotations

import io
import json

import pytest
from flaketriage.testreport.errors import ReportError, ReportLimitError
from flaketriage.testreport.gotest import parse_gotest
from flaketriage.testreport.jsonstream import OVERFLOW, iter_object_fields
from flaketriage.testreport.limits import Limits
from flaketriage.testreport.parse import parse_stream
from flaketriage.testreport.pytestjson import parse_pytest_json, parse_pytest_log
from flaketriage.testreport.sniff import sniff


def _go(*events: dict[str, object]) -> bytes:
    return ("".join(json.dumps(event) + "\n" for event in events)).encode()


def test_parallel_go_tests_keep_their_own_output() -> None:
    document = parse_gotest(
        io.BytesIO(
            _go(
                {"Action": "run", "Package": "p", "Test": "TestA"},
                {"Action": "run", "Package": "p", "Test": "TestB"},
                {"Action": "output", "Package": "p", "Test": "TestA", "Output": "a-line\n"},
                {
                    "Action": "output",
                    "Package": "p",
                    "Test": "TestB",
                    "Output": "--- FAIL: TestB\nboom\n",
                },
                {"Action": "pass", "Package": "p", "Test": "TestA", "Elapsed": 0.1},
                {"Action": "fail", "Package": "p", "Test": "TestB", "Elapsed": 0.2},
                {"Action": "fail", "Package": "p", "Elapsed": 0.3},
            )
        )
    )
    by_name = {result.name: result for result in document.results}
    assert by_name["TestA"].status == "passed"
    assert by_name["TestA"].message == ""
    assert by_name["TestB"].status == "failed"
    assert "boom" in by_name["TestB"].message
    assert "a-line" not in by_name["TestB"].message
    # The package failed because TestB failed, so there is no second row.
    assert "__package__" not in by_name


def test_subtest_and_a_later_rerun_are_separate_executions() -> None:
    document = parse_gotest(
        io.BytesIO(
            _go(
                {"Action": "run", "Package": "p", "Test": "TestA/sub"},
                {
                    "Action": "output",
                    "Package": "p",
                    "Test": "TestA/sub",
                    "Output": "--- FAIL: TestA/sub\nno\n",
                },
                {"Action": "fail", "Package": "p", "Test": "TestA/sub", "Elapsed": 0.01},
                {"Action": "run", "Package": "p", "Test": "TestA/sub"},
                {"Action": "pass", "Package": "p", "Test": "TestA/sub", "Elapsed": 0.02},
                {"Action": "pass", "Package": "p"},
            )
        )
    )
    tests = [result for result in document.results if result.name == "TestA/sub"]
    assert [result.status for result in tests] == ["failed", "passed"]
    assert [result.ordinal for result in tests] == [0, 1]
    assert tests[0].key == "go:p::TestA/sub"
    parsed = parse_stream(
        io.BytesIO(
            _go(
                {"Action": "run", "Package": "p", "Test": "TestA/sub"},
                {"Action": "fail", "Package": "p", "Test": "TestA/sub"},
                {"Action": "run", "Package": "p", "Test": "TestA/sub"},
                {"Action": "pass", "Package": "p", "Test": "TestA/sub"},
            )
        )
    )
    assert all(result.intra_flake for result in parsed.results)


def test_build_failure_then_package_pass_uses_the_package_key() -> None:
    failed = parse_gotest(
        io.BytesIO(
            _go(
                {"Action": "build-output", "Package": "p", "Output": "compile error\n"},
                {"Action": "build-fail", "Package": "p", "FailedBuild": "p"},
            )
        )
    )
    assert failed.results[0].key == "go:p::__package__"
    assert failed.results[0].status == "error"
    assert "compile error" in failed.results[0].message
    passed = parse_gotest(io.BytesIO(_go({"Action": "pass", "Package": "p", "Elapsed": 0.1})))
    assert passed.results[0].status == "passed"
    assert passed.results[0].key == failed.results[0].key


def test_package_failure_without_tests_is_kept() -> None:
    document = parse_gotest(
        io.BytesIO(
            _go(
                {"Action": "output", "Package": "p", "Output": "TestMain failed\n"},
                {"Action": "fail", "Package": "p"},
            )
        )
    )
    assert document.results[0].status == "error"
    assert "TestMain" in document.results[0].message


def test_go_skips_benchmarks_and_malformed_lines() -> None:
    raw = _go(
        {"Action": "bench", "Package": "p", "Test": "BenchmarkX"},
        {"Action": "skip", "Package": "p", "Test": "TestS", "Elapsed": 0},
    )
    raw += b"not json\n"
    raw += b"[]\n"
    document = parse_gotest(io.BytesIO(raw))
    assert [result.status for result in document.results] == ["skipped"]
    assert any("benchmark" in warning for warning in document.warnings)
    assert any("malformed" in warning for warning in document.warnings)


def test_go_output_tail_survives_a_long_log() -> None:
    noise = "x" * 80 + "\n"
    document = parse_gotest(
        io.BytesIO(
            _go(
                {"Action": "run", "Package": "p", "Test": "TestA"},
                {"Action": "output", "Package": "p", "Test": "TestA", "Output": noise},
                {
                    "Action": "output",
                    "Package": "p",
                    "Test": "TestA",
                    "Output": "--- FAIL: TestA\nlate\n",
                },
                {"Action": "fail", "Package": "p", "Test": "TestA", "Elapsed": 1},
            )
        ),
        Limits(max_output_head=10, max_output_tail=40),
    )
    assert document.results[0].truncated is True
    assert "late" in document.results[0].message


def test_go_line_cap_and_unfinished_test() -> None:
    raw = b'{"Action":"run","Package":"p","Test":"T"}\n' + (b"x" * 80) + b"\n"
    document = parse_gotest(io.BytesIO(raw), Limits(max_line_bytes=60, max_bytes=10_000))
    assert document.truncated is True
    assert any("no pass" in warning for warning in document.warnings)


def test_pytest_json_ignores_a_nested_tests_key_and_reads_phases() -> None:
    body = {
        "created": 1.5,
        "environment": {"tests": [{"nodeid": "not-a-real-test"}], "noise": "x" * 2000},
        "summary": {"total": 9, "failed": 1, "passed": 1, "skipped": 1},
        "tests": [
            {
                "nodeid": "tests/test_a.py::test_ok",
                "lineno": 4,
                "outcome": "passed",
                "setup": {"duration": 0.01, "outcome": "passed"},
                "call": {"duration": 0.02, "outcome": "passed"},
            },
            {
                "nodeid": "tests/test_a.py::test_bad",
                "outcome": "failed",
                "call": {
                    "duration": 0.2,
                    "outcome": "failed",
                    "crash": {"message": "AssertionError: boom", "lineno": 9},
                    "longrepr": "AssertionError: boom\nassert 1 == 2",
                },
            },
            {
                "nodeid": "tests/test_a.py::test_x",
                "outcome": "skipped",
                "keywords": ["xfail"],
                "setup": {"outcome": "skipped", "longrepr": "reason", "wasxfail": "reason"},
            },
        ],
        "collectors": [
            {"nodeid": "tests/test_a.py", "outcome": "passed"},
            {"nodeid": "tests/test_missing.py", "outcome": "failed", "longrepr": "import boom"},
        ],
    }
    document = parse_pytest_json(io.BytesIO(json.dumps(body).encode()))
    keys = [result.key for result in document.results]
    assert "pytest:not-a-real-test" not in keys
    assert "pytest:tests/test_a.py::test_bad" in keys
    failed = next(result for result in document.results if result.name == "test_bad")
    assert failed.status == "failed"
    assert "assert 1 == 2" in failed.message
    assert failed.duration_s == 0.2
    xfailed = next(result for result in document.results if result.name == "test_x")
    assert xfailed.status == "xfailed"
    collected = next(result for result in document.results if result.name == "__collect__")
    assert collected.status == "error"
    assert collected.key == "pytest:tests/test_missing.py::__collect__"
    assert any("summary" in warning for warning in document.warnings)


def test_pytest_json_setup_error_and_rerun_outcome() -> None:
    body = {
        "tests": [
            {
                "nodeid": "t.py::test_a",
                "outcome": "error",
                "setup": {"outcome": "failed", "longrepr": "fixture exploded"},
            },
            {"nodeid": "t.py::test_a", "outcome": "rerun", "call": {"longrepr": "flaky"}},
        ]
    }
    document = parse_pytest_json(io.BytesIO(json.dumps(body).encode()))
    assert [result.status for result in document.results] == ["error", "failed"]
    assert "fixture exploded" in document.results[0].message


def test_pytest_json_element_over_the_cap_is_skipped() -> None:
    body = json.dumps(
        {
            "tests": [
                {"nodeid": "t.py::test_a", "outcome": "failed", "call": {"longrepr": "Z" * 5000}}
            ]
        }
    )
    document = parse_pytest_json(
        io.BytesIO(body.encode()), Limits(max_element_bytes=200, max_bytes=20_000)
    )
    assert document.results == ()
    assert document.truncated is True


def test_pytest_log_folds_phases_and_a_rerun() -> None:
    lines = [
        {"$report_type": "SessionStart"},
        {
            "$report_type": "CollectReport",
            "nodeid": "t.py",
            "outcome": "failed",
            "longrepr": "collect",
        },
        {
            "$report_type": "TestReport",
            "nodeid": "t.py::test_a",
            "when": "setup",
            "outcome": "passed",
            "duration": 0.01,
            "location": ["t.py", 3, "test_a"],
        },
        {
            "$report_type": "TestReport",
            "nodeid": "t.py::test_a",
            "when": "call",
            "outcome": "failed",
            "duration": 0.2,
            "longrepr": "AssertionError: no",
        },
        {
            "$report_type": "TestReport",
            "nodeid": "t.py::test_a",
            "when": "teardown",
            "outcome": "passed",
            "duration": 0.01,
        },
        {
            "$report_type": "TestReport",
            "nodeid": "t.py::test_a",
            "when": "setup",
            "outcome": "skipped",
            "wasxfail": "known",
            "duration": 0,
        },
        {"$report_type": "Weird", "nodeid": "nope"},
        "not-json",
    ]
    raw = "".join(
        (json.dumps(line) if not isinstance(line, str) else line) + "\n" for line in lines
    )
    document = parse_pytest_log(io.BytesIO(raw.encode()))
    assert document.results[0].name == "__collect__"
    assert document.results[0].format == "pytest-log"
    tests = [result for result in document.results if result.name == "test_a"]
    assert [result.status for result in tests] == ["failed", "xfailed"]
    assert tests[0].line == 3
    assert tests[0].duration_s == 0.22
    assert any("unrecognised" in warning for warning in document.warnings)
    assert any("malformed" in warning for warning in document.warnings)


def test_sniff_distinguishes_the_four_formats() -> None:
    assert sniff(b'{"Action":"run","Package":"p","Test":"T"}\n') == "gotest"
    assert sniff(b'{"$report_type":"SessionStart"}\n') == "pytest-log"
    assert (
        sniff(b'{\n  "tests": [{"nodeid": "t.py::test_a", "outcome": "passed"}]\n}\n')
        == "pytest-json"
    )
    assert sniff(b'<?xml version="1.0"?><testsuite name="pytest"></testsuite>') == "junit"
    assert sniff(b"hello") is None
    assert sniff(b"") is None
    utf16 = '<?xml version="1.0"?><testsuite/>'.encode("utf-16")
    assert sniff(utf16) == "junit"


def test_auto_dispatch_and_a_forced_mismatch() -> None:
    parsed = parse_stream(io.BytesIO(b'{"Action":"pass","Package":"p","Test":"T"}\n'))
    assert parsed.format == "gotest"
    assert parsed.results[0].status == "passed"
    with pytest.raises(ReportError):
        parse_stream(io.BytesIO(b"not a report"))
    with pytest.raises(ReportError):
        parse_stream(io.BytesIO(b"<testsuite>"), fmt="junit")


def test_json_reader_rejects_truncated_and_deep_documents() -> None:
    with pytest.raises(ReportError):
        list(
            iter_object_fields(
                io.BytesIO(b'{"tests":'),
                keep=frozenset(),
                arrays=frozenset({"tests"}),
                max_bytes=1000,
                max_element=1000,
                max_depth=8,
            )
        )
    nested = "[" * 80 + "1" + "]" * 80
    payload = b'{"blob": ' + nested.encode() + b"}"
    with pytest.raises(ReportLimitError):
        list(
            iter_object_fields(
                io.BytesIO(payload),
                keep=frozenset({"blob"}),
                arrays=frozenset(),
                max_bytes=10_000,
                max_element=10_000,
                max_depth=4,
            )
        )


def test_json_reader_overflow_sentinel_and_trailing_comma() -> None:
    payload = b'{"tests": ["' + (b"A" * 50) + b'"], "n": 1,}'
    found = list(
        iter_object_fields(
            io.BytesIO(payload),
            keep=frozenset({"n"}),
            arrays=frozenset({"tests"}),
            max_bytes=1000,
            max_element=10,
            max_depth=8,
        )
    )
    assert found[0] == ("tests", OVERFLOW)
    assert found[1] == ("n", 1)
