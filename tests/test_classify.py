import unittest

from flaketriage.classify import classify


class TestClassify(unittest.TestCase):
    def test_bats_is_test(self) -> None:
        bucket, _why = classify("not ok |N| podman healthcheck")
        self.assertEqual(bucket, "test")

    def test_make_gate_is_designed(self) -> None:
        bucket, _why = classify("make: *** [TARGET] Error 1")
        self.assertEqual(bucket, "designed")

    def test_arch_mismatch_is_infra(self) -> None:
        raw = "retrieved architecture x86_64 does not match target architecture arm64"
        bucket, _why = classify("", raw=raw)
        self.assertEqual(bucket, "infra")

    def test_missing_log_is_no_log(self) -> None:
        bucket, _why = classify(None)
        self.assertEqual(bucket, "no-log")

    def test_unmatched_is_unknown_not_guessed(self) -> None:
        bucket, _why = classify("")
        self.assertEqual(bucket, "unknown")

    def test_infra_line_reaches_the_infra_bucket(self) -> None:
        raw = "Fatal error: retrieved architecture x86_64 does not match target architecture arm64"
        bucket, _why = classify("", raw=raw)
        self.assertEqual(bucket, "infra")

    def test_mirror_dns_and_lima_are_infra(self) -> None:
        self.assertEqual(classify("", raw="Could not connect to the mirror")[0], "infra")
        self.assertEqual(
            classify("", raw="E: Temporary failure resolving 'deb.debian.org'")[0], "infra"
        )
        self.assertEqual(classify("", raw="apt-get: Connection failed")[0], "infra")
        self.assertEqual(classify("", raw="limactl start timed out")[0], "infra")

    def test_other_make_statuses_are_the_same_gate(self) -> None:
        self.assertEqual(classify("make: *** [TARGET] Error 56")[0], "designed")
        self.assertEqual(classify("make: *** [TARGET] Error 60")[0], "designed")

    def test_missing_log_ignores_raw_text(self) -> None:
        bucket, why = classify(None, raw="not ok 1 |2| podman healthcheck")
        self.assertEqual(bucket, "no-log")
        self.assertEqual(why, "no retrievable log")

    def test_classify_all_writes_bucket_and_why(self) -> None:
        from flaketriage.classify import classify_all

        state = {"flakes": [{"sig": "not ok |N| podman healthcheck", "raw": ""}]}
        classify_all(state)  # type: ignore[arg-type]
        self.assertEqual(state["flakes"][0]["bucket"], "test")
        self.assertEqual(state["flakes"][0]["why"], "framework-reported test failure")
