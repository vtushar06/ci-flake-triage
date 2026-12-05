"""JUnit producers, and the entity-expansion guard around xml.etree."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from flaketriage.testreport.errors import ReportError, ReportSecurityError
from flaketriage.testreport.junit import parse_junit
from flaketriage.testreport.limits import Limits
from flaketriage.testreport.messages import fingerprint
from flaketriage.testreport.model import pytest_junit_identity, pytest_node_identity
from flaketriage.testreport.parse import parse_path

PYTEST = b"""<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" skipped="2" tests="4" time="0.05">
    <testcase classname="tests.test_widget" name="test_ok" file="tests/test_widget.py" line="10" time="0.001"/>
    <testcase classname="tests.test_widget" name="test_race" file="tests/test_widget.py" line="18" time="0.02">
      <failure message="AssertionError: port 1234 not open">tests/test_widget.py:19: AssertionError: port 1234 not open</failure>
    </testcase>
    <testcase classname="tests.test_widget" name="test_skip" file="tests/test_widget.py" line="30" time="0">
      <skipped type="pytest.skip" message="needs network"/>
    </testcase>
    <testcase classname="tests.test_widget.TestGroup" name="test_known[linux]" file="tests/test_widget.py" line="40" time="0">
      <skipped type="pytest.xfail" message="upstream"/>
    </testcase>
  </testsuite>
</testsuites>
"""

SUREFIRE_FLAKY = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.example.WidgetTest" time="0.3" tests="1" errors="0" skipped="0" failures="0">
  <testcase name="flips" classname="com.example.WidgetTest" time="0.2">
    <flakyFailure message="race" type="java.lang.AssertionError"><![CDATA[java.lang.AssertionError: race
\tat com.example.WidgetTest.flips(WidgetTest.java:40)]]></flakyFailure>
  </testcase>
</testsuite>
"""

SUREFIRE_RERUN = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.example.WidgetTest" tests="1" failures="1" errors="0" skipped="0">
  <testcase name="stays" classname="com.example.WidgetTest" time="0.2">
    <rerunFailure message="first" type="java.lang.AssertionError">first</rerunFailure>
    <failure message="second" type="java.lang.AssertionError">second</failure>
  </testcase>
</testsuite>
"""

GRADLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.example.WidgetTest" tests="2" failures="1" errors="0" skipped="0" time="0.042">
  <testcase name="keepsGoing()" classname="com.example.WidgetTest" time="0.01"/>
  <testcase name="dropsUpdate()" classname="com.example.WidgetTest" time="0.02">
    <failure message="java.lang.AssertionError: dropped" type="java.lang.AssertionError">java.lang.AssertionError: dropped
\tat com.example.WidgetTest.dropsUpdate(WidgetTest.java:20)</failure>
  </testcase>
</testsuite>
"""

JEST = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="jest tests">
  <testsuite name="auth" tests="2" failures="1" errors="0" skipped="0">
    <testcase classname="auth login" name="rejects a bad password" time="0.01" file="auth/login.test.ts">
      <failure message="Error: expected 401">Error: expected 401
    at Object.&lt;anonymous&gt; (auth/login.test.ts:12:5)</failure>
    </testcase>
    <testcase classname="auth login" name="accepts a good password" time="0.004" file="auth/login.test.ts"/>
  </testsuite>
</testsuites>
"""

CTEST = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="CTest" tests="3" failures="1" skipped="1">
  <testcase name="widget.basic" classname="demo" time="0.1" status="run">
    <properties>
      <property name="cmake_labels" value="unit,nightly"/>
    </properties>
    <system-out>passed output that must not become the message</system-out>
  </testcase>
  <testcase name="widget.race" classname="demo" time="0.2" status="fail">
    <failure message="Exit code 0x8" type="failure">timeout waiting</failure>
  </testcase>
  <testcase name="widget.skip" classname="demo" time="0" status="notrun">
    <skipped message="Disabled"/>
  </testcase>
</testsuite>
"""


def test_pytest_junit_matches_the_nodeid() -> None:
    document = parse_junit(io.BytesIO(PYTEST))
    by_name = {result.name: result for result in document.results}
    assert by_name["test_ok"].key == "pytest:tests/test_widget.py::test_ok"
    assert by_name["test_ok"].status == "passed"
    assert by_name["test_race"].status == "failed"
    assert "port 1234 not open" in by_name["test_race"].message
    assert by_name["test_skip"].status == "skipped"
    known = by_name["test_known"]
    assert known.status == "xfailed"
    assert known.parameters == "linux"
    assert known.key == "pytest:tests/test_widget.py::TestGroup::test_known[linux]"
    node_suite, node_name, node_params, _file, node_key = pytest_node_identity(
        "tests/test_widget.py::TestGroup::test_known[linux]"
    )
    assert (node_suite, node_name, node_params, node_key) == (
        known.suite,
        known.name,
        known.parameters,
        known.key,
    )


def test_absolute_pytest_path_uses_the_classname_suffix() -> None:
    xml = b"""<testsuite name="pytest">
      <testcase classname="tests.test_widget.TestGroup" name="test_ok"
        file="/home/runner/work/repo/tests/test_widget.py" line="4" time="0.1"/>
    </testsuite>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert result.key == "pytest:tests/test_widget.py::TestGroup::test_ok"
    suite, _name, _params, file, key = pytest_junit_identity(
        "tests.test_widget", "test_ok", "tests\\test_widget.py"
    )
    assert file == "tests/test_widget.py"
    assert key == "pytest:tests/test_widget.py::test_ok"
    assert suite == "tests/test_widget.py"


def test_surefire_flaky_failure_is_a_pass_with_the_message() -> None:
    result = parse_junit(io.BytesIO(SUREFIRE_FLAKY)).results[0]
    assert result.variant == "surefire"
    assert result.framework == "java"
    assert result.status == "passed"
    assert result.intra_flake is True
    assert result.key == "java:com.example.WidgetTest#flips"
    assert "race" in result.message
    assert result.message_type == "java.lang.AssertionError"


def test_surefire_rerun_that_still_fails_is_not_a_flake() -> None:
    result = parse_junit(io.BytesIO(SUREFIRE_RERUN)).results[0]
    assert result.status == "failed"
    assert result.intra_flake is False
    assert "first" in result.message
    assert "second" in result.message


def test_gradle_parentheses_share_surefires_key() -> None:
    results = parse_junit(io.BytesIO(GRADLE)).results
    assert [result.variant for result in results] == ["gradle", "gradle"]
    assert results[0].status == "passed"
    assert results[0].key == "java:com.example.WidgetTest#keepsGoing"
    failed = results[1]
    assert failed.status == "failed"
    assert failed.key == "java:com.example.WidgetTest#dropsUpdate"
    assert "dropped" in failed.message


def test_parameterised_java_name_stays_distinct() -> None:
    xml = b"""<testsuite>
      <testcase name="foo(String)" classname="com.example.WidgetTest">
        <failure message="no" type="java.lang.AssertionError">no</failure>
      </testcase>
    </testsuite>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert result.key == "java:com.example.WidgetTest#foo(String)"
    assert result.parameters == ""


def test_jest_keeps_the_describe_path_and_unescapes_text() -> None:
    results = parse_junit(io.BytesIO(JEST)).results
    failed = results[0]
    assert failed.variant == "jest"
    assert failed.status == "failed"
    assert failed.key == "jest:auth/login.test.ts::auth login::rejects a bad password"
    assert "<anonymous>" in failed.message
    assert results[1].status == "passed"
    assert results[1].message == ""


def test_ctest_status_labels_and_stdout_on_a_pass() -> None:
    results = parse_junit(io.BytesIO(CTEST)).results
    assert results[0].variant == "ctest"
    assert results[0].status == "passed"
    assert results[0].message == ""
    assert results[0].labels == ("unit", "nightly")
    assert results[0].key == "ctest:demo::widget.basic"
    assert results[1].status == "failed"
    assert "timeout waiting" in results[1].message
    assert results[2].status == "skipped"
    assert results[2].message == "Disabled"


def test_ctest_fail_without_a_failure_element_uses_stderr() -> None:
    xml = b"""<testsuite>
      <testcase name="widget.race" classname="demo" status="fail">
        <system-err>race detail</system-err>
      </testcase>
    </testsuite>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert result.status == "failed"
    assert result.message == "race detail"


def test_namespaced_junit_and_nested_suites() -> None:
    xml = b"""<?xml version="1.0"?>
    <ns:testsuites xmlns:ns="urn:example">
      <ns:testsuite name="outer">
        <ns:testsuite name="inner">
          <testcase classname="a.b" name="t"/>
        </ns:testsuite>
      </ns:testsuite>
    </ns:testsuites>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert result.name == "t"
    assert result.key == "java:a.b#t"


def test_empty_testcase_is_skipped() -> None:
    document = parse_junit(io.BytesIO(b"<testsuite><testcase/></testsuite>"))
    assert document.results == ()
    assert document.warnings


def test_invalid_time_and_line_are_dropped() -> None:
    xml = b"""<testsuite name="pytest">
      <testcase classname="t" name="n" file="t.py" time="-1" line="nope"/>
    </testsuite>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert result.duration_s is None
    assert result.line is None


def test_failure_body_is_capped() -> None:
    body = "A" * 5000
    xml = (
        f'<testsuite><testcase name="t" classname="a.B"><failure message="m">{body}</failure>'
        f"</testcase></testsuite>"
    ).encode()
    limits = Limits(max_capture_chars=100, max_message_chars=80)
    result = parse_junit(io.BytesIO(xml), limits).results[0]
    assert result.truncated is True
    assert len(result.message) <= 80
    assert result.message.startswith("m") or result.message.startswith("A")


def test_passing_system_out_is_not_stored() -> None:
    xml = b"""<testsuite><testcase name="t" classname="a.B">
      <system-out>SHOULD NOT APPEAR</system-out>
    </testcase></testsuite>"""
    assert parse_junit(io.BytesIO(xml)).results[0].message == ""


def test_byte_at_a_time_still_parses() -> None:
    class Slow:
        def __init__(self, data: bytes) -> None:
            self.data = data
            self.index = 0

        def read(self, size: int = -1) -> bytes:
            if self.index >= len(self.data):
                return b""
            take = 1 if size else 0
            if size is None or size < 0:
                take = len(self.data) - self.index
            chunk = self.data[self.index : self.index + take]
            self.index += len(chunk)
            return chunk

    xml = b'<?xml version="1.0"?><!-- note --><testsuite><testcase classname="a.B" name="t"/></testsuite>'
    result = parse_junit(Slow(xml)).results[0]  # type: ignore[arg-type]
    assert result.key == "java:a.B#t"


def test_comment_containing_doctype_is_text_not_a_dtd() -> None:
    xml = b"""<?xml version="1.0"?>
    <!-- <!DOCTYPE foo [<!ENTITY x "y">]> -->
    <testsuite><testcase name="t"><failure><![CDATA[<!DOCTYPE foo>]]></failure></testcase></testsuite>"""
    result = parse_junit(io.BytesIO(xml)).results[0]
    assert "<!DOCTYPE foo>" in result.message


def test_doctype_is_rejected_before_entities_expand() -> None:
    bomb = b"""<?xml version="1.0"?>
    <!DOCTYPE lolz [
      <!ENTITY lol "lol">
      <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
    ]>
    <testsuite>&lol2;</testsuite>"""
    with pytest.raises(ReportSecurityError):
        parse_junit(io.BytesIO(bomb))


def test_external_and_parameter_entities_are_rejected() -> None:
    external = b"""<?xml version="1.0"?>
    <!DOCTYPE foo SYSTEM "http://example.invalid/evil.dtd"><testsuite name="a"/>"""
    parameter = b"""<?xml version="1.0"?>
    <!DOCTYPE foo [<!ENTITY % d SYSTEM "http://example.invalid/evil.dtd"> %d;]><testsuite/>"""
    for payload in (external, parameter):
        with pytest.raises(ReportSecurityError):
            parse_junit(io.BytesIO(payload))


def test_utf16_document_parses_and_a_utf16_doctype_does_not() -> None:
    xml = '<?xml version="1.0"?><testsuite><testcase classname="a.B" name="t"/></testsuite>'
    result = parse_junit(io.BytesIO(xml.encode("utf-16"))).results[0]
    assert result.name == "t"
    bad = '<?xml version="1.0"?><!DOCTYPE foo><testsuite/>'
    with pytest.raises(ReportSecurityError):
        parse_junit(io.BytesIO(bad.encode("utf-16")))


def test_prolog_cap_and_depth_cap() -> None:
    comment = b"<!-- " + (b"x" * 50) + b" -->"
    xml = b"<?xml version='1.0'?>" + comment + b"<testsuite/>"
    with pytest.raises(ReportSecurityError):
        parse_junit(io.BytesIO(xml), Limits(max_prolog_bytes=40, max_bytes=10_000))
    nested = b"<testsuite>" * 60 + b"<testcase name='t'/>" + b"</testsuite>" * 60
    document = parse_junit(io.BytesIO(nested), Limits(max_depth=8, max_bytes=10_000))
    assert document.truncated is True
    assert document.results == ()


def test_case_cap_keeps_what_it_already_parsed() -> None:
    cases = b"".join(f'<testcase classname="a.B" name="t{index}"/>'.encode() for index in range(5))
    document = parse_junit(
        io.BytesIO(b"<testsuite>" + cases + b"</testsuite>"), Limits(max_cases=2)
    )
    assert len(document.results) == 2
    assert document.truncated is True


def test_malformed_xml_is_an_error() -> None:
    with pytest.raises(ReportError, match="invalid XML"):
        parse_junit(io.BytesIO(b"<testsuite><testcase></testsuite>"))


def test_builtin_entities_still_expand() -> None:
    xml = b'<testsuite><testcase name="t"><failure message="a &lt; b">x &amp; y</failure></testcase></testsuite>'
    message = parse_junit(io.BytesIO(xml)).results[0].message
    assert "a < b" in message
    assert "x & y" in message


def test_fingerprint_hides_paths_and_keeps_the_assertion() -> None:
    left = fingerprint("AssertionError: assert 1 == 2 at /tmp/pytest-of-a/pytest-1/test_a.py:10")
    right = fingerprint("AssertionError: assert 1 == 2 at /tmp/pytest-of-b/pytest-9/test_a.py:99")
    other = fingerprint("AssertionError: assert 1 == 3 at /tmp/pytest-of-a/pytest-1/test_a.py:10")
    assert left == right
    assert left != other
    assert "<PATH>" in left
    assert "1 == 2" in left


def test_zip_member_selection_skips_directories(tmp_path: Path) -> None:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("nested/", "")
        archive.writestr("nested/junit.xml", PYTEST)
        archive.writestr("readme.txt", "nope")
    path = tmp_path / "reports.zip"
    path.write_bytes(payload.getvalue())
    parsed = parse_path(path, members=("junit.xml",))
    assert len(parsed) == 1
    assert parsed[0].member == "nested/junit.xml"
    assert parsed[0].results[0].status == "passed"
    with pytest.raises(ReportError, match="no member"):
        parse_path(path, members=("missing.xml",))
