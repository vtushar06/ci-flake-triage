import unittest
from pathlib import Path

import pytest
from flaketriage.classify import classify
from flaketriage.profile import clear_cache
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


# Raw lines taken from the corpus, the signature that was stored for them,
# and the bucket. Podman has to keep producing these.
CORPUS = [
    (
        "not ok 212 |220| podman healthcheck in 15635ms",
        "not ok |N| podman healthcheck",
        "test",
    ),
    (
        "not ok 316 |420| podman run --cgroups=disabled keeps the current cgroup in 3107ms",
        "not ok |N| podman run --cgroups=disabled keeps the current cgroup",
        "test",
    ),
    (
        "not ok 302 [500] podman network reload in 730ms",
        "not ok [N] podman network reload",
        "test",
    ),
    (
        (
            "not ok 343 [10-images] pullProgress reports sha256:"
            "d684db2c15374e8c5797c138c5211bb8a0db426663c34042f14ff91519c4ba06 "
            "as progressComponentID"
        ),
        "not ok [10-images] pullProgress reports sha256:<HASH> as progressComponentID",
        "test",
    ),
    ("make: *** [Makefile:775: tests-included] Error 1", "make: *** [TARGET] Error 1", "designed"),
    ("make: *** [tmp-bin/vfkit] Error 56", "make: *** [TARGET] Error 56", "designed"),
    (
        "[FAIL] Podman prune [It] podman system prune --build clean up after terminated build",
        "[FAIL] Podman prune [It] podman system prune --build clean up after terminated build",
        "test",
    ),
]

TOP = [
    ("make: *** [TARGET] Error 1", "designed"),
    ("make: *** [TARGET] Error 60", "designed"),
    ("not ok |N| podman healthcheck", "test"),
    ("[FAIL] run cp commands [DeferCleanup (Each)] podman cp", "test"),
    ("[FAIL] Podman rmi [It] podman image rm - concurrent with shared layers", "test"),
    (
        "[FAIL] podman machine init [It] machine init with cpus, disk size, memory, timezone",
        "test",
    ),
    (
        "[FAIL] Podman run networking [It] podman run container with two static IPs one per subnet",
        "test",
    ),
    (
        "[FAIL] Podman prune [It] podman system prune --build clean up after terminated build",
        "test",
    ),
    ("not ok |N| quadlet - image tag", "test"),
    ("[FAIL] podman machine set [It] set machine cpus, disk, memory", "test"),
    ("[FAIL] Podman run memory [It] podman run memory test on oomkilled container", "test"),
    ("not ok |N| podman kube play --wait with siginterrupt", "test"),
    ("[FAIL] run basic podman commands [It] Basic ops", "test"),
    ("not ok [N] podman network reload", "test"),
    ("not ok |N| check Go template formatting", "test"),
    ("not ok |N| podman update - set ulimits", "test"),
]

FIXTURES = {
    "bats_healthcheck.log": ("not ok |N| podman healthcheck", "test"),
    "ginkgo_prune.log": (
        "[FAIL] Podman prune [It] podman system prune --build clean up after terminated build",
        "test",
    ),
    "make_gate.log": ("make: *** [TARGET] Error 1", "designed"),
    "negative_test_trap.log": ("", "unknown"),
}


def _use(workspace: Path, name: str) -> None:
    (workspace / "flaketriage.toml").write_text(f'profile = "{name}"\n', encoding="utf-8")
    clear_cache()


@pytest.mark.parametrize("name,expected", FIXTURES.items())
def test_podman_fixture_signature_and_bucket(name: str, expected: tuple[str, str]) -> None:
    raw = find_failure(_fixture(name))
    sig = normalise(raw) if raw else ""
    bucket, _why = classify(sig, raw)
    assert (sig, bucket) == expected


@pytest.mark.parametrize("raw,sig,bucket", CORPUS)
def test_podman_matches_stored_corpus_lines(raw: str, sig: str, bucket: str) -> None:
    assert normalise(raw) == sig
    assert classify(sig)[0] == bucket


@pytest.mark.parametrize("sig,bucket", TOP)
def test_podman_buckets_the_corpus_top_signatures(sig: str, bucket: str) -> None:
    assert classify(sig)[0] == bucket


def test_generic_extracts_pytest_go_and_jest(workspace: Path) -> None:
    _use(workspace, "generic")
    pytest_sig = normalise(find_failure(_fixture("pytest_retry.log")))
    assert pytest_sig == (
        "FAILED tests/test_api.py::test_retry_on_503 - AssertionError: expected 200, got 503"
    )
    assert classify(pytest_sig) == ("test", "pytest reported a test failure")

    # go prints the subtest's --- FAIL line before the parent's.
    go_sig = normalise(find_failure(_fixture("go_healthcheck.log")))
    assert go_sig == "--- FAIL: TestHealthcheckReady/probe (<DUR>)"
    assert classify(go_sig)[0] == "test"

    jest_sig = normalise(find_failure(_fixture("jest_healthcheck.log")))
    assert jest_sig == "● healthcheck › reports ready within the timeout"
    assert classify(jest_sig)[0] == "test"


def test_generic_rejects_the_negative_logs(workspace: Path) -> None:
    _use(workspace, "generic")
    assert find_failure(_fixture("negative_test_trap.log")) == ""
    assert find_failure(_fixture("pytest_expected_error.log")) == ""
    assert find_failure(_fixture("bats_healthcheck.log")) == ""


def test_generic_make_is_a_failing_target_not_a_designed_gate(workspace: Path) -> None:
    _use(workspace, "generic")
    sig = normalise(find_failure(_fixture("make_gate.log")))
    assert sig == "make: *** [TARGET] Error 1"
    assert classify(sig) == ("test", "make reported a failing target")


def test_a_profile_mask_runs_before_the_shared_hash_mask(workspace: Path) -> None:
    profiles = workspace / "profiles"
    profiles.mkdir()
    (profiles / "custom.toml").write_text(
        """\
issue_label = "flakes"
stopwords = []
markers = ['BUILD .*']
infra_lines = []
rules = [{ bucket = "test", pattern = '^BUILD ', why = "build" }]
[[masks]]
pattern = 'build-\\d+'
replace = 'build-N'
""",
        encoding="utf-8",
    )
    _use(workspace, "custom")
    assert normalise("BUILD build-12 id deadbeefdeadbeef") == "BUILD build-N id <HASH>"
