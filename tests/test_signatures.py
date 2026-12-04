import unittest
from pathlib import Path

from flaketriage.signatures import find_failure, normalise

FIX = Path(__file__).parent / "fixtures" / "logs"


def _fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class TestMarkers(unittest.TestCase):
    def test_bats_failure_found(self) -> None:
        got = find_failure(_fixture("bats_healthcheck.log"))
        self.assertTrue(got.startswith("not ok 212"))

    def test_ginkgo_failure_found(self) -> None:
        got = find_failure(_fixture("ginkgo_prune.log"))
        self.assertIn("[FAIL]", got)

    def test_make_gate_found(self) -> None:
        got = find_failure(_fixture("make_gate.log"))
        self.assertIn("make: ***", got)

    def test_expected_error_is_not_a_marker(self) -> None:
        # a negative test printing "Error:" must never produce a signature -
        # a greedy grep once invented a top flake out of exactly this log
        self.assertEqual(find_failure(_fixture("negative_test_trap.log")), "")


class TestNormalise(unittest.TestCase):
    def test_bats_volatile_parts(self) -> None:
        a = normalise("not ok 212 |220| podman healthcheck in 15635ms")
        b = normalise("not ok 47 |220| podman healthcheck in 9008ms")
        self.assertEqual(a, b)
        self.assertEqual(a, "not ok |N| podman healthcheck")

    def test_hashes_and_ips(self) -> None:
        got = normalise("[FAIL] x cannot bind tcp 10.88.0.2:41545 id deadbeefdeadbeef")
        self.assertNotIn("41545", got)
        self.assertNotIn("10.88.0.2", got)
        self.assertNotIn("deadbeef", got)

    def test_make_target_collapsed(self) -> None:
        got = normalise("make: *** [Makefile:775: tests-included] Error 1")
        self.assertEqual(got, "make: *** [TARGET] Error 1")

    def test_file_line_refs_stay_distinct(self) -> None:
        # the port rule used to eat any :NNNN, collapsing different failures
        a = normalise("#| FAIL: command failed at helpers.bash:1234 in setup")
        b = normalise("#| FAIL: command failed at helpers.bash:9876 in setup")
        self.assertNotEqual(a, b)

    def test_ip_ports_still_collapse(self) -> None:
        a = normalise("cannot bind tcp 10.88.0.2:41545")
        b = normalise("cannot bind tcp 10.88.0.3:39112")
        self.assertEqual(a, b)


class TestFindFailure(unittest.TestCase):
    def test_infra_line_when_no_marker(self) -> None:
        text = (
            "Fatal error: retrieved architecture x86_64 does not match target architecture arm64\n"
        )
        self.assertIn("retrieved architecture", find_failure(text))

    def test_framework_marker_beats_an_earlier_infra_line(self) -> None:
        # pattern order, not position in the file: markers are tried first
        text = (
            "retrieved architecture x86_64 does not match target\nnot ok 1 |2| podman healthcheck\n"
        )
        self.assertTrue(find_failure(text).startswith("not ok"))
